"""Pure vehicle control tests. Synthetic feedback; no bus or ROS imports."""
import struct
from dataclasses import FrozenInstanceError
import pytest


def test_config_is_explicit_frozen_and_copies_vectors():
    from hornet_can.vehicle_control import VehicleConfig
    with pytest.raises(TypeError):
        VehicleConfig()
    limits, signs = [2.] * 8, [1] * 8
    c = VehicleConfig(voltage=16, thrust_limits_n=limits, thrust_signs=signs)
    limits[0], signs[0] = 100, -1
    assert c.thrust_limits_n == (2.,) * 8
    assert c.thrust_signs == (1,) * 8
    assert c.max_active_s == 0.
    with pytest.raises(FrozenInstanceError):
        c.voltage = 12


@pytest.mark.parametrize('kwargs', [
    {'voltage': None}, {'voltage': True}, {'voltage': 15},
    {'thrust_limits_n': [2.] * 7}, {'thrust_limits_n': [True] * 8},
    {'thrust_limits_n': [float('nan')] * 8}, {'thrust_limits_n': [0.] * 8},
    {'thrust_signs': [1.] * 8}, {'thrust_signs': [True] * 8},
    {'thrust_signs': [0] * 8}, {'thrust_signs': [1] * 9},
    {'pwm_min_us': 1099}, {'pwm_max_us': 1901}, {'pwm_min_us': 1501},
    {'pwm_max_us': 1499}, {'pwm_min_us': 1400.},
    {'command_timeout_s': 0}, {'max_skew_s': True},
    {'initial_command_timeout_s': float('inf')}, {'max_active_s': 120.01},
    {'max_active_s': -1}, {'max_active_s': True},
    {'max_active_s': float('nan')}, {'max_active_s': float('inf')},
])
def test_config_rejects_bad_bounds(kwargs):
    from hornet_can.vehicle_control import VehicleConfig
    with pytest.raises(ValueError):
        VehicleConfig(**({'voltage': 16} | kwargs))


def controller(**kwargs):
    from hornet_can.vehicle_control import VehicleConfig, VehicleController
    return VehicleController(VehicleConfig(voltage=16, **kwargs), 0.)


def cycle(c, t, err=0, seq=None, uptime=10):
    frames = c.tick(t)
    c.sent(frames, t)
    c.feedback(struct.pack('<BBHHBB', 2 if err else 1, err, uptime,
                           c.seq if seq is None else seq, 0, 0), t+.001)
    return dict(frames)


def ready(c):
    cycle(c, 0., 36)
    assert c.arm(.002)[0]
    assert c.state == 'ARMING'
    assert cycle(c, .02, 4)[0] == b'\x01'
    assert c.state == 'RELEASING'
    assert cycle(c, .04)[0] == b'\x00'
    assert c.state == 'READY'


def vector(frames):
    d = dict(frames)
    return (*struct.unpack('<4H', d[0x10])[1:],
            *struct.unpack('<4H', d[0x11])[1:],
            *struct.unpack('<3HBB', d[0x12])[1:3])


def update(c, values, now):
    return [c.command(i, v, now) for i, v in enumerate(values)]


def test_neutral_handshake_requires_all_eight_post_ready_and_preserves_signed_order():
    from hornet_can.thrust_map import T200ThrustMap
    signs = (1, -1, 1, -1, -1, 1, -1, 1)
    c = controller(thrust_signs=signs)
    assert update(c, [1.] * 8, 0.) == [False] * 8
    ready(c)
    assert c.requested_n is None
    assert vector(cycle(c, .06)) == (1500,) * 8
    values = [.1, .3, -.5, .7, -.9, 1.1, -1.3, 1.5]
    for i in (7, 4, 0, 6, 1, 3, 5):
        assert c.command(i, values[i], .065)
    assert c.state == 'READY'
    assert vector(cycle(c, .08)) == (1500,) * 8
    assert c.command(2, values[2], .085)
    assert c.state == 'RUNNING'
    frames = cycle(c, .10)
    expected = tuple(T200ThrustMap(16).map_force(v*s).pwm_us for v, s in zip(values, signs))
    assert vector(frames) == expected
    assert c.history[-1]['vector'] == expected
    assert frames[0x12][6:] == bytes([1, 9])
    assert frames[0x13] == struct.pack('<3HBB', c.seq, 0, 0, 0, 9)
    assert len({struct.unpack_from('<H', frames[i])[0] for i in range(0x10, 0x14)}) == 1
    status = c.status(.101)
    assert status['requested_n'] == values
    assert status['per_channel_pwm_us'] == list(expected)
    assert status['seq'] == c.seq and status['ack'] == c.ack
    assert status['error'] == 0 and status['age'] == pytest.approx(0.)


