"""Whole-vehicle runtime uses only in-memory CAN in these tests."""
import importlib
import importlib.util

import pytest


def runtime_module():
    assert importlib.util.find_spec('hornet_can.vehicle_runtime'), 'vehicle runtime missing'
    return importlib.import_module('hornet_can.vehicle_runtime')


def test_led_health_requires_progressing_feedback_and_no_latch_without_mutating_control():
    import struct
    from hornet_can.vehicle_control import VehicleConfig, VehicleController

    bridge = runtime_module().VehicleBridge.__new__(runtime_module().VehicleBridge)
    bridge.closed = bridge.io_fault = False
    bridge.controller = VehicleController(VehicleConfig(voltage=16), 0.)
    c = bridge.controller
    assert not bridge.led_healthy(0.)
    frames = c.tick(0.)
    c.sent(frames, 0.)
    c.feedback(struct.pack('<BBHHBB', 2, 6, 1, c.seq, 0, 0), .001)
    assert not bridge.led_healthy(.002), 'startup grace is not evidence of healthy feedback'
    c.feedback(struct.pack('<BBHHBB', 2, 36, 1, c.seq, 0, 0), .003)
    assert bridge.led_healthy(.004), 'fresh disarmed-neutral ACK is healthy without arming'
    assert not bridge.led_healthy(.302), 'frozen ACK must not stay green'
    assert c.state == 'STOPPED' and not c.latched, 'advisory query cannot alter control'
    c.stop(.005)
    assert not bridge.led_healthy(.006), 'operator-stop latch must not look ready to arm'
    c.fault('injected fault', .007)
    assert not bridge.led_healthy(.008)


def test_receive_only_led_health_rejects_io_fault_and_closed_bridge():
    from hornet_can.runtime import Bridge
    bridge = Bridge.__new__(Bridge)
    bridge.closed = bridge.io_fault = False
    assert bridge.led_healthy(0.)
    bridge.io_fault = True
    assert not bridge.led_healthy(0.)
    bridge.io_fault = False
    bridge.closed = True
    assert not bridge.led_healthy(0.)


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
