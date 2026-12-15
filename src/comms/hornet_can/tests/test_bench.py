"""Isolated bench safety tests; never opens physical CAN."""
import struct
import pytest


@pytest.mark.parametrize('thruster', range(1, 9))
def test_startup_selector_is_frozen(thruster):
    from dataclasses import FrozenInstanceError
    from hornet_can.bench import BenchConfig
    assert BenchConfig(voltage=16).thruster == 3
    config = BenchConfig(voltage=16, thruster=thruster)
    assert config.thruster == thruster
    with pytest.raises(FrozenInstanceError):
        config.thruster = 3


@pytest.mark.parametrize('thruster', [True, False, 1., 3., '3', None, 0, -1, 9])
def test_selector_requires_exact_integer_1_to_8(thruster):
    from hornet_can.bench import BenchConfig
    with pytest.raises(ValueError, match='thruster'):
        BenchConfig(voltage=16, thruster=thruster)


@pytest.mark.parametrize('channels', [(1, 2, 3, 4), (3, 4), (6, 7, 8), (1, 4, 7, 8), (8, 7, 4, 1)])
def test_group_config_copies_and_canonicalizes_immutable_mask(channels):
    from dataclasses import FrozenInstanceError
    from hornet_can.bench import BenchConfig
    original = list(channels)
    config = BenchConfig(voltage=16, thrusters=original)
    original.clear()
    assert config.thrusters == config.selected_channels == tuple(sorted(channels))
    with pytest.raises(FrozenInstanceError):
        config.thrusters = (1, 2)
    assert BenchConfig(voltage=16).selected_channels == (3,)


@pytest.mark.parametrize('channels', [[], [1], [1, 1], [True, 2], [1., 2], ['1', 2],
                                       [0, 2], [1, 9], [1, 2, 3, 4, 5], {1, 2}, '12'])
def test_invalid_group_is_rejected(channels):
    from hornet_can.bench import BenchConfig
    with pytest.raises(ValueError, match='thruster'):
        BenchConfig(voltage=16, thrusters=channels)


def test_nondefault_single_and_group_are_ambiguous():
    from hornet_can.bench import BenchConfig
    with pytest.raises(ValueError, match='thruster'):
        BenchConfig(voltage=16, thruster=4, thrusters=(1, 2))


def test_config_requires_explicit_hardware_and_voltage():
    from hornet_can.bench import BenchConfig
    assert BenchConfig(voltage=16).interface == 'virtual'
    for kwargs in ({}, {'voltage': 16, 'interface': 'socketcan'},
                   {'voltage': 16, 'max_pwm_offset': 101},
                   {'voltage': 16, 'max_active_s': 6},
                   {'voltage': 16, 'max_active_s': 0},
                   {'voltage': 16, 'max_n': float('nan')}):
        with pytest.raises(ValueError):
            BenchConfig(**kwargs)


def test_startup_streams_are_neutral_stopped_disarmed_same_sequence():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    frames = dict(c.tick(0.))
    assert frames[0] == b'\x01'
    assert struct.unpack('<BBH', frames[0x70]) == (1, 0, 0)
    assert struct.unpack('<4H', frames[0x10])[1:] == (1500,)*3
    assert struct.unpack('<4H', frames[0x11])[1:] == (1500,)*3
    assert struct.unpack('<3HBB', frames[0x12])[1:] == (1500, 1500, 0, 9)
    assert frames[0x13][2:] == bytes([0, 0, 0, 0, 0, 9])
    assert len({struct.unpack_from('<H', frames[i])[0] for i in range(0x10, 0x14)}) == 1
    assert c.state == 'STOPPED'
    assert not c.arm(.001)[0]


def cycle(c, t, err=36, seq=None, uptime=10):
    frames = c.tick(t)
    c.sent(frames, t)
    if seq is None:
        seq = c.seq
    c.feedback(struct.pack('<BBHHBB', 2 if err else 1, err, uptime, seq, 0, 0), t+.001)
    return dict(frames)


def ready(c):
    cycle(c, 0.)
    assert c.arm(.002)[0]
    assert c.state == 'ARMING'
    assert cycle(c, .02, 4)[0] == b'\x01'
    assert c.state == 'RELEASING'
    assert cycle(c, .04, 0)[0] == b'\x00'
    assert c.state == 'READY'


def test_neutral_ack_handshake_then_only_t3_accepts_fresh_newtons():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    c.command(1., 0.)  # ignored, never replayed after arm
    ready(c)
    frames = cycle(c, .06, 0)
    assert struct.unpack('<4H', frames[0x10])[1:] == (1500,)*3
    assert c.state == 'READY'
    assert c.command(1., .062)
    frames = cycle(c, .08, 0)
    assert c.state == 'RUNNING'
    assert struct.unpack('<4H', frames[0x10])[1:] == (1500, 1500, 1544)
    assert struct.unpack('<4H', frames[0x11])[1:] == (1500,)*3
    assert struct.unpack('<3HBB', frames[0x12])[1:] == (1500, 1500, 1, 9)
    assert len(c.history) <= 64


