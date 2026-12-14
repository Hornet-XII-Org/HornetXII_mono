"""Partial-frame fault recovery and lock release, using virtual CAN only."""
import json
import struct
from uuid import uuid4

import can
import pytest

from hornet_can.runtime import load_config
from hornet_can.vehicle_control import VehicleConfig
from hornet_can.vehicle_runtime import VehicleBridge


def take(peer):
    messages = []
    while (message := peer.recv(timeout=0)) is not None:
        messages.append(message)
    return messages


def acknowledge(peer, messages, error):
    seq = next(struct.unpack_from('<H', message.data)[0] for message in messages
               if message.arbitration_id == 0x12)
    data = struct.pack('<BBHHBB', 2 if error else 1, error, 1, seq, int(error == 0), 0)
    peer.send(can.Message(arbitration_id=0x71, data=data, is_extended_id=False))


@pytest.mark.parametrize('failure_index', range(6))
def test_each_partial_active_batch_faults_then_sends_complete_neutral_and_releases_lock(
        tmp_path, monkeypatch, failure_index):
    cfg = load_config()
    cfg.update(interface='virtual', channel='partial-' + uuid4().hex, log_directory=str(tmp_path))
    now = [0.0]

    def make_bridge():
        return VehicleBridge(cfg, enable_tx=True, protocol_confirmed=True,
                             mapping_confirmed=True, vehicle_config=VehicleConfig(voltage=16),
                             clock=lambda: now[0],
                             wall_clock_ns=lambda: 1_800_000_000_000_000_000 + round(now[0] * 1e9))

    bridge = make_bridge()
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    reopened = None
    try:
        bridge.poll()
        acknowledge(peer, take(peer), 36)
        now[0] = .01
        bridge.poll()
        assert bridge.arm()[0]
        now[0] = .02
        bridge.poll()
        acknowledge(peer, take(peer), 4)
        now[0] = .03
        bridge.poll()
        now[0] = .04
        bridge.poll()
        acknowledge(peer, take(peer), 0)
        now[0] = .05
        bridge.poll()
        assert bridge.controller.state == 'READY'
        # This transport-specific test feeds the pure controller directly; the
        # separate ROS tests verify the middleware receipt/generation boundary.
        for channel in range(8):
            assert bridge.controller.command(channel, 1.0, now[0])
        assert bridge.controller.state == 'RUNNING'
        original_send = bridge.bus.send
        attempts = []

        def failing_send(message, **kwargs):
            attempts.append(message.arbitration_id)
            if len(attempts) - 1 == failure_index:
                raise can.CanOperationError('injected partial batch failure')
            return original_send(message, **kwargs)

        monkeypatch.setattr(bridge.bus, 'send', failing_send)
        now[0] = .06
        bridge.poll()
        assert bridge.controller.state == 'FAULT'
        assert len(attempts) == failure_index + 1, 'no recursive stop retry in a failed batch'
        assert bridge.counters['tx_errors'] == 1
        take(peer)
        monkeypatch.setattr(bridge.bus, 'send', original_send)
        now[0] = .08
        bridge.poll()
        stopped = {message.arbitration_id: bytes(message.data) for message in take(peer)}
        assert stopped[0] == b'\x01'
        assert struct.unpack('<4H', stopped[0x10])[1:] == (1500,) * 3
        assert struct.unpack('<4H', stopped[0x11])[1:] == (1500,) * 3
        assert struct.unpack('<3HBB', stopped[0x12])[1:] == (1500, 1500, 0, 9)
        assert not bridge.arm()[0]
        bridge.close()
        records = [json.loads(line) for line in bridge.log.path.read_text().splitlines()]
        assert len(records) == bridge.log.counters['written']
        failures = [record for record in records if record.get('send_error')]
        assert len(failures) == 1
        assert failures[0]['id'] == attempts[-1]
        # A fresh process/session may acquire ownership after explicit shutdown.
        now[0] = .1
        reopened = make_bridge()
        assert reopened.controller.state == 'STOPPED'
    finally:
        if reopened is not None:
            reopened.close()
        bridge.close()
        peer.shutdown()