def assert_safe(c, t):
    assert c.latched
    assert c.requested_n is None
    assert c.per_channel_pwm_us == [1500] * 8
    t = max(t, c.next_slow)
    frames = dict(c.tick(t))
    assert frames[0] == b'\x01'
    assert vector(frames) == (1500,) * 8
    assert frames[0x12][6:] == bytes([0, 9])
    assert c.status(t)['per_channel_pwm_us'] == [1500] * 8
    assert not c.arm(t)[0]
    assert not c.command(0, 1., t)


def test_missing_eighth_initial_vector_faults_on_ready_deadline():
    c = controller(initial_command_timeout_s=.1)
    ready(c)
    for i in range(7):
        c.command(i, 1., .05)
    for t in (.06, .08, .10, .12, .14, .16):
        cycle(c, t)
    assert c.state == 'FAULT' and 'initial' in c.reason
    assert_safe(c, .162)


def test_late_first_vector_is_rejected_in_command_before_next_tick():
    c = controller(initial_command_timeout_s=.01)
    ready(c)
    # Previous tick .04: still inside scheduler/ACK/HB deadlines at .052.
    assert update(c, [0.] * 8, .052) == [False] * 8
    assert c.state == 'FAULT' and 'initial' in c.reason
    assert_safe(c, .054)


def test_first_vector_completion_time_is_not_overwritten_by_later_updates():
    c = controller(initial_command_timeout_s=.02)
    ready(c)
    assert all(update(c, [0.] * 8, .05))
    assert c.first_complete_time == .05
    for t in (.06, .08, .10):
        update(c, [0.] * 8, t)
        cycle(c, t)
    assert c.state == 'READY' and c.first_complete_time == .05


@pytest.mark.parametrize('zero', [False, True])
def test_each_channel_must_stay_fresh_even_when_vector_is_zero(zero):
    c = controller(command_timeout_s=.05, max_skew_s=.5)
    ready(c)
    update(c, [0. if zero else 1.] * 8, .05)
    for t in (.06, .08, .10, .12):
        for i in range(7):
            c.command(i, 0. if zero else 1., t)
        cycle(c, t)
    assert c.state == 'FAULT' and 'channel' in c.reason and 'timeout' in c.reason
    assert_safe(c, .122)


def test_initial_incoherent_vector_never_enters_running():
    c = controller(max_skew_s=.01)
    ready(c)
    for i in range(7):
        c.command(i, 1., .05)
    cycle(c, .06)
    assert not c.command(7, 1., .065)
    assert c.state == 'FAULT' and 'skew' in c.reason
    assert c.active_since is None
    assert_safe(c, .067)


def test_single_new_channel_cannot_make_active_vector_incoherent():
    c = controller(max_skew_s=.01)
    ready(c)
    update(c, [1.] * 8, .05)
    cycle(c, .06)
    assert not c.command(0, 1., .065)
    assert c.state == 'FAULT' and 'skew' in c.reason
    assert_safe(c, .067)


@pytest.mark.parametrize('channel,value', [
    (-1, 1.), (8, 1.), (True, 1.), (1., 1.), ('0', 1.),
    (0, True), (0, '1'), (0, None), (0, float('nan')),
    (0, float('inf')), (0, -float('inf')), (0, 2.01), (7, -2.01),
])
@pytest.mark.parametrize('armed', [False, True])
def test_invalid_command_latches_even_before_ready(channel, value, armed):
    c = controller()
    if armed:
        ready(c)
    assert not c.command(channel, value, .05)
    assert c.state == 'FAULT' and 'invalid command' in c.reason
    assert_safe(c, .052)


