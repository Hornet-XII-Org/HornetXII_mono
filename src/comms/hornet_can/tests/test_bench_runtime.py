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
