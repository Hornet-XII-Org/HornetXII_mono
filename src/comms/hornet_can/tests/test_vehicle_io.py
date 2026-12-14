"""Vehicle sender transport tests: virtual CAN only, never physical I/O."""
import struct
from uuid import uuid4

import can
import pytest

from hornet_can.runtime import load_config
from hornet_can.vehicle_runtime import VehicleBridge


def test_disabled_vehicle_remains_receive_only(tmp_path):
    cfg = load_config()
    cfg.update(interface='virtual', channel=uuid4().hex, log_directory=str(tmp_path))
    bridge = VehicleBridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    try:
        bridge.poll()
        assert bridge.vehicle_tx_enabled is False
        assert bridge.status()['tx_permitted'] is False
        assert bridge.status()['vehicle']['state'] == 'DISABLED'
        with pytest.raises(PermissionError):
            bridge._send_batch([(0, b'\x00')])
        assert peer.recv(timeout=0) is None
    finally:
        bridge.close()
        assert peer.recv(timeout=0) is None
        peer.shutdown()


@pytest.fixture
def vehicle(tmp_path):
    from hornet_can.vehicle_control import VehicleConfig

    cfg = load_config()
    cfg.update(interface='virtual', channel=uuid4().hex, log_directory=str(tmp_path))
    now = [0.0]
    bridge = VehicleBridge(
        cfg, enable_tx=True, protocol_confirmed=True, mapping_confirmed=True,
        vehicle_config=VehicleConfig(voltage=16, max_skew_s=.5), clock=lambda: now[0],
        wall_clock_ns=lambda: 1_800_000_000_000_000_000 + round(now[0]*1e9))
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    try:
        yield bridge, peer, now
    finally:
        bridge.close()
        peer.shutdown()


def drain(peer):
    messages = []
    while (message := peer.recv(timeout=0)) is not None:
        messages.append(message)
    return messages


def ready_vehicle(vehicle):
    bridge, peer, now = vehicle
    for t, error in ((0., 36), (.02, 4), (.04, 0)):
        now[0] = t
        bridge.poll()
        drain(peer)
        peer.send(can.Message(arbitration_id=0x71, is_extended_id=False,
                              data=struct.pack('<BBHHBB', 2 if error else 1, error,
                                               1, bridge.controller.seq, 0, 0)))
        now[0] = t + .001
        bridge.poll()
        if t == 0.:
            assert bridge.arm()[0]
    assert bridge.controller.state == 'READY'
    return bridge, peer, now


def neutral_feedback(bridge, peer):
    drain(peer)
    peer.send(can.Message(arbitration_id=0x71, is_extended_id=False,
                          data=struct.pack('<BBHHBB', 1, 0, 1, bridge.controller.seq, 0, 0)))


@pytest.mark.parametrize('kind', ['missing', 'zero', 'negative', 'bool', 'float',
                                  'future', 'boundary', 'pre_ready', 'stale'])
def test_bad_receipt_metadata_is_observable_and_does_not_poison_fresh_vector(vehicle, kind):
    bridge, peer, now = ready_vehicle(vehicle)
    # Advance with real ACKs so a stale receipt is not disguised by another fault.
    for step in range(3, 17):
        now[0] = step*.02
        bridge.poll()
        neutral_feedback(bridge, peer)
    wall = bridge.wall_clock_ns()
    stamp = {'missing': None, 'zero': 0, 'negative': -1, 'bool': True,
             'float': float(wall), 'future': wall+1,
             'boundary': bridge.ready_receipt_boundary[0],
             'pre_ready': bridge.ready_receipt_boundary[0]-1,
             'stale': bridge.ready_receipt_boundary[0]+1}[kind]
    for channel in range(8):
        assert not bridge.command(channel, 1., received_timestamp_ns=stamp)
    status = bridge.status()['vehicle']
    assert status['state'] == 'READY'
    assert status['requested_n'] is None
    assert status['rejected_commands'] == 8
    assert status['last_command_rejection']
    for channel in range(8):
        assert bridge.command(channel, 1., received_timestamp_ns=wall)
    assert bridge.controller.state == 'RUNNING'


@pytest.mark.parametrize('expiring_channel', range(8))
def test_each_channel_expires_from_arrival_not_delayed_callback(vehicle, expiring_channel):
    bridge, peer, now = ready_vehicle(vehicle)
    now[0] = .05
    stamp = bridge.wall_clock_ns()
    now[0] = .08  # middleware queue time must count towards expiry
    bridge.poll()
    neutral_feedback(bridge, peer)
    for channel in range(8):
        assert bridge.command(channel, 1., received_timestamp_ns=stamp)
    assert bridge.controller.state == 'RUNNING'
    for step in range(5, 16):
        now[0] = step*.02
        bridge.poll()
        neutral_feedback(bridge, peer)
        for channel in range(8):
            if channel != expiring_channel:
                assert bridge.command(channel, 1., received_timestamp_ns=bridge.wall_clock_ns())
    now[0] = .301
    bridge.poll()
    assert bridge.controller.state == 'FAULT'
    assert 'per-channel command timeout' in bridge.controller.reason
    assert bridge.status()['vehicle']['per_channel_pwm_us'] == [1500] * 8


