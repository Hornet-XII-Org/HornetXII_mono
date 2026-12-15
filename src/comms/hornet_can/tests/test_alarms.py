"""Deterministic alarms and injected SPI driver tests; never open hardware."""
import pytest


def test_healthy_alarm_inputs_have_green_heartbeat():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    state.update(0x001, {'pressure_pa': 120000}, 0)
    state.update(0x050, {'batt1_V': 16, 'batt2_V': 16}, 0)
    assert [state.color(t) for t in (0, .5, 1, 1.5)] == [
        (0, 64, 0), (0, 0, 0), (0, 64, 0), (0, 0, 0)]


def test_unknown_or_unhealthy_bridge_is_amber_and_alarms_keep_priority():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    assert state.color(0) == (64, 32, 0)
    assert state.color(.5) == (0, 0, 0)
    state.update(0x001, {'pressure_pa': 120000}, 0)
    state.update(0x050, {'batt1_V': 16, 'batt2_V': 16}, 0)
    assert state.color(0, bridge_healthy=False) == (64, 32, 0)
    assert state.color(.5, bridge_healthy=False) == (0, 0, 0)
    assert state.color(3) == (64, 32, 0), 'stale alarm data is not healthy'
    state.update(0x001, {'pressure_pa': 100000}, 3)
    assert state.color(3, bridge_healthy=False) == (64, 0, 0)
    state.update(0x050, {'batt1_V': 14, 'batt2_V': 16}, 3)
    assert [state.color(t, bridge_healthy=False) for t in (4, 4.5, 5)] == [
        (64, 0, 0), (0, 0, 0), (0, 0, 64)]


def test_leak_flashes_red_with_strict_threshold():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    assert state.color(0) == (64, 32, 0)
    assert state.status(0)['leak_alarm'] is None
    state.update(0x001, {'pressure_pa': 113990}, now=0)
    assert state.status(0)['leak_alarm'] is True
    assert state.color(0) == (64, 0, 0)
    assert state.color(.5) == (0, 0, 0)
    assert state.color(1) == (64, 0, 0)
    state.update(0x001, {'pressure_pa': 114000}, now=1)
    assert state.status(1)['leak_alarm'] is False
    assert state.color(1) == (64, 32, 0)


def test_batteries_and_both_alarm_flash_sequence():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    state.update(0x050, {'batt1_V': 14.8, 'batt2_V': 14.79}, 0)
    assert state.status(0)['battery_alarm'] is True
    assert state.color(0) == (0, 0, 64)
    state.update(0x001, {'pressure_pa': 103020}, 0)
    assert [state.color(t) for t in (0, .5, 1, 1.5, 2)] == [
        (64, 0, 0), (0, 0, 0), (0, 0, 64), (0, 0, 0), (64, 0, 0)]
    state.update(0x050, {'batt1_V': 14.8, 'batt2_V': 14.8}, 2)
    assert state.status(2)['battery_alarm'] is False


def test_unknown_invalid_and_stale_never_report_healthy():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    assert state.status(0)['battery_alarm'] is None
    state.update(0x001, {'pressure_pa': 103020}, 3)
    state.update(0x050, {'batt1_V': 16, 'batt2_V': 17}, 3)
    status = state.status(5)
    assert status['leak_fresh'] is True
    assert status['battery_fresh'] is True
    assert status['pressure_pa'] == 103020
    assert status['batt1_V'] == 16 and status['batt2_V'] == 17
    assert state.status(5.001)['leak_alarm'] is None
    assert state.status(5.001)['battery_alarm'] is None
    assert state.color(5.001) == (64, 32, 0)
    state.update(0x001, {'pressure_pa': None}, 6)
    assert state.status(6)['leak_alarm'] is None
    state.update(0x050, {'batt1_V': 16}, 6)
    assert state.status(6)['battery_alarm'] is None
    state.update(0x050, {'batt1_V': 14, 'batt2_V': None}, 6)
    assert state.status(6)['battery_alarm'] is True
    state.update(0x001, {'pressure_pa': 103020}, 7)
    state.update(0x020, {'pressure_pa': 120000}, 7)
    assert state.status(7)['leak_alarm'] is True


