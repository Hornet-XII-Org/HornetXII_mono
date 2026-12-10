"""Additional boundary regressions kept independent of ROS and hardware."""
import math

from hornet_can.safety import Safety
from hornet_can.sensor import Assembler


def virtual_config(**kwargs):
    return dict(thruster_voltage_v=16., enable_tx=True, protocol_confirmed=True, interface='virtual',
                thrust_ids=[0x10, 0x11, 0x12], thrust_limits_n=[10.]*8, **kwargs)


def test_nonfinite_safety_clock_latches_instead_of_transmitting():
    for now in (math.nan, math.inf, -math.inf):
        sent = []
        s = Safety(virtual_config(heartbeat_layout_confirmed=True), sent.append)
        s.tick(now)
        assert s.state == 'FAULT', 'invalid scheduler clock must fail closed'
        assert len(sent) == 3 and sent[-1].data[-2:] == bytes([0,9])


def test_invalid_imu_reason_counters_are_separate():
    a = Assembler([0x301, 0x302, 0x303])
    a.feed(0x777, b'12345678', now=0)
    a.feed(0x301, b'x', now=0)
    a.feed(0x301, b'12345678', now=0, is_fd=True)
    assert a.counters['unknown_id'] == 1
    assert a.counters['malformed_length'] == 1
    assert a.counters['unsupported_frame'] == 1
    assert a.counters['rejected'] == 3


def test_disarm_zero_attempt_is_bounded_and_cannot_clear_fault():
    sent = []
    def fail(frame):
        sent.append(frame)
        raise OSError('failed')
    s = Safety(virtual_config(), fail)
    assert s.arm(0)
    s.disarm()
    assert s.state == 'FAULT' and len(sent) == 1
    s.disarm()
    s.tick(.01)
    assert len(sent) == 1
    assert not s.arm(.02)


def test_force_limit_is_checked_before_mapping_or_pwm_quantization():
    s = Safety(virtual_config(), lambda f: None)
    assert s.arm(0)
    s.config['thrust_limits_n'] = [1.006]*8
    s.update(0,1.0061,.01)
    assert s.state == 'FAULT'