@pytest.mark.parametrize('hazard', ['nan', 'limit', 'timeout', 'duration', 'lost', 'stalled_ack',
                                    'reboot', 'version', 'power', 'unknown', 'malformed',
                                    'handshake_timeout', 'scheduler', 'stop'])
@pytest.mark.parametrize('thruster', [*range(1, 9), (1, 2, 3, 4), (3, 4), (6, 7, 8), (1, 4, 7, 8)])
def test_hazards_latch_neutral_stop_and_cannot_rearm(hazard, thruster):
    from hornet_can.bench import BenchConfig, BenchController
    selection = dict(thrusters=thruster) if isinstance(thruster, tuple) else dict(thruster=thruster)
    c = BenchController(BenchConfig(voltage=16, max_active_s=.12, **selection), 0.)
    if hazard == 'handshake_timeout':
        cycle(c, 0.)
        assert c.arm(.002)[0]
        for i in range(1, 42):
            cycle(c, i*.02, 36)
    else:
        ready(c)
        c.command(1., .05)
        if hazard in ('nan', 'limit'):
            c.command(float('nan') if hazard == 'nan' else 1600., .06)
        elif hazard in ('version', 'power', 'unknown', 'reboot', 'malformed'):
            data = (b'x' if hazard == 'malformed' else struct.pack('<BBHHBB',
                    7 if hazard == 'unknown' else 2,
                    8 if hazard == 'version' else 16 if hazard == 'power' else 0,
                    0 if hazard == 'reboot' else 10, c.seq, 0, 0))
            c.feedback(data, .06)
        elif hazard == 'stop':
            c.stop(.06)
        elif hazard == 'scheduler':
            c.tick(.2)
        else:
            # Fresh commands/heartbeats independently suppress other deadlines.
            c.config = BenchConfig(voltage=16, max_active_s=2., **selection) if hazard != 'duration' else c.config
            frozen = c.seq
            for i in range(3, 31):
                t = i*.02
                if hazard != 'timeout':
                    c.command(1., t)
                frames = c.tick(t)
                c.sent(frames, t)
                if hazard != 'lost':
                    c.feedback(struct.pack('<BBHHBB', 1, 0, 10,
                               frozen if hazard == 'stalled_ack' else c.seq, 0, 0), t+.001)
    assert c.state in ('FAULT', 'STOPPED')
    assert c.latched
    assert not c.arm(.9)[0]
    c.command(1., .9)
    frames = dict(c.tick(.9))
    assert frames[0] == b'\x01'
    assert struct.unpack('<4H', frames[0x10])[1:] == (1500,)*3
    assert struct.unpack('<4H', frames[0x11])[1:] == (1500,)*3
    assert struct.unpack('<3HBB', frames[0x12])[1:3] == (1500,)*2
    assert frames[0x12][6] == 0
    assert frames[0x13][6] == 0
    if c.state == 'FAULT':
        assert frames[0x70][0] == 3


def test_nominal_rates_uptime_saturates_and_sequence_wraps():
    from collections import Counter
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    c.seq = 65534
    counts = Counter()
    for i in range(50):
        frames = cycle(c, i*.02)
        counts.update(frames.keys())
    assert counts == Counter({0: 10, 0x70: 10, 0x10: 50, 0x11: 50, 0x12: 50, 0x13: 50})
    assert c.seq == 48
    assert c.state == 'STOPPED'
    frames = dict(c.tick(100000.))
    assert struct.unpack('<BBH', frames[0x70])[2] == 65535


def test_arbitrary_and_old_ack_cannot_release_and_stale_cannot_be_rescued():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    cycle(c, 0., seq=400)
    assert not c.arm(.002)[0]
    cycle(c, .02)
    old = c.seq
    assert c.arm(.022)[0]
    cycle(c, .04, err=4, seq=old)
    assert c.state == 'ARMING'
    cycle(c, .06, err=4)
    assert c.state == 'RELEASING'
    c.feedback(struct.pack('<BBHHBB', 1, 0, 10, old, 0, 0), .065)
    assert c.state == 'RELEASING'


def test_initial_warning_grace_not_armable_then_clean_and_reboot_wrap():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    cycle(c, 0., err=103, uptime=65535)
    assert c.state == 'STOPPED'
    assert not c.arm(.002)[0]
    cycle(c, .02, uptime=0)
    assert c.state == 'STOPPED'  # firmware variants wrapping uptime, not saturation
    assert c.arm(.022)[0]


@pytest.mark.parametrize('thruster', range(1, 9))
@pytest.mark.parametrize('mode,value,expected', [('pwm', 1400, 1400), ('pwm', 1600, 1600),
                                               ('newtons', 1., 1544)])
