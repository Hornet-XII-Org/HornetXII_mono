"""User-provided December 14 CAN capture; not a synthesized hardware response."""
from hornet_can.alarms import AlarmState
from hornet_can.protocol import decode


def test_provided_leak_depth_and_power_capture_scaling_and_both_alarms():
    leak = decode(0x001, bytes.fromhex('3e283cde14d3'))
    depth = decode(0x020, bytes.fromhex('b1242b266aca14d3'))
    power = decode(0x050, bytes.fromhex('4300000081337d01'))
    assert leak == {'pressure_pa': 103020, 't_us': 3541360188}
    assert depth == {'pressure_pa': 93930, 'surface_pressure_pa': 97710,
                     'relative_pressure_pa': -3780, 't_us': 3541355114}
    assert power == {'batt1_V': .084, 'batt1_A': 0.0, 'batt2_V': 16.481, 'batt2_A': .762}
    alarms = AlarmState()
    alarms.update(0x001, leak, 1.0)
    alarms.update(0x050, power, 1.0)
    assert alarms.status(1.0)['leak_alarm'] is True
    assert alarms.status(1.0)['battery_alarm'] is True
