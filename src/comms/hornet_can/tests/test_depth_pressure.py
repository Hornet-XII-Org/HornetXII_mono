"""User-confirmed SNS_DEPTH pressure layout; fixtures are synthetic, not MCU captures."""
import struct

import pytest

from hornet_can.protocol import decode


def test_depth_pressure_wire_order_scale_and_signed_difference():
    # 111.13 kPa measured, 101.32 kPa baseline, sensor tick 0x12345678.
    payload = bytes.fromhex('692b942778563412')
    assert decode(0x20, payload) == {
        'pressure_pa': 111130, 'surface_pressure_pa': 101320,
        'relative_pressure_pa': 9810, 't_us': 0x12345678,
    }
    assert decode(0x20, struct.pack('<HHI', 10131, 10132, 0xffffffff)) == {
        'pressure_pa': 101310, 'surface_pressure_pa': 101320,
        'relative_pressure_pa': -10, 't_us': 0xffffffff,
    }


@pytest.mark.parametrize('measured,baseline,pressure,surface,relative', [
    (0, 0, 0, 0, 0),
    (65534, 0, 655340, 0, 655340),
    (0, 65534, 0, 655340, -655340),
    (65535, 10132, None, 101320, None),
    (11113, 65535, 111130, None, None),
    (65535, 65535, None, None, None),
])
def test_depth_pressure_boundaries_and_independent_invalid_fields(
        measured, baseline, pressure, surface, relative):
    assert decode(0x20, struct.pack('<HHI', measured, baseline, 9)) == {
        'pressure_pa': pressure, 'surface_pressure_pa': surface,
        'relative_pressure_pa': relative, 't_us': 9,
    }


@pytest.mark.parametrize('size', [0, 1, 2, 3, 4, 5, 6, 7, 9])
def test_depth_pressure_rejects_legacy_truncated_and_oversized_packets(size):
    with pytest.raises(ValueError):
        decode(0x20, bytes(size))


def test_depth_pressure_virtual_receive_status_metadata_and_raw_log(tmp_path):
    import json
    from uuid import uuid4

    import can
    from hornet_can.ros_node import scalar_metadata
    from hornet_can.runtime import Bridge, load_config

    cfg = load_config()
    cfg.update(interface='virtual', channel='depth-pressure-' + uuid4().hex,
               log_directory=str(tmp_path))
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    payload = bytes.fromhex('692b942778563412')
    expected = {'pressure_pa': 111130, 'surface_pressure_pa': 101320,
                'relative_pressure_pa': 9810, 't_us': 0x12345678}
    try:
        peer.send(can.Message(arbitration_id=0x20, data=payload, is_extended_id=False))
        bridge.poll(now=1)
        assert bridge.status(now=1)['latest']['ID_SNS_DEPTH']['decoded'] == expected
        assert len(bridge.decoded_events) == 1
        event = json.loads(scalar_metadata(bridge.decoded_events[0]))
        assert event['decoded'] == expected
        assert event['data'] == payload.hex()
        assert event['header_time_source'] == 'host_system_receive_approximate'
        peer.send(can.Message(arbitration_id=0x20, data=bytes(6), is_extended_id=False))
        bridge.poll(now=2)
        latest = bridge.status(now=2)['latest']['ID_SNS_DEPTH']
        assert latest['decoded'] is None and latest['decode_error']
        assert not bridge.decoded_events
        assert peer.recv(timeout=0) is None
        assert bridge.counters['tx_frames'] == 0
    finally:
        bridge.close()
        peer.shutdown()
    records = [json.loads(line) for line in bridge.log.path.read_text().splitlines()]
    assert len(records) == bridge.log.counters['written'] == 2
    assert records[0]['data'] == payload.hex()
    assert records[0]['decoded'] == expected
    assert records[1]['decoded'] is None and records[1]['decode_error']
