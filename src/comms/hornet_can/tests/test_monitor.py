import json
import math

import pytest


def test_confirmed_registry_is_exact_unique_and_names_only_classic_data():
    from hornet_can import registry as r
    expected = dict(ID_JETSON_THR_TSTOP=0x00, ID_SNS_LEAK=0x01,
        ID_JETSON_THR_A=0x10, ID_JETSON_THR_B=0x11, ID_JETSON_THR_C=0x12,
        ID_JETSON_THR_SERVO=0x13, ID_JETSON_ACO_CMD=0x18, ID_SNS_DEPTH=0x20,
        ID_SNS_IMU_ACC=0x21, ID_SNS_IMU_GYR=0x22, ID_SNS_MAG=0x23,
        ID_SNS_HALL=0x24, ID_SNS_IMU_TIME=0x25, ID_ACO_AZIMUTH=0x40,
        ID_ACO_MAGNITUDE=0x41, ID_ACO_COMM=0x42, ID_ACO_BEARING=0x43,
        ID_POWER_VI1=0x50, ID_POWER_VI2=0x51, ID_JETSON_HEARTBEAT=0x70,
        ID_THR_HEARTBEAT=0x71, ID_SNS_HEARTBEAT=0x72,
        ID_ACO_HEARTBEAT=0x73, ID_POWER_HEARTBEAT=0x74)
    assert dict(r.ID_REGISTRY) == expected
    assert len(set(expected.values())) == len(expected)
    for name, value in expected.items():
        assert getattr(r, name) == value
        assert r.identify(value)['message_name'] == name
        assert r.identify(value)['team'] != 'UNKNOWN'
    assert r.identify(0x42)['reserved'] is True
    assert r.identify(0x01)['message_name'] == 'ID_SNS_LEAK'
    for value in (0x501, 0x777, True, -1, 0x800):
        assert r.identify(value)['message_name'] == 'UNKNOWN'
    for flag in ('is_extended_id', 'is_remote_frame', 'is_error_frame', 'is_fd'):
        assert r.identify(0x71, **{flag: True})['message_name'] == 'UNKNOWN'
    from hornet_can.core import RESERVED
    assert 0 in RESERVED and 0x70 in RESERVED and 0x501 not in RESERVED


def test_monitor_lifecycle_entire_session_stats_and_recovery():
    from hornet_can.monitor import HeartbeatMonitor
    m = HeartbeatMonitor(timeout_s=2, timeouts={'ID_SNS_HEARTBEAT': 3})
    status = m.status(0)
    assert len(status['boards']) == 4
    assert {b['state'] for b in status['boards'].values()} == {'NEVER_SEEN'}
    b = status['boards']['ID_THR_HEARTBEAT']
    assert b['age_s'] is None and b['observed_hz'] is None and b['count'] == 0
    assert m.feed(0x71, b'\x01', now=1, dlc=1)
    assert m.feed(0x71, b'\x01', now=1.5, dlc=1)  # unchanged payload is alive
    b = m.status(3.5)['boards']['ID_THR_HEARTBEAT']
    assert b['state'] == 'RECEIVING'  # timeout only if age > threshold
    assert b['observed_hz'] == 2 and b['max_gap_s'] == .5 and b['age_s'] == 2
    assert m.status(3.5001)['boards']['ID_THR_HEARTBEAT']['state'] == 'TIMED_OUT'
    assert m.feed(0x71, b'', now=5, dlc=0)
    b = m.status(5)['boards']['ID_THR_HEARTBEAT']
    assert b['state'] == 'RECEIVING' and b['count'] == 3
    assert b['last_seen_monotonic'] == 5 and b['age_s'] == 0
    assert b['observed_hz'] == .5 and b['max_gap_s'] == 3.5
    assert b['payload_hex'] == '' and b['dlc'] == 0 and b['dlc_changes'] == 1
    assert m.feed(0x72, b'12345678', now=5, dlc=8)
    assert m.status(7.1)['boards']['ID_SNS_HEARTBEAT']['state'] == 'RECEIVING'
    assert m.status(8.1)['boards']['ID_SNS_HEARTBEAT']['state'] == 'TIMED_OUT'
    json.dumps(m.status(9), allow_nan=False)


