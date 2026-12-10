"""Receive liveness independent of supplied-v0.8 semantic payload status."""
from collections import Counter
import math
from .registry import FRAME_FLAGS, OTHER_BOARDS, identify
from .protocol import decode, EXPECTED_HZ


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


class HeartbeatMonitor:
    def __init__(self, timeout_s=2., timeouts=None):
        if not finite_number(timeout_s) or timeout_s <= 0:
            raise ValueError('heartbeat timeout must be positive and finite')
        if timeouts is None:
            timeouts = {}
        names = {identify(aid)['message_name'] for aid in OTHER_BOARDS}
        if (not isinstance(timeouts, dict) or set(timeouts) - names
                or any(not finite_number(v) or v <= 0 for v in timeouts.values())):
            raise ValueError('heartbeat timeouts require other-board message names and positive finite values')
        self.timeout_s = timeout_s
        self.timeouts = dict(timeouts or {})
        self.counters = Counter(accepted=0, invalid_frames=0, invalid_clock=0, ignored_frames=0)
        self.boards = {aid: {'board': board, 'id': aid, **identify(aid),
                            'count': 0, 'first_seen_monotonic': None,
                            'last_seen_monotonic': None, 'max_gap_s': None,
                            'payload_hex': None, 'dlc': None, 'dlc_changes': 0,
                            'expected_hz': EXPECTED_HZ[aid],
                            'decoded': None, 'decode_error': None}
                       for aid, board in OTHER_BOARDS.items()}

    def feed(self, arbitration_id, data, now, dlc=None, **flags):
        if (type(arbitration_id) is not int or not 0 <= arbitration_id <= 0x7ff
                or any(flags.get(k, False) for k in FRAME_FLAGS)
                or type(dlc) is not int or not 0 <= dlc <= 8
                or not isinstance(data, (bytes, bytearray, memoryview))
                or (data.nbytes if isinstance(data, memoryview) else len(data)) != dlc):
            self.counters['invalid_frames'] += 1
            return False
        if not finite_number(now) or now < 0:
            self.counters['invalid_clock'] += 1
            return False
        if arbitration_id not in self.boards:
            self.counters['ignored_frames'] += 1
            return False
        b = self.boards[arbitration_id]
        if b['count'] and now < b['last_seen_monotonic']:
            self.counters['invalid_clock'] += 1
            return False
        if b['count']:
            gap = now - b['last_seen_monotonic']
            b['max_gap_s'] = max(b['max_gap_s'] or 0., gap)
            b['dlc_changes'] += int(b['dlc'] != dlc)
        else:
            b['first_seen_monotonic'] = now
        b['count'] += 1
        b.update(last_seen_monotonic=now, payload_hex=bytes(data).hex(), dlc=dlc)
        try:
            b.update(decoded=decode(arbitration_id, data, dlc=dlc), decode_error=None)
        except ValueError as exc:
            b.update(decoded=None, decode_error=str(exc))
        self.counters['accepted'] += 1
        return True

    def status(self, now):
        if (not finite_number(now) or now < 0
                or any(b['count'] and now < b['last_seen_monotonic'] for b in self.boards.values())):
            raise ValueError('invalid or regressing status monotonic clock')
        boards = {}
        for b in self.boards.values():
            age = None if not b['count'] else now - b['last_seen_monotonic']
            elapsed = 0 if not b['count'] else b['last_seen_monotonic'] - b['first_seen_monotonic']
            timeout = self.timeouts.get(b['message_name'], self.timeout_s)
            hz = (b['count'] - 1) / elapsed if elapsed > 0 else None
            boards[b['message_name']] = {**b, 'timeout_s': timeout, 'age_s': age,
                'observed_hz': hz if hz is None or math.isfinite(hz) else None,
                'state': 'NEVER_SEEN' if age is None else ('TIMED_OUT' if age > timeout else 'RECEIVING')}
        return {'boards': boards, 'counters': dict(self.counters),
                'timeout_basis': 'provisional; not a confirmed period or safety watchdog',
                'statistics': 'entire session (n-1)/(last-first); max gap includes recovery; age separate'}