@pytest.mark.parametrize('bad', [True, False, -1, float('nan'), float('inf'), '1'])
def test_invalid_readings_invalidate_previous_values(bad):
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    state.update(0x001, {'pressure_pa': 100000}, 0)
    state.update(0x001, {'pressure_pa': bad}, 1)
    state.update(0x050, {'batt1_V': bad, 'batt2_V': 16}, 1)
    assert state.status(1)['leak_alarm'] is None
    assert state.status(1)['battery_alarm'] is None
    assert state.color(1) == (64, 32, 0)


@pytest.mark.parametrize('bad', [True, -1, float('nan'), float('inf'), '1'])
def test_invalid_clock_rejected_without_mutating_state(bad):
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    state.update(0x001, {'pressure_pa': 120000}, 0)
    with pytest.raises(ValueError):
        state.update(0x001, {'pressure_pa': 100000}, bad)
    with pytest.raises(ValueError):
        state.color(bad)
    with pytest.raises(ValueError):
        state.status(bad)
    assert state.status(0)['leak_alarm'] is False


def test_clock_rollback_withholds_future_readings_and_rejects_old_updates():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    state.update(0x001, {'pressure_pa': 103020}, 10)
    assert state.status(9)['leak_alarm'] is None
    assert state.color(9) == (64, 32, 0)
    with pytest.raises(ValueError):
        state.update(0x001, {'pressure_pa': 120000}, 9)
    assert state.status(10)['leak_alarm'] is True


@pytest.mark.parametrize('field', ['leak_threshold_pa', 'battery_threshold_v',
                                  'stale_after_s', 'half_period_s'])
@pytest.mark.parametrize('bad', [True, 0, -1, float('nan'), float('inf'), '1'])
def test_configuration_requires_positive_finite_numbers(field, bad):
    from hornet_can.alarms import AlarmState
    with pytest.raises(ValueError):
        AlarmState(**{field: bad})


@pytest.mark.parametrize('options', [{'leak_threshold_pa': 655341},
                                    {'battery_threshold_v': 100}])
def test_thresholds_cannot_exceed_wire_measurement_range(options):
    from hornet_can.alarms import AlarmState
    with pytest.raises(ValueError):
        AlarmState(**options)


def test_configurable_thresholds_and_flash_period():
    from hornet_can.alarms import AlarmState
    state = AlarmState(leak_threshold_pa=100, battery_threshold_v=10,
                       stale_after_s=4, half_period_s=.25)
    state.update(0x001, {'pressure_pa': 99}, 0)
    assert state.color(.25) == (0, 0, 0)
    assert state.color(.5) == (64, 0, 0)
    assert state.status(4)['leak_alarm'] is True
    assert state.status(4.01)['leak_alarm'] is None


def test_unrepresentable_integer_clock_is_rejected_safely():
    from hornet_can.alarms import AlarmState
    with pytest.raises(ValueError):
        AlarmState().color(10 ** 1000)


@pytest.mark.parametrize('raw, pressure, alarm', [
    (0, 0, True), (11300, 113000, True), (11399, 113990, True),
    (11400, 114000, False),
    (65534, 655340, False), (65535, None, None)])
def test_decoded_leak_only_withholds_documented_reserved_ffff(raw, pressure, alarm):
    import struct
    from hornet_can.alarms import AlarmState
    from hornet_can.protocol import decode

    state = AlarmState()
    state.update(0x001, decode(0x001, struct.pack('<HI', raw, 1)), 0)
    assert state.status(0)['pressure_pa'] == pressure
    assert state.status(0)['leak_alarm'] is alarm


def test_decoded_maximum_batteries_are_valid_not_reserved():
    import struct
    from hornet_can.alarms import AlarmState
    from hornet_can.protocol import decode

    state = AlarmState()
    decoded = decode(0x050, struct.pack('<HhHh', 65535, 0, 65535, 0))
    assert decoded['batt1_V'] == decoded['batt2_V'] == 81.919
    state.update(0x050, decoded, 0)
    status = state.status(0)
    assert status['batt1_V'] == status['batt2_V'] == 81.919
    assert status['battery_alarm'] is False


