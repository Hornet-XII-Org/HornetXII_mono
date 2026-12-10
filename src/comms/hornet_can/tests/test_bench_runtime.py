"""Real python-can virtual transport, never physical bus setup or TX."""
import json
import struct
import uuid
import can
import pytest
from hornet_can.bench import BenchConfig


def test_virtual_runtime_streams_feedback_conflict_and_shutdown(tmp_path):
    from hornet_can.bench_runtime import BenchRuntime
    channel = 'bench-test-' + uuid.uuid4().hex
    cfg = BenchConfig(voltage=16, channel=channel, log_directory=str(tmp_path))
    peer = can.Bus(interface='virtual', channel=channel, receive_own_messages=False)
    r = BenchRuntime(cfg, clock=lambda: 0.)
    try:
        r.step()
        frames = [peer.recv(.01) for _ in range(6)]
        assert {m.arbitration_id for m in frames} == {0, 0x70, 0x10, 0x11, 0x12, 0x13}
        assert all(not m.is_extended_id and not m.is_fd for m in frames)
        peer.send(can.Message(arbitration_id=0x71, is_extended_id=False,
                  data=struct.pack('<BBHHBB', 2, 36, 10, r.controller.seq, 0, 0)))
        r.step()
        assert r.controller.arm(.001)[0]
        peer.send(can.Message(arbitration_id=0x10, is_extended_id=False, data=bytes(8)))
        r.step()
        assert r.controller.state == 'FAULT'
        assert 'conflict' in r.controller.reason
        assert r.status()['hardware_enabled'] is False
    finally:
        r.close()
        peer.shutdown()
    records = [json.loads(s) for s in r.log.path.read_text().splitlines()]
    assert {'tx', 'rx'} <= {s['direction'] for s in records}
    assert all('decoded' in s and 'data' in s for s in records)
    assert len([s for s in records if s['direction'] == 'tx' and s['id'] == 0]) >= 3
    assert all(s['data'] == '01' for s in records if s['direction'] == 'tx' and s['id'] == 0)


@pytest.mark.parametrize('thruster', range(1, 9))
def test_status_selected_pwm_and_truthful_legacy_t3(tmp_path, thruster):
    from hornet_can.bench_runtime import BenchRuntime
    from test_bench import ready
    now = [0.]
    r = BenchRuntime(BenchConfig(voltage=16, thruster=thruster, input_mode='pwm',
                     channel=uuid.uuid4().hex, log_directory=str(tmp_path)), clock=lambda: now[0])
    try:
        # Exercise the real handshake against deterministic synthetic feedback.
        ready(r.controller)
        assert r.controller.command(1600, .05)
        now[0] = .06
        status = r.status()
        assert status['selected_thruster'] == thruster
        assert status['pwm_selected_us'] == 1600
        assert status['pwm_t3_us'] == (1600 if thruster == 3 else 1500)
        r.controller.stop(.06)
        assert r.status()['pwm_selected_us'] == r.status()['pwm_t3_us'] == 1500
    finally:
        r.close()


@pytest.mark.parametrize('channels', [(1, 2, 3, 4), (6, 7, 8)])
@pytest.mark.parametrize('end', ['stop', 'fault'])
def test_group_status_reports_full_truthful_vector(tmp_path, channels, end):
    from hornet_can.bench_runtime import BenchRuntime
    from test_bench import ready
    r = BenchRuntime(BenchConfig(voltage=16, thrusters=channels, input_mode='pwm',
                     channel=uuid.uuid4().hex, log_directory=str(tmp_path)), clock=lambda: .06)
    try:
        ready(r.controller)
        assert r.controller.command(1600, .05)
        status = r.status()
        assert status['selected_thrusters'] == list(channels)
        assert status['selected_thruster'] is None
        assert status['pwm_selected_us'] == 1600
        assert status['per_channel_pwm_us'] == [1600 if n in channels else 1500 for n in range(1, 9)]
        assert status['pwm_t3_us'] == (1600 if 3 in channels else 1500)
        if end == 'stop':
            r.controller.stop(.06)
        else:
            r.controller.fault('injected', .06)
        assert r.status()['per_channel_pwm_us'] == [1500]*8
    finally:
        r.close()


