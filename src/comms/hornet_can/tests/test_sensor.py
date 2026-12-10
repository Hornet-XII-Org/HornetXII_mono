import importlib.util
import importlib
import struct
import pytest


def assembler(**kwargs):
    assert importlib.util.find_spec('hornet_can.sensor'), 'sensor implementation missing'
    return importlib.import_module('hornet_can.sensor').Assembler([0x21, 0x22, 0x25], **kwargs)


def parts(seq=5, tick=123):
    return [(0x21, struct.pack('<3hH', 8192, 0, -8192, seq)),
            (0x22, struct.pack('<3hH', 655, 0, -655, seq)),
            (0x25, struct.pack('<IH', tick, seq))]


def test_sample_only_once_after_complete_reordered_parts():
    a = assembler()
    p = parts()
    assert a.feed(*p[2], now=1) is None
    assert a.feed(*p[0], now=1.001) is None
    assert a.feed(*p[0], now=1.002) is None
    sample = a.feed(*p[1], now=1.003)
    assert sample['acceleration'][0] == pytest.approx(9.80665)
    assert sample['angular_velocity'][0] == pytest.approx(0.1745329252)
    assert sample['tick_us'] == 123 and sample['sequence'] == 5
    assert sample['receive_monotonic'] == 1.003
    for part in p:
        assert a.feed(*part, now=1.004) is None


def test_wire_time_has_no_status_and_no_reset_replay():
    a = assembler()
    for p in parts(100, 500):
        sample = a.feed(*p, now=1)
    assert 'status' not in sample
    for p in parts(0, 0):  # reboot needs a new receiver session, not an implicit reset
        assert a.feed(*p, now=2) is None
    for p in parts(100, 500):
        assert a.feed(*p, now=3) is None
    assert a.feed(0x25, parts(101)[2][1] + b'\x00\x00', now=3) is None
    assert not a.pending


@pytest.mark.parametrize('now', [float('nan'), float('inf'), -1, True])
def test_invalid_assembly_clock_does_not_poison_pending(now):
    a = assembler()
    assert a.feed(*parts()[0], now=now) is None
    assert not a.pending and a.counters['invalid_clock'] == 1


def test_expiration_capacity_frame_masks_gaps_and_sequence_wrap():
    a = assembler(timeout=0.02, capacity=2)
    for seq in range(4):
        a.feed(*parts(seq)[0], now=seq*.001)
    assert len(a.pending) <= 2
    assert a.feed(*parts(3)[1], now=.1) is None
    assert a.feed(*parts(3)[2], now=.101) is None
    for flag in ('is_extended_id', 'is_remote_frame', 'is_fd', 'is_error_frame'):
        assert a.feed(*parts()[0], now=.11, **{flag: True}) is None
    assert a.feed(0x21, b'bad', now=.11) is None
    assert a.feed(0x21, parts()[0][1], now=.11, dlc=7) is None
    assert a.feed(0x777, b'unknown', now=.11) is None
    a = assembler()
    for part in parts(65535, 0xfffffff0):
        sample = a.feed(*part, now=1)
    assert sample['gap'] == 0
    for part in parts(1, 20):
        sample = a.feed(*part, now=1.01)
    assert sample['gap'] == 1
    assert sample['tick_delta_us'] == 36
    for part in parts(0, 25):
        assert a.feed(*part, now=1.02) is None
    for part in parts(2, 10):
        sample = a.feed(*part, now=1.03)
    assert sample['tick_delta_us'] is None  # backward/reboot, not fabricated unwrapping
    assert a.counters['tick_discontinuity'] == 1
