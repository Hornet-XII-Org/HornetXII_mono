import importlib.util
import importlib
import json
import struct
from uuid import uuid4
import can
import pytest


def runtime():
    assert importlib.util.find_spec('hornet_can.runtime'), 'runtime implementation missing'
    return importlib.import_module('hornet_can.runtime')


def test_default_config_and_bus_open_are_receive_only(tmp_path):
    m = runtime()
    cfg = m.load_config()
    assert cfg['interface'] == 'socketcan' and cfg['channel'] == 'can0'
    assert cfg['enable_tx'] is False and cfg['protocol_confirmed'] is False
    assert cfg['sensor_ids'] == [0x21, 0x22, 0x25] and cfg['thrust_ids'] == [None]*3
    calls = []
    def factory(**kwargs):
        calls.append(kwargs)
        return object()
    m.open_bus(cfg, factory=factory)
    assert calls == [dict(interface='socketcan', channel='can0', ignore_config=True, receive_own_messages=False)]
    path = tmp_path / 'bad.yaml'
    for text in ('enable_tx: "false"', 'interface: pcan', 'sensor_ids: [0, 2, 3]', 'log_queue_size: 0', 'unknown: true'):
        path.write_text(text)
        with pytest.raises(ValueError):
            m.load_config(path)


@pytest.mark.parametrize('permitted', [False, True])
def test_direct_socketcan_send_is_blocked_even_with_all_flags_enabled(permitted):
    from types import SimpleNamespace
    from hornet_can.core import Frame

    m = runtime()
    bridge = m.Bridge.__new__(m.Bridge)  # Never construct or open an actual bus.
    bridge.config = m.validate_config(dict(
        interface='socketcan', enable_tx=True, protocol_confirmed=True,
        heartbeat_layout_confirmed=True, sensor_protocol_confirmed=True,
        thrust_ids=[0x10, 0x11, 0x12], sensor_ids=[0x21, 0x22, 0x25],
        thrust_limits_n=[10.]*8))
    bridge.safety = SimpleNamespace(permitted=permitted)
    bridge.bus = SimpleNamespace(send=lambda *a, **kw: pytest.fail('bus.send reached'))
    with pytest.raises(PermissionError, match='physical TX is intentionally unsupported'):
        bridge._send(Frame(0x10, bytes(8)))


def test_virtual_receive_logs_every_frame_and_publishes_complete_only(tmp_path):
    m = runtime()
    channel = 'hornet-test-' + uuid4().hex
    cfg = m.load_config()
    cfg.update(interface='virtual', channel=channel, log_directory=str(tmp_path),
               sensor_protocol_confirmed=True, sensor_ids=[0x21, 0x22, 0x25])
    bridge = m.Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)
    samples = []
    total = 0
    try:
        for seq in range(40):
            # Simulated 200 Hz acquisition ticks, no ROS timer duplicates.
            for aid, data in [(0x25, struct.pack('<IH', seq*5000, seq)),
                              (0x22, struct.pack('<3hH', 655, 0, 0, seq)),
                              (0x21, struct.pack('<3hH', 8192, 0, 0, seq))]:
                peer.send(can.Message(arbitration_id=aid, data=data, is_extended_id=False))
                total += 1
            samples.extend(bridge.poll())
        for message in [can.Message(arbitration_id=0x777, data=b'unknown', is_extended_id=False),
                        can.Message(arbitration_id=0x21, data=b'x', is_extended_id=False),
                        can.Message(arbitration_id=0x21, data=b'12345678', is_extended_id=True),
                        can.Message(arbitration_id=0x21, dlc=8, is_remote_frame=True, is_extended_id=False),
                        can.Message(arbitration_id=0x21, data=b'12345678', is_fd=True, is_extended_id=False),
                        can.Message(arbitration_id=0x21, data=b'12345678', is_error_frame=True, is_extended_id=False)]:
            peer.send(message)
            total += 1
        assert bridge.poll() == []
        assert bridge.poll() == []
        assert len(samples) == 40
        assert samples[-1]['tick_delta_us'] == 5000
        assert bridge.status()['rx_frames'] == total
        assert bridge.status()['sensor']['rejected'] == 6
        assert peer.recv(timeout=.01) is None  # bridge emitted no traffic
    finally:
        bridge.close()
        peer.shutdown()
    records = [json.loads(s) for s in bridge.log.path.read_text().splitlines()]
    assert len(records) == total
    assert records[-1]['is_error_frame'] is True
    assert records[-2]['is_fd'] is True
    assert records[-3]['is_remote_frame'] is True
    assert bridge.status()['log']['written'] == total


