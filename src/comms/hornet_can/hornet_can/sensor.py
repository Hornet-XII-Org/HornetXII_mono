"""Bounded supplied-v0.9 IMU reassembly. No acquisition-to-host clock mapping."""
from collections import Counter, OrderedDict
import math
import struct
from .core import valid_ids


class Assembler:
    def __init__(self, ids, timeout=0.025, capacity=32):
        if not valid_ids(ids) or not math.isfinite(timeout) or timeout <= 0 or type(capacity) is not int or capacity < 1:
            raise ValueError('invalid sample configuration')
        self.ids = list(ids)
        self.timeout = timeout
        self.capacity = capacity
        self.pending = OrderedDict()
        self.last_sequence = None
        self.last_tick = None
        self.counters = Counter()

    def feed(self, arbitration_id, data, now, dlc=None, **flags):
        if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
            self.counters['invalid_clock'] += 1
            return None
        for seq, (started, _) in list(self.pending.items()):
            if now - started > self.timeout:
                del self.pending[seq]
                self.counters['expired'] += 1
        unsupported = any(flags.get(k, False) for k in ('is_extended_id', 'is_remote_frame', 'is_fd', 'is_error_frame'))
        unknown = arbitration_id not in self.ids
        expected = 6 if arbitration_id == self.ids[2] else 8
        malformed = len(data) != expected or (dlc is not None and (type(dlc) is not int or dlc != expected))
        if unsupported or unknown or malformed:
            self.counters['rejected'] += 1
            self.counters['unsupported_frame'] += int(unsupported)
            self.counters['unknown_id'] += int(unknown)
            self.counters['malformed_length'] += int(malformed)
            return None
        seq = struct.unpack_from('<H', data, 4 if arbitration_id == self.ids[2] else 6)[0]
        if self.last_sequence is not None:
            delta = (seq - self.last_sequence) & 0xffff
            if delta == 0 or delta >= 0x8000:
                self.counters['duplicate_or_old'] += 1
                return None
        if seq not in self.pending:
            if len(self.pending) >= self.capacity:
                self.pending.popitem(last=False)
                self.counters['evicted'] += 1
            self.pending[seq] = (now, {})
        pieces = self.pending[seq][1]
        if arbitration_id in pieces:
            self.counters['duplicate_part'] += 1
            return None  # never silently replace one part of a sample
        pieces[arbitration_id] = bytes(data)
        if len(pieces) != 3:
            return None
        del self.pending[seq]
        accel = struct.unpack('<3hH', pieces[self.ids[0]])[:3]
        gyro = struct.unpack('<3hH', pieces[self.ids[1]])[:3]
        tick, _ = struct.unpack('<IH', pieces[self.ids[2]])
        gap = 0 if self.last_sequence is None else ((seq - self.last_sequence) & 0xffff) - 1
        tick_delta = None if self.last_tick is None else (tick - self.last_tick) & 0xffffffff
        if tick_delta is not None and (tick_delta == 0 or tick_delta >= 0x80000000):
            tick_delta = None
            self.counters['tick_discontinuity'] += 1
        self.last_tick, self.last_sequence = tick, seq
        self.counters['samples'] += 1
        self.counters['gaps'] += gap
        return {'sequence': seq, 'tick_us': tick,
                'gap': gap, 'tick_delta_us': tick_delta, 'receive_monotonic': now,
                'acceleration': tuple(x / 8192 * 9.80665 for x in accel),
                'angular_velocity': tuple(x / 65.5 * math.pi / 180 for x in gyro)}
