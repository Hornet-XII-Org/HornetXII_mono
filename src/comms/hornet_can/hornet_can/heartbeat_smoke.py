"""In-memory virtual ONLY: synthetic supplied-v0.8 wire bytes and deterministic receive times.

No physical/channel/interface option is accepted. This is NOT firmware traffic.
"""
import argparse
import json
from uuid import uuid4
from .registry import (OTHER_BOARDS, ID_THR_HEARTBEAT, ID_SNS_HEARTBEAT,
                       ID_JETSON_HEARTBEAT)
from .runtime import Bridge, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log-directory', default='~/.ros/hornet_can/heartbeat-smoke')
    args = parser.parse_args(argv)
    import can
    cfg = load_config()
    cfg.update(interface='virtual', channel='hornet-heartbeat-' + uuid4().hex,
               log_directory=args.log_directory)
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True,
                   receive_own_messages=False)
    sent = 0
    states = []

    def send(aid, data=None, **kwargs):
        nonlocal sent
        if data is None:
            data = b'\xff' if aid == 0x74 else bytes.fromhex('01000100')
        fields = dict(arbitration_id=aid, data=data, is_extended_id=False)
        fields.update(kwargs)
        peer.send(can.Message(**fields), timeout=.01)
        sent += 1

    def state(now):
        return bridge.status(now=now)['heartbeat']['boards']['ID_THR_HEARTBEAT']['state']

    try:
        states.append(state(0))
        for aid in OTHER_BOARDS:
            payload = {0x71: bytes.fromhex('012001002a000209'),
                       0x73: bytes.fromhex('00070100670900')}
            send(aid, payload.get(aid))
        assert bridge.poll(now=1) == []
        states.append(state(1))
        send(ID_THR_HEARTBEAT)  # legacy four-byte form also refreshes liveness
        send(ID_JETSON_HEARTBEAT)  # logged, never a monitored other board
        send(0x777, b'unknown')
        send(0x501, b'old')
        send(ID_THR_HEARTBEAT, is_extended_id=True)
        send(ID_SNS_HEARTBEAT, dlc=8)  # malformed: raw retained, not liveness
        bridge.poll(now=1.5)
        states.append(state(4))  # no received traffic needed to time out
        send(ID_THR_HEARTBEAT, bytes.fromhex('010005002b000100'))
        bridge.poll(now=5)
        states.append(state(5))
        b = bridge.status(now=5)['heartbeat']['boards']['ID_THR_HEARTBEAT']
        assert b['count'] == 3 and b['max_gap_s'] == 3.5 and b['observed_hz'] == .5
        assert b['dlc_changes'] == 2
        assert b['decoded']['applied_seq'] == 43 and b['decoded']['running']
        assert states == ['NEVER_SEEN', 'RECEIVING', 'TIMED_OUT', 'RECEIVING']
        assert peer.recv(timeout=.01) is None, 'receiver unexpectedly transmitted'
    finally:
        bridge.close()
        peer.shutdown()
    records = [json.loads(line) for line in bridge.log.path.read_text().splitlines()]
    named = sum(record['message_name'] != 'UNKNOWN' for record in records)
    accepted = bridge.heartbeat.counters['accepted']
    assert sent == len(records) == bridge.counters['rx_frames'] == bridge.log.counters['written'] == 11
    assert named == 8 and accepted == 6
    assert bridge.counters['tx_frames'] == 0
    assert all(bridge.log.counters[key] == 0 for key in ('errors', 'dropped', 'shutdown_timeout'))
    print(json.dumps(dict(interface='virtual', synthetic_payloads=True,
        receive_time_basis='synthetic monotonic seconds for deterministic timeout exercise',
        states_exercised=states, raw_frames=len(records), log_written=bridge.log.counters['written'],
        named_records=named, unknown_records=len(records)-named, accepted_heartbeats=accepted,
        tx_frames=bridge.counters['tx_frames'], raw_log=str(bridge.log.path)), allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
