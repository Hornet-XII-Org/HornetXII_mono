"""Pure receipt-time alarms and an explicitly constructed optional SPI output.

Freshness uses host monotonic seconds, not the unsynchronized MCU acquisition tick.
Unknown is not healthy. Freshness expires strictly after ``stale_after_s``.
"""
import math
from collections.abc import Mapping


def _number(value, minimum=0., maximum=math.inf):
    try:
        return (type(value) in (int, float) and math.isfinite(value)
                and minimum <= value <= maximum)
    except OverflowError:
        return False


def _clock(now):
    if not _number(now):
        raise ValueError('now must be finite, nonnegative monotonic seconds')


class AlarmState:
    """No timers or hardware: update decoded data, then query status/color.

    Flash phase is anchored to monotonic time zero. Each alarm alone alternates
    color/off; simultaneous alarms alternate red/off/blue/off. Invalid readings
    replace previous readings rather than keeping an obsolete healthy value.
    """

    def __init__(self, leak_threshold_pa=114000., battery_threshold_v=14.8,
                 stale_after_s=2., half_period_s=.5):
        for name, value, maximum in (
                ('leak_threshold_pa', leak_threshold_pa, 65534 * 10),
                ('battery_threshold_v', battery_threshold_v, 65535 * .00125),
                ('stale_after_s', stale_after_s, math.inf),
                ('half_period_s', half_period_s, math.inf)):
            if not _number(value, maximum=maximum) or value <= 0:
                raise ValueError(f'{name} must be positive, finite and within range')
        self.leak_threshold_pa = leak_threshold_pa
        self.battery_threshold_v = battery_threshold_v
        self.stale_after_s = stale_after_s
        self.half_period_s = half_period_s
        self._pressure = None
        self._batteries = (None, None)
        self._leak_time = None
        self._battery_time = None
        self._last_update = None

    def update(self, aid, decoded, now):
        """Consume 0x001/0x050 only; invalid/missing fields become unavailable.

        Bad clocks and out-of-order updates raise ValueError before mutation.
        """
        _clock(now)
        if self._last_update is not None and now < self._last_update:
            raise ValueError('out-of-order monotonic receipt time')
        if type(aid) is not int or aid not in (0x001, 0x050):
            return
        data = decoded if isinstance(decoded, Mapping) else {}
        self._last_update = now
        if aid == 0x001:
            value = data.get('pressure_pa')
            self._pressure = value if _number(value, maximum=65534 * 10) else None
            self._leak_time = now
        else:
            self._batteries = tuple(
                value if _number(value, maximum=round(65535 * .00125, 3)) else None
                for value in (data.get('batt1_V'), data.get('batt2_V')))
            self._battery_time = now

    def status(self, now):
        """Return tri-state alarms, receipt freshness, ages and latest readings.

        ``*_fresh`` describes receipt age, not measurement validity; inspect the
        alarm/readings for unavailable fields. A fresh low battery is sufficient
        to assert an alarm even if the other battery is unavailable.
        """
        _clock(now)
        leak_age = None if self._leak_time is None else now - self._leak_time
        battery_age = None if self._battery_time is None else now - self._battery_time
        leak_fresh = leak_age is not None and 0 <= leak_age <= self.stale_after_s
        battery_fresh = battery_age is not None and 0 <= battery_age <= self.stale_after_s
        leak = (self._pressure < self.leak_threshold_pa
                if leak_fresh and self._pressure is not None else None)
        battery = None
        if battery_fresh:
            valid = [v for v in self._batteries if v is not None]
            if any(v < self.battery_threshold_v for v in valid):
                battery = True
            elif len(valid) == 2:
                battery = False
        return dict(leak_alarm=leak, battery_alarm=battery,
                    leak_fresh=leak_fresh, battery_fresh=battery_fresh,
                    leak_age_s=leak_age, battery_age_s=battery_age,
                    pressure_pa=self._pressure,
                    batt1_V=self._batteries[0], batt2_V=self._batteries[1])

    def color(self, now, *, bridge_healthy=True):
        """Alarm flashes override green health or amber unknown/fault heartbeat."""
        state = self.status(now)
        leak, battery = state['leak_alarm'], state['battery_alarm']
        # Remainder before division avoids overflowing at large clock values.
        slots = 4 if leak and battery else 2
        phase = int((now % (self.half_period_s * slots)) / self.half_period_s)
        if phase % 2:
            return (0, 0, 0)
        if leak and (not battery or phase == 0):
            return (64, 0, 0)
        if battery:
            return (0, 0, 64)
        if bridge_healthy is True and leak is False and battery is False:
            return (0, 64, 0)
        return (64, 32, 0)


class SpiLed:
    """Lazy NeoPixel SPI adapter; module import never opens hardware.

    Construct only after explicit hardware opt-in. Tests can supply pixels/spi,
    or factories and pixel_order, without importing real drivers. This adapter
    owns supplied resources. Close is idempotent and cleanup is best-effort.
    """

    def __init__(self, pixel_count=30, *, pixels=None, spi=None,
                 spi_factory=None, pixel_factory=None, pixel_order=None):
        if type(pixel_count) is not int or pixel_count <= 0:
            raise ValueError('pixel_count must be a positive integer')
        self._pixels = pixels
        self._spi = spi
        self._last_color = None
        self._closed = False
        if pixels is not None:
            return
        try:
            if pixel_factory is None or pixel_order is None:
                import neopixel_spi
                if pixel_factory is None:
                    pixel_factory = neopixel_spi.NeoPixel_SPI
                if pixel_order is None:
                    pixel_order = neopixel_spi.GRB
            if self._spi is None:
                if spi_factory is None:
                    import board
                    spi_factory = board.SPI
                self._spi = spi_factory()
            self._pixels = pixel_factory(self._spi, pixel_count,
                                         pixel_order=pixel_order, auto_write=False)
        except Exception:
            self.close()
            raise

    def set_color(self, rgb):
        """Write only changed RGB values; failed writes may be retried."""
        if self._closed:
            raise RuntimeError('SPI LED is closed')
        if (not isinstance(rgb, (tuple, list)) or len(rgb) != 3
                or any(type(c) is not int or not 0 <= c <= 64 for c in rgb)):
            raise ValueError('RGB must contain three integer channels in 0..64')
        color = tuple(rgb)
        if color != self._last_color:
            self._pixels.fill(color)
            self._pixels.show()
            self._last_color = color

    def close(self):
        if self._closed:
            return
        try:
            if self._pixels is not None:
                self.set_color((0, 0, 0))
        except Exception:
            pass
        finally:
            self._closed = True
            for resource in (self._pixels, self._spi):
                try:
                    deinit = getattr(resource, 'deinit', None)
                    if callable(deinit):
                        deinit()
                except Exception:
                    pass