@pytest.mark.parametrize('wall', [None, 0, -1, True, 1.5])
def test_invalid_local_wall_clock_fails_closed(vehicle, wall):
    bridge, peer, now = ready_vehicle(vehicle)
    now[0] = .05
    bridge.wall_clock_ns = lambda: wall
    bridge.poll()
    assert bridge.controller.state == 'FAULT'
    assert 'clock' in bridge.controller.reason


@pytest.mark.parametrize('shift', [-.1, .1])
@pytest.mark.parametrize('operation', ['command', 'poll'])
def test_receipt_clock_jump_faults_closed_even_with_fresh_looking_stamp(vehicle, shift, operation):
    bridge, peer, now = ready_vehicle(vehicle)
    now[0] = .05
    wall = bridge.wall_clock_ns()
    bridge.wall_clock_ns = lambda: wall + round(shift*1e9)
    if operation == 'command':
        assert not bridge.command(0, 1., received_timestamp_ns=bridge.wall_clock_ns())
    else:
        bridge.poll()
    assert bridge.controller.state == 'FAULT'
    assert 'clock' in bridge.controller.reason
    assert bridge.status()['vehicle']['per_channel_pwm_us'] == [1500] * 8


def test_vehicle_startup_emits_complete_neutral_stop_set_and_locks_owner(vehicle):
    from hornet_can.vehicle_control import VehicleConfig

    bridge, peer, now = vehicle
    bridge.poll()
    sent = {message.arbitration_id: bytes(message.data) for message in drain(peer)}
    assert set(sent) == {0, 0x70, 0x10, 0x11, 0x12, 0x13}
    assert sent[0] == b'\x01'
    assert struct.unpack('<4H', sent[0x10])[1:] == (1500,) * 3
    assert struct.unpack('<4H', sent[0x11])[1:] == (1500,) * 3
    assert struct.unpack('<3HBB', sent[0x12])[1:] == (1500, 1500, 0, 9)
    assert bridge.status()['vehicle']['state'] == 'STOPPED'
    assert bridge.status()['vehicle']['configuration']['voltage'] == 16
    assert bridge.status()['vehicle']['configuration']['thrust_signs'] == (1,) * 8
    assert bridge.status()['vehicle']['hardware_enabled'] is False
    with pytest.raises(BlockingIOError):
        VehicleBridge(bridge.config, enable_tx=True, protocol_confirmed=True,
                      mapping_confirmed=True, vehicle_config=VehicleConfig(voltage=16),
                      clock=lambda: now[0])


def test_vehicle_faults_on_external_command_and_keeps_first_raw_evidence(vehicle):
    bridge, peer, now = vehicle
    peer.send(can.Message(arbitration_id=0, data=b'\x00', is_extended_id=False))
    bridge.poll()
    assert bridge.controller.state == 'FAULT'
    assert 'external transmitter' in bridge.controller.reason
    first = bridge.status()['vehicle']['first_fault']
    assert first['id'] == 0 and first['data'] == '00'
    now[0] = .02
    peer.send(can.Message(arbitration_id=0x88, data=bytes(8), is_error_frame=True,
                          is_extended_id=False))
    bridge.poll()
    assert bridge.status()['vehicle']['first_fault'] == first
    for message in drain(peer):
        if message.arbitration_id == 0:
            assert bytes(message.data) == b'\x01'


def test_protocol_bus_error_is_not_misreported_as_bus_off(vehicle):
    bridge, peer, now = vehicle
    peer.send(can.Message(arbitration_id=0x88, data=bytes(8), is_error_frame=True,
                          is_extended_id=False))
    bridge.poll()
    reason = bridge.controller.reason.lower()
    assert 'protocol' in reason and 'bus error' in reason
    assert 'bus-off' not in reason
    assert bridge.status()['vehicle']['first_fault']['id'] == 0x88


def test_send_failure_latches_without_recursive_send(vehicle, monkeypatch):
    bridge, peer, now = vehicle
    attempts = []

    def fail(*args, **kwargs):
        attempts.append(1)
        raise RuntimeError('fake send failed')

    monkeypatch.setattr(bridge.bus, 'send', fail)
    bridge.poll()
    assert bridge.controller.state == 'FAULT'
    assert len(attempts) == 1
    assert bridge.counters['tx_errors'] == 1
    assert 'fake send failed' in bridge.controller.reason
