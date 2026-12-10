"""Fail-closed command state machine. Physical TX intentionally unsupported."""
import math
from .core import encode_pwm
from .thrust_map import T200ThrustMap


class Safety:
    def __init__(self, config, send):
        self.config = dict(config)
        self.send = send
        self.state = 'DISARMED'
        self.reason = 'startup: explicit arm required'
        self.values: list[float | None] = [None] * 8
        self.times: list[float | None] = [None] * 8
        self.sequence = 0
        self.last_command = None
        self.arm_time = None
        self.first_complete_time = None
        self.zero_attempted = False
        self.permitted = False
        self.mapper = None
        self.mapping_status = dict(valid=False, pwm_us=[1500]*8, requested_n=None, saturated=False)
        try:
            encode_pwm(0, [1500]*8, self.config.get('thrust_ids', []))
            if self.config.get('thrust_ids') != [0x10,0x11,0x12]:
                raise ValueError('v0.9 requires fixed A/B/C IDs')
            limits = self.config.get('thrust_limits_n', [])
            if len(limits) != 8 or any(type(v) not in (int,float) or not math.isfinite(v) or v <= 0 for v in limits):
                raise ValueError('eight actual force limits required')
            self.signs = self.config.get('thrust_signs', [1]*8)
            if len(self.signs) != 8 or any(type(v) is not int or v not in (-1,1) for v in self.signs):
                raise ValueError('eight signs +1/-1 required')
            self.mapper = T200ThrustMap(self.config.get('thruster_voltage_v'),
                self.config.get('pwm_min_us', 1400), self.config.get('pwm_max_us', 1600))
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
        self._neutral()

    def update(self, channel, value, now):
        if self.state != 'ARMED':
            return
        if (type(channel) is not int or not 0 <= channel < 8 or type(value) not in (int,float) or not math.isfinite(value)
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
            self.zero_attempted = True  # failed transport: no retry, even neutral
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
                    results = [self.mapper.map_force(v*sign) for v,sign in zip(self.values,self.signs)]
                    pulses = [r.pwm_us for r in results]
                    frames = encode_pwm(self.sequence, pulses, self.config['thrust_ids'])
                    self.mapping_status = dict(valid=True, requested_n=list(self.values),
                        signed_n=[r.requested_n for r in results], pwm_us=pulses,
                        voltage=self.mapper.voltage, provenance=self.mapper.provenance,
                        force_limits_n=self.config['thrust_limits_n'],
                        pwm_limits_us=[self.mapper.pwm_min_us,self.mapper.pwm_max_us], saturated=False)
                except (ValueError, TypeError, OverflowError) as exc:
                    self.fault(exc)
                    return
                if not self._send(frames):
                    return
                self.sequence = (self.sequence + 1) & 0xffff
                self.last_command = now
        # No heartbeat sender: receive-first policy forbids physical TX, including heartbeats.

    def disarm(self):
        was_fault = self.state == 'FAULT'
        if not was_fault:
            self.state = 'DISARMED'
            self.reason = 'explicit disarm'
        self._neutral()
        self.values, self.times = [None]*8, [None]*8

    def _neutral(self):
        self.mapping_status = {**self.mapping_status, 'valid': False, 'pwm_us': [1500]*8,
                               'requested_n': None, 'signed_n': None, 'reason': self.reason}
        if self.permitted and not self.zero_attempted:
            self.zero_attempted = True
            self._send(encode_pwm(self.sequence, [1500]*8, self.config['thrust_ids'], armed=False))
            self.sequence = (self.sequence + 1) & 0xffff