def test_named_raw_logging_and_monitor_are_independent_of_decoder(tmp_path):
    from hornet_can.registry import ID_REGISTRY
    m = runtime()
    cfg = m.load_config()
    cfg.update(interface='virtual', channel='hornet-monitor-'+uuid4().hex,
               log_directory=str(tmp_path), heartbeat_timeout_s=.5,
               heartbeat_timeouts_s={'ID_SNS_HEARTBEAT': 1.})
    bridge = m.Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    messages = [can.Message(arbitration_id=aid, data=b'x', is_extended_id=False)
                for aid in ID_REGISTRY.values()]
    messages += [can.Message(arbitration_id=0x71, data=b'x', is_extended_id=False, **{f: True})
                 for f in ('is_remote_frame', 'is_error_frame', 'is_fd')]
    messages += [can.Message(arbitration_id=0x71, data=b'x', is_extended_id=True),
                 can.Message(arbitration_id=0x71, data=b'x', dlc=8, is_extended_id=False),
                 can.Message(arbitration_id=0x501, data=b'old', is_extended_id=False),
                 can.Message(arbitration_id=0x777, data=b'unknown', is_extended_id=False)]
    try:
        assert bridge.status(now=0)['heartbeat']['boards']['ID_THR_HEARTBEAT']['state'] == 'NEVER_SEEN'
        for message in messages:
            peer.send(message)
        assert bridge.poll(now=1) == []
        status = bridge.status(now=1.6)
        assert status['heartbeat']['boards']['ID_THR_HEARTBEAT']['state'] == 'TIMED_OUT'
        assert status['heartbeat']['boards']['ID_THR_HEARTBEAT']['count'] == 1
        assert status['heartbeat']['boards']['ID_SNS_HEARTBEAT']['state'] == 'RECEIVING'
        assert status['heartbeat']['counters']['invalid_frames'] == 5
        assert bridge.assembler is None and not status['tx_permitted']
        assert peer.recv(timeout=.01) is None
    finally:
        bridge.close()
        peer.shutdown()
    records = [json.loads(line) for line in bridge.log.path.read_text().splitlines()]
    assert len(records) == len(messages) == bridge.counters['rx_frames']
    assert [r['message_name'] for r in records[:len(ID_REGISTRY)]] == list(ID_REGISTRY)
    assert all(r['message_name'] == 'UNKNOWN' for r in records[-7:-3])
    assert records[-3]['message_name'] == 'ID_THR_HEARTBEAT'  # malformed payload still raw named ID
    assert records[-2]['message_name'] == records[-1]['message_name'] == 'UNKNOWN'
    assert all('team' in r for r in records)


@pytest.mark.parametrize('changes', [dict(heartbeat_timeout_s=True), dict(heartbeat_timeout_s=float('nan')),
    dict(heartbeat_timeouts_s={'ID_JETSON_HEARTBEAT': 2}), dict(heartbeat_timeouts_s=None)])
def test_config_validates_heartbeat_timeouts(changes):
    with pytest.raises(ValueError):
        runtime().validate_config(changes)


def test_virtual_transmit_uses_safety_and_receive_errors_latch(tmp_path):
    m = runtime()
    cfg = m.load_config()
    cfg.update(interface='virtual', channel='hornet-tx-' + uuid4().hex, log_directory=str(tmp_path),
               thruster_voltage_v=16., enable_tx=True, protocol_confirmed=True, thrust_ids=[0x10, 0x11, 0x12], thrust_limits_n=[10.]*8)
    bridge = m.Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    try:
        assert bridge.safety.arm(1)
        for i in range(8):
            bridge.safety.update(i, 1, 1.01)
        bridge.poll(now=1.02)
        received = [peer.recv(timeout=.1) for _ in range(3)]
        assert [f.arbitration_id for f in received] == [0x10, 0x11, 0x12]
        bridge.bus.shutdown()  # real python-can receive error, not fake API response
        assert bridge.poll(now=1.03) == []
        assert bridge.safety.state == 'FAULT'
        count = bridge.status()['rx_errors']
        assert bridge.poll(now=1.04) == []
        assert bridge.status()['rx_errors'] == count == 1
    finally:
        bridge.close()
        peer.shutdown()
