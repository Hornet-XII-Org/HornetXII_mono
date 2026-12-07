"""Fail-closed command state machine. Physical TX intentionally unsupported."""
import math
import struct
from .core import Frame, encode_forces


class Safety:
    def __init__(self, config, send):
        self.config = dict(config)
        self.send = send
        self.state = 'DISARMED'
        self.reason = 'startup: explicit arm required'
        self.values: list[float | None] = [None] * 8
        self.times: list[float | None] = [None] * 8
        self.sequence = 0
        self.heartbeat_sequence = 0
        self.last_heartbeat = None
        self.last_command = None
        self.arm_time = None
        self.first_complete_time = None
        self.zero_attempted = False
        self.permitted = False
        try:
            encode_forces(0, [0]*8, self.config.get('thrust_ids', []), self.config.get('thrust_limits_n', []))
            timeout = self.config.get('command_timeout_s', .1)
            skew = self.config.get('max_skew_s', .02)
            period = self.config.get('command_period_s', .02)
            timing_ok = (math.isfinite(timeout) and timeout > 0 and math.isfinite(skew)
                         and 0 <= skew <= timeout and math.isfinite(period) and period > 0)
            self.permitted = (self.config.get('enable_tx') is True
                              and self.config.get('protocol_confirmed') is True
                              and self.config.get('interface') == 'virtual' and timing_ok)
        except (ValueError, TypeError, OverflowError):
            pass
        self.timeout = self.config.get('command_timeout_s', .1)
        self.skew = self.config.get('max_skew_s', .02)
        self.period = self.config.get('command_period_s', .02)

    def arm(self, now):
        if not self.permitted or self.state != 'DISARMED' or not math.isfinite(now):
            return False
        self.state = 'ARMED'
        self.reason = 'virtual test arm; waiting for eight new commands'
        self.arm_time = now
        self.first_complete_time = None
        self.last_command = None
        self.values = [None] * 8
        self.times = [None] * 8
        self.zero_attempted = False
        return True

    def fault(self, reason):
        self.state = 'FAULT'
        self.reason = str(reason)

    def update(self, channel, value, now):
        if self.state != 'ARMED':
            return
        if (type(channel) is not int or not 0 <= channel < 8 or not math.isfinite(value)
                or not math.isfinite(now) or now < self.arm_time
                or abs(value) > self.config['thrust_limits_n'][channel]):
            self.fault('invalid command')
            return
        self.values[channel], self.times[channel] = value, now
        if self.first_complete_time is None and all(t is not None for t in self.times):
            self.first_complete_time = max(t for t in self.times if t is not None)
            if self.first_complete_time - self.arm_time > self.timeout:
                self.fault('first complete command vector after arm deadline')

    def _send(self, frames):
        try:
            for frame in frames:
                self.send(frame)
            return True
        except Exception as exc:
            self.fault('send failure (no retry): ' + str(exc))
            return False

    def tick(self, now):
        if not self.permitted or self.state == 'FAULT':
            return
        if not math.isfinite(now):
            self.fault('nonfinite scheduler clock')
            return
        if self.state == 'ARMED':
            if any(t is None for t in self.times):
                if now - self.arm_time > self.timeout:
                    self.fault('missing commands after arm')
                    return
            elif (any(now - t > self.timeout or now < t for t in self.times)
                  or max(self.times) - min(self.times) > self.skew):
                self.fault('stale or incoherent command vector')
                return
            elif self.last_command is None or now - self.last_command >= self.period:
                try:
                    frames = encode_forces(self.sequence, self.values, self.config['thrust_ids'], self.config['thrust_limits_n'])
                except (ValueError, TypeError, OverflowError) as exc:
                    self.fault(exc)
                    return
                if not self._send(frames):
                    return
                self.sequence = (self.sequence + 1) & 0xffff
                self.last_command = now
        if (self.config.get('heartbeat_layout_confirmed') is True
                and (self.last_heartbeat is None or now - self.last_heartbeat >= .1)):
            flags = 1 | (2 if self.state == 'ARMED' else 0)
            if self._send([Frame(0x501, struct.pack('<HBB', self.heartbeat_sequence, flags, 1))]):
                self.last_heartbeat = now
                self.heartbeat_sequence = (self.heartbeat_sequence + 1) & 0xffff

    def disarm(self):
        was_fault = self.state == 'FAULT'
        if not was_fault:
            self.state = 'DISARMED'
            self.reason = 'explicit disarm'
        if self.permitted and not self.zero_attempted:
            self.zero_attempted = True
            self._send(encode_forces(self.sequence, [0]*8, self.config['thrust_ids'], self.config['thrust_limits_n'], armed=False))
            self.sequence = (self.sequence + 1) & 0xffff
        self.values, self.times = [None]*8, [None]*8