def test_out_of_wire_range_readings_are_unavailable():
    from hornet_can.alarms import AlarmState
    state = AlarmState()
    state.update(0x001, {'pressure_pa': 655350}, 0)
    state.update(0x050, {'batt1_V': 100, 'batt2_V': 16}, 0)
    assert state.status(0)['leak_alarm'] is None
    assert state.status(0)['battery_alarm'] is None


class FakePixels:
    def __init__(self):
        self.colors = []
        self.shows = 0
        self.deinits = 0

    def fill(self, rgb):
        self.colors.append(rgb)

    def show(self):
        self.shows += 1

    def deinit(self):
        self.deinits += 1


class FakeSpi:
    def __init__(self):
        self.deinits = 0

    def deinit(self):
        self.deinits += 1


def test_spi_led_injected_pixels_only_write_changes_and_close_once():
    from hornet_can.alarms import SpiLed
    pixels, spi = FakePixels(), FakeSpi()
    led = SpiLed(pixels=pixels, spi=spi)
    led.set_color((64, 0, 0))
    led.set_color((64, 0, 0))
    assert pixels.colors == [(64, 0, 0)] and pixels.shows == 1
    led.close()
    led.close()
    assert pixels.colors == [(64, 0, 0), (0, 0, 0)]
    assert pixels.deinits == spi.deinits == 1
    with pytest.raises(RuntimeError):
        led.set_color((64, 0, 0))


def test_spi_led_default_driver_contract_uses_fake_modules(monkeypatch):
    import sys
    from types import SimpleNamespace
    from hornet_can.alarms import SpiLed
    pixels, spi = FakePixels(), FakeSpi()
    calls = []

    def factory(bus, count, **kwargs):
        calls.append((bus, count, kwargs))
        return pixels

    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(SPI=lambda: spi))
    monkeypatch.setitem(sys.modules, 'neopixel_spi',
                        SimpleNamespace(NeoPixel_SPI=factory, GRB='fake-grb'))
    led = SpiLed()
    assert calls == [(spi, 30, {'pixel_order': 'fake-grb', 'auto_write': False})]
    led.close()
    assert pixels.colors == [(0, 0, 0)]


@pytest.mark.parametrize('bad', [(65, 0, 0), (-1, 0, 0), (True, 0, 0),
                                 (0., 0, 0), (0, 0), 'red'])
def test_spi_led_rejects_invalid_colors_without_writing(bad):
    from hornet_can.alarms import SpiLed
    pixels = FakePixels()
    led = SpiLed(pixels=pixels)
    with pytest.raises(ValueError):
        led.set_color(bad)
    assert not pixels.colors


def test_spi_cleanup_attempts_all_resources_even_if_blank_fails():
    from hornet_can.alarms import SpiLed

    class BrokenPixels(FakePixels):
        def show(self):
            raise OSError('simulated output failure')

    pixels, spi = BrokenPixels(), FakeSpi()
    led = SpiLed(pixels=pixels, spi=spi)
    led.close()
    assert pixels.deinits == spi.deinits == 1


def test_spi_factory_injection_configurable_pixel_count_and_failure_cleanup():
    from hornet_can.alarms import SpiLed
    pixels, spi = FakePixels(), FakeSpi()
    calls = []

    def factory(bus, count, **kwargs):
        calls.append(count)
        return pixels

    led = SpiLed(pixel_count=12, spi_factory=lambda: spi,
                 pixel_factory=factory, pixel_order='grb')
    assert calls == [12]
    led.close()

    def failing_factory(*args, **kwargs):
        raise OSError('simulated init failure')

    with pytest.raises(OSError):
        SpiLed(spi_factory=lambda: spi, pixel_factory=failing_factory,
               pixel_order='grb')
    assert spi.deinits == 2


@pytest.mark.parametrize('bad', [True, 0, -1, 1.5])
def test_spi_pixel_count_validation_precedes_hardware_import(bad):
    from hornet_can.alarms import SpiLed
    with pytest.raises(ValueError):
        SpiLed(pixel_count=bad)