def test_monitor_rejects_nonclassic_malformed_and_clock_regression():
    from hornet_can.monitor import HeartbeatMonitor
    m = HeartbeatMonitor()
    for flag in ('is_extended_id', 'is_remote_frame', 'is_error_frame', 'is_fd'):
        assert not m.feed(0x71, b'x', now=1, dlc=1, **{flag: True})
    for data, dlc in ((b'x', 0), (b'', 1), (b'123456789', 9), (b'', -1), (b'x', True), (b'x', 1.0)):
        assert not m.feed(0x71, data, now=1, dlc=dlc)
    for now in (math.nan, math.inf, -math.inf, True, -1):
        assert not m.feed(0x71, b'x', now=now, dlc=1)
    for aid in (0x70, 0x501, 0x777, True, 0x871):
        assert not m.feed(aid, b'x', now=1, dlc=1)
    assert m.status(1)['boards']['ID_THR_HEARTBEAT']['count'] == 0
    assert m.counters['invalid_frames'] == 12  # includes bool and out-of-range IDs
    assert m.counters['invalid_clock'] == 5
    assert m.feed(0x71, b'x', now=2, dlc=1)
    assert m.feed(0x71, b'x', now=2, dlc=1)
    assert m.status(2)['boards']['ID_THR_HEARTBEAT']['observed_hz'] is None
    assert not m.feed(0x71, b'x', now=1, dlc=1)
    assert m.counters['invalid_clock'] == 6
    for now in (math.nan, math.inf, True, 1):
        with pytest.raises(ValueError):
            m.status(now)
    json.dumps(m.status(2), allow_nan=False)


@pytest.mark.parametrize('value', [0, -1, True, None, '2', math.nan, math.inf, -math.inf, 10**1000])
def test_monitor_rejects_invalid_timeout_config(value):
    from hornet_can.monitor import HeartbeatMonitor
    with pytest.raises(ValueError):
        HeartbeatMonitor(timeout_s=value)
    with pytest.raises(ValueError):
        HeartbeatMonitor(timeouts={'ID_THR_HEARTBEAT': value})


@pytest.mark.parametrize('value', [[], True, {'ID_JETSON_HEARTBEAT': 2}, {0x71: 2}, {'typo': 2}])
def test_monitor_rejects_invalid_timeout_map(value):
    from hornet_can.monitor import HeartbeatMonitor
    with pytest.raises(ValueError):
        HeartbeatMonitor(timeouts=value)


def test_decoded_heartbeat_health_is_separate_from_receive_liveness():
    from hornet_can.monitor import HeartbeatMonitor
    m = HeartbeatMonitor()
    assert m.feed(0x71, bytes.fromhex('037f341234120709'), now=1, dlc=8)
    b = m.status(1)['boards']['ID_THR_HEARTBEAT']
    assert b['state'] == 'RECEIVING' and b['decoded']['state'] == 'FAULT'
    assert b['decoded']['error'] == 127 and len(b['decoded']['problems']) == 7
    assert b['expected_hz'] == 10 and b['decode_error'] is None
    assert m.feed(0x71, b'bad', now=2, dlc=3)  # electrical receipt != semantic health
    b = m.status(2)['boards']['ID_THR_HEARTBEAT']
    assert b['state'] == 'RECEIVING' and b['decoded'] is None and b['decode_error']
    assert m.feed(0x74, b'\x00', now=2, dlc=1)
    b = m.status(2)['boards']['ID_POWER_HEARTBEAT']
    assert b['expected_hz'] == 20 and b['state'] == 'RECEIVING' and b['decoded']['alive'] is False


def test_fresh_monitor_exposes_zero_diagnostic_counters():
    from hornet_can.monitor import HeartbeatMonitor
    assert HeartbeatMonitor().status(0)['counters'] == dict(
        accepted=0, invalid_frames=0, invalid_clock=0, ignored_frames=0)


@pytest.mark.parametrize('aid', [0x71, 0x72, 0x73, 0x74])
@pytest.mark.parametrize('dlc', range(9))
def test_all_other_boards_accept_every_opaque_classic_payload_length(aid, dlc):
    from hornet_can.monitor import HeartbeatMonitor
    m = HeartbeatMonitor()
    assert m.feed(aid, bytes(range(dlc)), now=0, dlc=dlc)
    assert m.counters['accepted'] == 1


def test_memoryview_payload_length_is_measured_in_bytes():
    from hornet_can.monitor import HeartbeatMonitor
    m = HeartbeatMonitor()
    payload = memoryview(b'\x01\x02').cast('H')
    assert not m.feed(0x71, payload, now=0, dlc=1)
    assert m.feed(0x71, payload, now=0, dlc=2)
    assert m.status(0)['boards']['ID_THR_HEARTBEAT']['payload_hex'] == '0102'


def test_nonrepresentable_frequency_is_null_not_infinity():
    from hornet_can.monitor import HeartbeatMonitor
    m = HeartbeatMonitor()
    m.feed(0x71, b'', now=0., dlc=0)
    m.feed(0x71, b'', now=5e-324, dlc=0)
    assert m.status(1)['boards']['ID_THR_HEARTBEAT']['observed_hz'] is None
    json.dumps(m.status(1), allow_nan=False)