def test_only_selected_wire_slot_moves_across_all_part_boundaries(thruster, mode, value, expected):
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16, thruster=thruster, input_mode=mode), 0.)
    ready(c)
    assert all(r['vector'] == (1500,)*8 for r in c.history)
    assert c.command(value, .05)
    frames = cycle(c, .06, 0)
    vector = [1500]*8
    vector[thruster-1] = expected
    assert frames[0x10] == struct.pack('<4H', c.seq, *vector[:3])
    assert frames[0x11] == struct.pack('<4H', c.seq, *vector[3:6])
    assert frames[0x12] == struct.pack('<3HBB', c.seq, *vector[6:], 1, 9)
    assert frames[0x13] == struct.pack('<3HBB', c.seq, 0, 0, 0, 9)
    assert c.history[-1]['vector'] == tuple(vector)


@pytest.mark.parametrize('channels', [(1, 2, 3, 4), (3, 4), (6, 7, 8), (1, 4, 7, 8), (8, 7, 4, 1)])
@pytest.mark.parametrize('mode,value,expected', [('pwm', 1400, 1400), ('pwm', 1600, 1600), ('newtons', 1., 1544)])
def test_shared_group_scalar_changes_only_mask_slots(channels, mode, value, expected):
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16, thrusters=channels, input_mode=mode), 0.)
    ready(c)
    assert all(r['vector'] == (1500,)*8 for r in c.history)
    assert c.command(value, .05)
    frames = cycle(c, .06, 0)
    vector = tuple(expected if n in channels else 1500 for n in range(1, 9))
    assert frames[0x10] == struct.pack('<4H', c.seq, *vector[:3])
    assert frames[0x11] == struct.pack('<4H', c.seq, *vector[3:6])
    assert frames[0x12] == struct.pack('<3HBB', c.seq, *vector[6:], 1, 9)
    assert frames[0x13] == struct.pack('<3HBB', c.seq, 0, 0, 0, 9)
    assert c.history[-1]['vector'] == vector


@pytest.mark.parametrize('duration', [2., 5.])
@pytest.mark.parametrize('mode,nonzero,zero', [('pwm', 1600, 1500), ('newtons', 1., 0.)])
def test_group_zero_and_nonzero_updates_cannot_extend_first_pulse(duration, mode, nonzero, zero):
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16, thrusters=(1, 2, 3, 4),
                                   input_mode=mode, max_active_s=duration), 0.)
    ready(c)
    assert c.command(nonzero, .05)
    for i in range(3, int((duration+.05)/.02)+2):
        t = i*.02
        c.command(zero if i % 2 else nonzero, t)
        frames = cycle(c, t, 0)
        if c.state == 'FAULT':
            break
    assert c.state == 'FAULT' and 'duration' in c.reason
    assert c.active_since == .05
    assert frames[0] == b'\x01'
    assert frames[0x12][6] == 0
    assert c.pwm == 1500


def test_direct_pwm_mode_is_explicit_and_same_mask_and_finite_duration():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16, input_mode='pwm'), 0.)
    ready(c)
    assert c.command(1600, .05)
    frames = cycle(c, .06, 0)
    assert struct.unpack('<4H', frames[0x10])[1:] == (1500, 1500, 1600)
    assert c.requested_n is None
    c.command(1601, .07)
    assert c.state == 'FAULT'


def test_slow_stream_deadline_does_not_drift_with_small_ros_jitter():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    slow = []
    for i in range(100):
        t = i*.02 + (i % 3)*.0002
        frames = cycle(c, t)
        if 0 in frames:
            slow.append(t)
    assert len(slow) == 20
    assert max(b-a for a, b in zip(slow, slow[1:])) < .121


def test_late_feedback_cannot_erase_missed_handshake_or_scheduler_deadline():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    cycle(c, 0.)
    assert c.arm(.002)[0]
    frames = c.tick(.02)
    c.sent(frames, .02)
    c.feedback(struct.pack('<BBHHBB', 2, 4, 10, c.seq, 0, 0), .9)
    assert c.state == 'FAULT'


@pytest.mark.parametrize('flags', [1, 2, 4, 8, 128])
def test_unexpected_output_flags_when_stopped_fault(flags):
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    cycle(c, 0.)
    c.feedback(struct.pack('<BBHHBB', 2, 36, 10, c.seq, flags, 0), .002)
    assert c.state == 'FAULT'


def test_no_board_grace_is_finite_despite_continued_neutral_sending():
    from hornet_can.bench import BenchConfig, BenchController
    c = BenchController(BenchConfig(voltage=16), 0.)
    for i in range(151):
        frames = c.tick(i*.02)
        c.sent(frames, i*.02)
    assert c.state == 'FAULT'
    assert 'initial grace' in c.reason
