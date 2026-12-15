"""Opt-in eight-channel vehicle control, with no transport or ROS dependencies.

Uses the bench neutral/ACK handshake without modifying its fixture guards.
Newtons are static manufacturer-table feedforward estimates, not calibration.
"""
from dataclasses import dataclass
import math

from .bench import BenchController
from .core import encode_pwm
from .thrust_map import T200ThrustMap


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class VehicleConfig:
    voltage: float
    thrust_limits_n: tuple = (2.,) * 8
    thrust_signs: tuple = (1,) * 8
    pwm_min_us: int = 1400
    pwm_max_us: int = 1600
    command_timeout_s: float = .25
    max_skew_s: float = .05
    initial_command_timeout_s: float = 1.
    max_active_s: float = 0.  # Zero disables only the whole-vehicle duration cap.
    ignore_servo_stale: bool = False

    def __post_init__(self):
        if type(self.ignore_servo_stale) is not bool:
            raise ValueError('ignore_servo_stale must be a boolean')
        if not _finite(self.voltage) or self.voltage not in (10, 12, 14, 16, 18, 20):
            raise ValueError('explicit table voltage required: 10,12,14,16,18,20 V')
        for name in ('thrust_limits_n', 'thrust_signs'):
            values = getattr(self, name)
            if not isinstance(values, (list, tuple)) or len(values) != 8:
                raise ValueError(f'{name} requires exactly eight entries')
            object.__setattr__(self, name, tuple(values))
        if any(not _finite(v) or v <= 0 for v in self.thrust_limits_n):
            raise ValueError('thrust_limits_n must be positive finite numbers')
        if any(type(v) is not int or v not in (-1, 1) for v in self.thrust_signs):
            raise ValueError('thrust_signs must be exact integers -1/+1')
        for name in ('command_timeout_s', 'max_skew_s', 'initial_command_timeout_s'):
            value = getattr(self, name)
            if not _finite(value) or value <= 0:
                raise ValueError(f'{name} must be positive finite')
        if not _finite(self.max_active_s) or not 0 <= self.max_active_s <= 120:
            raise ValueError('max_active_s must be finite in [0, 120]; zero disables the duration cap')
        T200ThrustMap(self.voltage, self.pwm_min_us, self.pwm_max_us)

    # Compatibility surface used only by BenchController initialization/tick.
    @property
    def max_pwm_offset(self):
        return max(1500-self.pwm_min_us, self.pwm_max_us-1500)

    @property
    def input_mode(self):
        return 'newtons'

    @property
    def selected_channels(self):
        return tuple(range(1, 9))


class VehicleController(BenchController):
    """Full-vector sender policy; inherited handshake records successful TX only."""

    def __init__(self, config, now):
        if not _finite(now) or now < 0:
            raise ValueError('now must be a finite nonnegative monotonic time')
        self._clock = now
        super().__init__(config, now)
        self.mapper = T200ThrustMap(config.voltage, config.pwm_min_us, config.pwm_max_us)
        self._reset_commands()

    def _reset_commands(self):
        self.requested_n = None
        self._values = [None] * 8
        self._times = [None] * 8
        self.per_channel_pwm_us = [1500] * 8
        self.ready_since = None
        self.first_complete_time = None

    def _enter(self, state, now):
        super()._enter(state, now)
        if state in ('ARMING', 'READY', 'STOPPED', 'FAULT'):
            self._reset_commands()
        if state == 'READY':
            self.ready_since = now

    def _accept_time(self, now):
        if not _finite(now) or now < self._clock:
            super().fault('invalid/nonmonotonic time', self._clock)
            return False
        self._clock = now
        return True

    def arm(self, now):
        if not self._accept_time(now):
            return False, self.reason
        return super().arm(now)

    def feedback(self, data, now):
        if self._accept_time(now):
            # Optional thruster-only policy. Raw RX is retained by the runtime;
            # do not mask version, stop, arm, thrust or heartbeat error bits.
            if self.config.ignore_servo_stale and isinstance(data, (bytes, bytearray, memoryview)):
                raw = bytes(data)
                if len(raw) == 8:
                    data = raw[:1] + bytes([raw[1] & ~0x40]) + raw[2:]
            super().feedback(data, now)

    def sent(self, frames, now):
        if self._accept_time(now):
            super().sent(frames, now)

    def stop(self, now):
        if self._accept_time(now):
            super().stop(now)

    def fault(self, reason, now):
        if self._accept_time(now):
            super().fault(reason, now)

    def command(self, channel, value, now, *, received_at=None):
        if not self._accept_time(now):
            return False
        self.check(now)
        if self.state == 'FAULT':
            return False
        try:
            if type(channel) is not int or not 0 <= channel < 8:
                raise ValueError('channel must be an integer 0..7')
            if not _finite(value) or abs(value) > self.config.thrust_limits_n[channel]:
                raise ValueError('nonfinite/out-of-bounds newtons')
            pwm = self.mapper.map_force(value*self.config.thrust_signs[channel]).pwm_us
        except ValueError as exc:
            self.fault('invalid command: ' + str(exc), now)
            return False
        if self.state not in ('READY', 'RUNNING'):
            return False
        if received_at is None:
            received_at = now  # Preserve the pure controller's caller-timed API.
        elif (not _finite(received_at) or received_at <= self.ready_since
                or received_at > now or now-received_at > self.config.command_timeout_s):
            return False
        self._values[channel], self._times[channel] = value, received_at
        self.per_channel_pwm_us[channel] = pwm
        if all(v is not None for v in self._values):
            self.check(now)
            if self.state == 'FAULT':
                return False
            self.requested_n = list(self._values)
            if self.first_complete_time is None:
                self.first_complete_time = now
            if any(self._values) and self.state == 'READY':
                self._enter('RUNNING', now)
                self.active_since = now
        return True

    def check(self, now):
        if not self._accept_time(now):
            return
        # Bench's scalar freshness field is deliberately not used for vectors.
        # Keep shared handshake/HB/ACK/scheduler guards and any enabled duration cap;
        # vehicle per-channel freshness is enforced separately below.
        self.command_time = now
        super().check(now)
        if self.state not in ('READY', 'RUNNING'):
            return
        if (self.first_complete_time is None
                and now-self.ready_since > self.config.initial_command_timeout_s):
            self.fault('initial complete command vector timeout', now)
        elif all(t is not None for t in self._times):
            if any(now-t > self.config.command_timeout_s for t in self._times):
                self.fault('per-channel command timeout', now)
            elif max(self._times)-min(self._times) > self.config.max_skew_s:
                self.fault('command vector skew', now)

    def tick(self, now):
        if not self._accept_time(now):
            now = self._clock  # fault-stop output must still be serializable
        frames = super().tick(now)
        if self.state == 'RUNNING':
            replacement = {f.arbitration_id: f.data for f in
                           encode_pwm(self.seq, self.per_channel_pwm_us, armed=True)}
            frames = [(ident, replacement.get(ident, data)) for ident, data in frames]
        return frames

    def status(self, now):
        self.check(now)
        now = self._clock
        return dict(state=self.state, reason=self.reason, latched=self.latched,
                    requested_n=None if self.requested_n is None else list(self.requested_n),
                    per_channel_pwm_us=list(self.per_channel_pwm_us) if self.state == 'RUNNING' else [1500]*8,
                    seq=self.seq, ack=self.ack, error=self.error,
                    age=None if self.hb_time is None else now-self.hb_time)