@pytest.mark.parametrize('group_first', [True, False])
def test_group_and_single_share_same_transport_lock(tmp_path, group_first):
    from dataclasses import replace
    from hornet_can.bench_runtime import BenchRuntime
    single = BenchConfig(voltage=16, channel=uuid.uuid4().hex, log_directory=str(tmp_path))
    group = replace(single, thrusters=(1, 2, 3, 4))
    first, second = (group, single) if group_first else (single, group)
    owner = BenchRuntime(first)
    opened = []
    try:
        with pytest.raises(BlockingIOError):
            BenchRuntime(second, bus_factory=lambda **kw: opened.append(kw))
        assert not opened
    finally:
        owner.close()


@pytest.mark.parametrize('channels', [[], [1], [1, 1], [True, 2], [1., 2], [1, 9], [1, 2, 3, 4, 5]])
def test_runtime_revalidates_bad_group_before_bus_open(channels):
    from hornet_can.bench_runtime import BenchRuntime
    config = BenchConfig(voltage=16)
    # Deliberately bypass frozen construction to exercise runtime trust boundary.
    object.__setattr__(config, 'thrusters', channels)
    opened = []
    with pytest.raises(ValueError):
        BenchRuntime(config, bus_factory=lambda **kw: opened.append(kw))
    assert not opened


@pytest.mark.parametrize('mode,value,pwm', [('pwm', 1600, 1600), ('newtons', 1., 1544)])
def test_virtual_group_full_handshake_shared_command_and_atomic_parts(tmp_path, mode, value, pwm):
    from hornet_can.bench_runtime import BenchRuntime
    now = [0.]
    channel = uuid.uuid4().hex
    peer = can.Bus(interface='virtual', channel=channel, receive_own_messages=False)
    r = BenchRuntime(BenchConfig(voltage=16, thrusters=(1, 2, 3, 4), input_mode=mode,
                     channel=channel, log_directory=str(tmp_path)), clock=lambda: now[0])
    applied = []
    def exchange(t, error):
        now[0] = t
        r.step()
        parts = {}
        while (msg := peer.recv(0)) is not None:
            if msg.arbitration_id in (0x10, 0x11, 0x12):
                parts[msg.arbitration_id] = bytes(msg.data)
                if len(parts) < 3:
                    # No complete set is applied until C arrives.
                    assert msg.arbitration_id != 0x12
        assert set(parts) == {0x10, 0x11, 0x12}
        assert len({struct.unpack_from('<H', d)[0] for d in parts.values()}) == 1
        seq = struct.unpack_from('<H', parts[0x12])[0]
        vector = (*struct.unpack('<4H', parts[0x10])[1:], *struct.unpack('<4H', parts[0x11])[1:],
                  *struct.unpack('<3HBB', parts[0x12])[1:3])
        applied.append(vector)
        assert parts[0x12][7] == 9
        peer.send(can.Message(arbitration_id=0x71, is_extended_id=False,
                  data=struct.pack('<BBHHBB', 2 if error else 1, error, 10, seq, 0, 0)))
        now[0] += .001
        r.step()
        return parts
    try:
        exchange(0., 36)
        assert r.controller.arm(.002)[0]
        exchange(.02, 4)
        exchange(.04, 0)
        assert r.controller.state == 'READY'
        assert applied == [(1500,)*8]*3
        assert r.controller.command(value, .05)
        parts = exchange(.06, 0)
        assert applied[-1] == (pwm,)*4+(1500,)*4
        assert parts[0x10][2:] == struct.pack('<3H', pwm, pwm, pwm)
        assert parts[0x11][2:] == struct.pack('<3H', pwm, 1500, 1500)
        r.controller.stop(.07)
        parts = exchange(.08, 36)
        assert applied[-1] == (1500,)*8
        assert parts[0x12][6] == 0
    finally:
        r.close()
        peer.shutdown()