@pytest.mark.parametrize('now', [float('nan'), float('inf'), True, None, '0', -1., .03])
@pytest.mark.parametrize('method', ['command', 'check', 'tick', 'arm', 'feedback', 'sent', 'stop', 'fault', 'status'])
def test_invalid_or_regressing_time_faults_without_nonfinite_wire_status(now, method):
    import json
    c = controller()
    ready(c)
    args = {'command': (0, 1.), 'feedback': (bytes(8),), 'sent': ([],),
            'fault': ('send failed',)}.get(method, ())
    getattr(c, method)(*args, now)
    assert c.state == 'FAULT' and c.latched
    json.dumps(c.status(.05), allow_nan=False)
    assert_safe(c, .052)


@pytest.mark.parametrize('now', [float('nan'), float('inf'), True, None, -1.])
def test_invalid_start_time_is_rejected(now):
    from hornet_can.vehicle_control import VehicleController, VehicleConfig
    with pytest.raises(ValueError):
        VehicleController(VehicleConfig(voltage=16), now)


@pytest.mark.parametrize('field', ['voltage', 'thrust_limits_n', 'command_timeout_s', 'max_active_s'])
def test_huge_integers_fail_cleanly_in_config(field):
    from hornet_can.vehicle_control import VehicleConfig
    value = [10**1000] * 8 if field == 'thrust_limits_n' else 10**1000
    with pytest.raises(ValueError):
        VehicleConfig(**({'voltage': 16} | {field: value}))


def test_huge_integers_fault_in_commands_without_overflow():
    c = controller()
    ready(c)
    assert not c.command(0, 10**1000, .05)
    assert_safe(c, .052)


def test_huge_integer_time_faults_without_overflow():
    c = controller()
    ready(c)
    c.tick(10**1000)
    assert_safe(c, .052)


@pytest.mark.parametrize('pwm_min,pwm_max,force', [(1490, 1600, -1.), (1400, 1510, 1.)])
def test_asymmetric_envelope_rejects_force_without_silent_clamping(pwm_min, pwm_max, force):
    c = controller(pwm_min_us=pwm_min, pwm_max_us=pwm_max)
    ready(c)
    assert not c.command(4, force, .05)
    assert 'envelope' in c.reason
    assert_safe(c, .052)


def test_exact_zero_is_neutral_not_a_deadband_edge_and_status_copies_lists():
    c = controller()
    ready(c)
    assert all(update(c, [0.] * 8, .05))
    assert c.state == 'READY' and c.active_since is None
    assert vector(cycle(c, .06)) == (1500,) * 8
    s = c.status(.061)
    s['requested_n'][0] = 2.
    s['per_channel_pwm_us'][0] = 1600
    assert c.status(.061)['requested_n'] == [0.] * 8
    assert c.per_channel_pwm_us == [1500] * 8


@pytest.mark.parametrize('hazard', ['ack_stall', 'hb_loss', 'reboot', 'error', 'scheduler',
                                    'malformed', 'stop', 'send_failure'])
def test_shared_fault_guards_and_stop_invalidate_output_and_latch(hazard):
    c = controller()
    ready(c)
    update(c, [1.] * 8, .05)
    cycle(c, .06)
    if hazard == 'reboot':
        cycle(c, .08, uptime=1)
    elif hazard == 'error':
        cycle(c, .08, err=8)
    elif hazard == 'malformed':
        c.feedback(b'x', .07)
    elif hazard == 'stop':
        c.stop(.07)
    elif hazard == 'send_failure':
        sent_count = len(c.history)
        c.tick(.08)  # not reported via sent(): transport failed
        c.fault('CAN send failure', .081)
        assert len(c.history) == sent_count
        assert c.status(.081)['requested_n'] is None
    elif hazard == 'scheduler':
        c.check(.13)
    else:
        frozen = c.seq
        for i in range(4, 32):
            t = i*.02
            update(c, [1.] * 8, t)
            frames = c.tick(t)
            c.sent(frames, t)
            if hazard != 'hb_loss':
                c.feedback(struct.pack('<BBHHBB', 1, 0, 10, frozen, 0, 0), t+.001)
    assert c.state == ('STOPPED' if hazard == 'stop' else 'FAULT')
    assert_safe(c, max(c._clock, c.next_slow))


