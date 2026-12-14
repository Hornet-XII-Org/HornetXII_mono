"""Whole-vehicle runtime uses only in-memory CAN in these tests."""
import importlib
import importlib.util

import pytest


def runtime_module():
    assert importlib.util.find_spec('hornet_can.vehicle_runtime'), 'vehicle runtime missing'
    return importlib.import_module('hornet_can.vehicle_runtime')


def test_physical_vehicle_requires_explicit_permission_before_open(monkeypatch):
    m = runtime_module()
    from hornet_can.runtime import load_config
    import hornet_can.runtime

    opened = []
    monkeypatch.setattr(hornet_can.runtime, 'open_bus', lambda cfg: opened.append(cfg))
    with pytest.raises(PermissionError):
        m.VehicleBridge(load_config(), enable_tx=True)
    assert opened == []


def test_receive_observer_retains_malformed_frames_before_fault(tmp_path):
    import can
    from hornet_can.runtime import Bridge, load_config
    from uuid import uuid4

    cfg = load_config()
    cfg.update(interface='virtual', channel=uuid4().hex, log_directory=str(tmp_path))
    observed = []
    bridge = Bridge(cfg, frame_observer=lambda record, now: observed.append((record, now)))
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    try:
        peer.send(can.Message(arbitration_id=0x71, data=b'bad', is_extended_id=False))
        peer.send(can.Message(arbitration_id=0x88, data=bytes(8), is_error_frame=True,
                              is_extended_id=False))
        bridge.poll(now=1.0)
        assert len(observed) == 2
        assert observed[0][0]['decode_error']
        assert observed[1][0]['is_error_frame'] is True
        assert all(now == 1.0 for record, now in observed)
        assert peer.recv(timeout=0) is None
    finally:
        bridge.close()
        peer.shutdown()
    assert bridge.log.counters['written'] == 2


def test_observer_failure_latches_receive_fault_without_transmitting(tmp_path):
    import can
    from hornet_can.runtime import Bridge, load_config
    from uuid import uuid4

    def fail(record, now):
        raise RuntimeError('observer failed')

    cfg = load_config()
    cfg.update(interface='virtual', channel=uuid4().hex, log_directory=str(tmp_path))
    bridge = Bridge(cfg, frame_observer=fail)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    try:
        peer.send(can.Message(arbitration_id=0x74, data=b'\xff', is_extended_id=False))
        assert bridge.poll(now=1.0) == []
        assert bridge.io_fault
        assert 'observer failed' in bridge.safety.reason
        assert peer.recv(timeout=0) is None
    finally:
        bridge.close()
        peer.shutdown()