def test_exclusive_lock_is_acquired_before_open(tmp_path):
    from hornet_can.bench_runtime import BenchRuntime
    cfg = BenchConfig(voltage=16, channel='locked-'+uuid.uuid4().hex, log_directory=str(tmp_path))
    first = BenchRuntime(cfg)
    opened = []
    try:
        with pytest.raises((BlockingIOError, RuntimeError)):
            BenchRuntime(cfg, bus_factory=lambda **kw: opened.append(kw))
        assert not opened
    finally:
        first.close()


def test_send_failure_is_bounded_no_recursive_retry(tmp_path):
    from hornet_can.bench_runtime import BenchRuntime
    class Broken:
        calls = 0
        def recv(self, timeout):
            return None
        def send(self, msg, timeout):
            assert 0 < timeout <= .003
            self.calls += 1
            raise can.CanError('injected failure')
        def shutdown(self):
            pass
    bus = Broken()
    r = BenchRuntime(BenchConfig(voltage=16, channel=uuid.uuid4().hex,
                     log_directory=str(tmp_path)), bus_factory=lambda **kw: bus)
    try:
        r.step()
        assert bus.calls == 1
        assert r.controller.state == 'FAULT'
        r.step()  # same time: no catch-up/retry
        assert bus.calls == 1
    finally:
        r.close()
    assert bus.calls <= 4


@pytest.mark.parametrize('bad', ['extended', 'remote', 'fd', 'short', 'error', 'recv_error'])
def test_bad_feedback_and_transport_errors_fail_closed(tmp_path, bad):
    from hornet_can.bench_runtime import BenchRuntime
    class Bus:
        def __init__(self):
            self.once = True
            self.sent = []
        def recv(self, timeout):
            if not self.once:
                return None
            self.once = False
            if bad == 'recv_error':
                raise can.CanError('RX failed')
            return can.Message(arbitration_id=0x71, data=bytes(4 if bad == 'short' else 8),
                               is_extended_id=bad == 'extended', is_remote_frame=bad == 'remote',
                               is_fd=bad == 'fd', is_error_frame=bad == 'error')
        def send(self, msg, timeout):
            self.sent.append(msg)
        def shutdown(self):
            pass
    bus = Bus()
    r = BenchRuntime(BenchConfig(voltage=16, channel=uuid.uuid4().hex,
                     log_directory=str(tmp_path)), bus_factory=lambda **kw: bus)
    try:
        r.step()
        assert r.controller.state == 'FAULT'
        assert {m.arbitration_id: bytes(m.data) for m in bus.sent}[0] == b'\x01'
    finally:
        r.close()


def test_slow_batch_aborts_remaining_frames_and_no_catchup(tmp_path):
    from hornet_can.bench_runtime import BenchRuntime
    now = [0.]
    class Slow:
        calls = 0
        def recv(self, timeout):
            return None
        def send(self, msg, timeout):
            self.calls += 1
            now[0] += .013  # backend violating requested timeout
        def shutdown(self):
            pass
    bus = Slow()
    r = BenchRuntime(BenchConfig(voltage=16, channel=uuid.uuid4().hex,
                     log_directory=str(tmp_path)), clock=lambda: now[0], bus_factory=lambda **kw: bus)
    try:
        r.step()
        assert bus.calls == 2
        assert r.controller.state == 'FAULT'
        assert r.max_batch_ms >= 25
        assert not r.controller.history
        calls = bus.calls
        r.step()
        # send overrun may not create an immediate catch-up burst.
        assert bus.calls == calls
    finally:
        r.close()