@pytest.mark.parametrize('zeros', [True, False])
def test_finite_run_starts_once_and_zero_updates_cannot_extend_it(zeros):
    c = controller(max_active_s=.12)
    ready(c)
    update(c, [1.] * 8, .05)
    for i in range(3, 11):
        t = i*.02
        update(c, [0. if zeros or i % 2 else 1.] * 8, t)
        cycle(c, t)
    assert c.state == 'FAULT' and 'duration' in c.reason
    assert c.active_since == .05
    assert_safe(c, .202)


@pytest.mark.parametrize('options', [{}, {'max_active_s': 0.0}])
def test_unlimited_vehicle_run_exceeds_old_caps_but_commands_still_expire(options):
    c = controller(**options)
    ready(c)
    update(c, [1.] * 8, .05)
    for i in range(3, 6501):
        t = i * .02
        update(c, [1.] * 8, t)
        cycle(c, t)
        assert c.state == 'RUNNING', c.reason
    assert c.active_since == .05
    # Healthy ACKs cannot keep old ROS commands alive when duration is disabled.
    for i in range(6501, 6516):
        cycle(c, i * .02)
    assert c.state == 'FAULT' and 'per-channel command timeout' in c.reason
    assert_safe(c, 130.302)


def test_steady_stream_rates_sequence_wrap_and_neutral_servo():
    from collections import Counter
    c = controller()
    c.seq = 65534
    counts = Counter()
    for i in range(50):
        frames = cycle(c, i*.02, 36)
        counts.update(frames.keys())
        assert vector(frames) == (1500,) * 8
        assert frames[0x13] == struct.pack('<3HBB', c.seq, 0, 0, 0, 9)
    assert counts == Counter({0: 10, 0x70: 10, 0x10: 50, 0x11: 50, 0x12: 50, 0x13: 50})
    assert c.seq == 48


def test_unreported_send_and_old_acks_cannot_arm_or_release():
    c = controller()
    c.tick(0.)
    c.feedback(struct.pack('<BBHHBB', 2, 36, 10, c.seq, 0, 0), .001)
    assert not c.arm(.002)[0]
    cycle(c, .02, 36)
    old = c.seq
    assert c.arm(.022)[0]
    cycle(c, .04, 4, seq=old)
    assert c.state == 'ARMING'
    update(c, [1.] * 8, .045)
    cycle(c, .06, 4)
    assert c.state == 'RELEASING'
    update(c, [1.] * 8, .065)
    cycle(c, .08)
    assert c.state == 'READY' and c.requested_n is None
    assert vector(cycle(c, .10)) == (1500,) * 8


@pytest.mark.parametrize('received_at', [0., .041, .061, -1., True, '0',
                                        float('nan'), float('inf'), 10**1000])
def test_invalid_receipt_does_not_latch_or_replace_post_ready_input(received_at):
    c = controller()
    ready(c)
    assert not c.command(0, 1., .06, received_at=received_at)
    assert c.state == 'READY' and c.requested_n is None
    assert all(c.command(i, 1., .061, received_at=.05) for i in range(8))
    assert c.state == 'RUNNING'


def test_receipt_skew_is_not_hidden_by_draining_all_callbacks_at_once():
    c = controller(max_skew_s=.01)
    ready(c)
    for channel in range(7):
        assert c.command(channel, 1., .07, received_at=.05)
    assert not c.command(7, 1., .07, received_at=.065)
    assert c.state == 'FAULT' and 'skew' in c.reason
    assert c.active_since is None
