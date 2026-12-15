"""Explicit single/group thruster bench path, independent of the receive-first bridge.

Contract: supplied v0.9 notes, not proof of the connected firmware. No bus I/O
occurs in this module. All deadlines use the caller's monotonic clock.
"""
from collections import deque
from dataclasses import dataclass
import math
import struct
from .thrust_map import T200ThrustMap


@dataclass(frozen=True)
class BenchConfig:
    interface: str = 'virtual'
    channel: str = 'hornet-t3-bench'
    enable_hardware: bool = False
    voltage: float | None = None
    input_mode: str = 'newtons'
    max_n: float = 2.
    max_pwm_offset: int = 100
    max_active_s: float = 2.
    log_directory: str = '~/.ros/hornet_can/bench'
    thruster: int = 3
    thrusters: tuple[int, ...] | list[int] | None = None

    @property
    def selected_channels(self):
        return self.thrusters if self.thrusters is not None else (self.thruster,)

    def __post_init__(self):
        if self.thrusters is not None:
            channels = self.thrusters
            if (not isinstance(channels, (list, tuple)) or not 2 <= len(channels) <= 4
                    or any(type(n) is not int or not 1 <= n <= 8 for n in channels)
                    or len(set(channels)) != len(channels)):
                raise ValueError('thrusters must be a list/tuple of 2..4 distinct integers 1..8')
            if self.thruster != 3:
                raise ValueError('thruster and thrusters are mutually exclusive')
            object.__setattr__(self, 'thrusters', tuple(sorted(channels)))
        if type(self.thruster) is not int or not 1 <= self.thruster <= 8:
            raise ValueError('thruster must be an integer 1..8')
        if self.interface not in ('virtual', 'socketcan'):
            raise ValueError('only classic virtual/socketcan supported')
        if type(self.enable_hardware) is not bool:
            raise ValueError('enable_hardware must be boolean')
        if self.interface == 'socketcan' and not self.enable_hardware:
            raise ValueError('physical bench requires explicit --enable-hardware')
        if self.enable_hardware and self.interface != 'socketcan':
            raise ValueError('--enable-hardware requires explicit --interface socketcan')
        if not isinstance(self.channel, str) or not self.channel.strip():
            raise ValueError('channel required')
        if self.input_mode not in ('newtons', 'pwm'):
            raise ValueError('select exactly one input mode: newtons/pwm')
        if type(self.max_pwm_offset) is not int or not 1 <= self.max_pwm_offset <= 100:
            raise ValueError('bench PWM offset must be 1..100 us')
        for name, upper in (('max_n', 2.), ('max_active_s', 5.)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= upper:
                raise ValueError(f'{name} must be positive and <= {upper}')
        if not isinstance(self.log_directory, str) or not self.log_directory:
            raise ValueError('log_directory required')
        # Explicit voltage is mandatory even in PWM mode, for operator clarity.
        T200ThrustMap(self.voltage, 1500-self.max_pwm_offset, 1500+self.max_pwm_offset)


class BenchController:
    PERIOD = .02

    def __init__(self, config, now):
        self.config = config
        self.state = 'STOPPED'
        self.reason = 'waiting for fresh v0.9 neutral acknowledgement; restart after stop/fault'
        self.seq = 0
        self.next_slow = now
        self.started = now
        self.entered = now
        self.history = deque(maxlen=64)
        self.ordinal = 0
        self.ack_record = None
        self.hb_time = None
        self.error = None
        self.ack = None
        self.pwm = 1500
        self.requested_n = None
        self.command_time = None
        self.active_since = None
        self.latched = False
        self.last_tick = None
        self.last_uptime = None
        self.progress_time = now
        self.progress_ordinal = 0
        self.clean_seen = False
        self.mapper = T200ThrustMap(config.voltage, 1500-config.max_pwm_offset,
                                   1500+config.max_pwm_offset)

    def _enter(self, state, now):
        self.state, self.entered = state, now
        self.next_slow = now  # publish stop transition immediately, never catch up

    def sent(self, frames, now):
        """Called only after an entire successful command batch, never on failure."""
        d = dict(frames)
        if 0x12 not in d:
            return
        self.ordinal += 1
        seq, _, _, arm, _ = struct.unpack('<3HBB', d[0x12])
        vector = (*struct.unpack('<4H', d[0x10])[1:],
                  *struct.unpack('<4H', d[0x11])[1:],
                  *struct.unpack('<3HBB', d[0x12])[1:3])
        self.history.append(dict(seq=seq, time=now, vector=vector, arm=bool(arm),
                                 state=self.state, ordinal=self.ordinal))

    def feedback(self, data, now):
        self.check(now)  # receipt cannot retroactively repair an expired deadline
        if not isinstance(data, (bytes, bytearray, memoryview)) or len(bytes(data)) != 8:
            self.fault('malformed THR heartbeat', now)
            return
        state, err, uptime, ack, flags, incomplete = struct.unpack('<BBHHBB', data)
        if self.state == 'FAULT':
            return
        if (self.last_uptime is not None and uptime < self.last_uptime
                and not (self.last_uptime >= 65530 and uptime <= 5)):
            self.fault('MCU reboot/uptime decrease', now)
            return
        self.last_uptime = uptime
        allowed = 36 if self.state in ('STOPPED', 'ARMING') else 4 if self.state == 'RELEASING' else 0
        if self.state == 'STOPPED' and not self.clean_seen and now-self.started < 3.:
            allowed |= 1 | 2 | 64
        unexpected_running = self.state in ('STOPPED', 'ARMING') and flags & 1
        if state not in (1, 2) or err & ~allowed or flags & ~1 or unexpected_running:
            self.fault(f'THR feedback state/error/output: {state}/{err:#x}/{flags:#x}', now)
            return
        if not err & (1 | 2 | 64):
            self.clean_seen = True
        self.hb_time, self.error, self.ack = now, err, ack
        self.ack_record = next((r for r in reversed(self.history)
                               if r['seq'] == ack and 0 <= now-r['time'] <= .5), None)
        r = self.ack_record
        if r and r['time'] >= self.entered and r['vector'] == (1500,)*8 and r['arm']:
            if self.state == 'ARMING' and r['state'] == 'ARMING' and err == 4:
                self._enter('RELEASING', now)
            elif self.state == 'RELEASING' and r['state'] == 'RELEASING' and err == 0:
                self._enter('READY', now)
                self.reason = 'neutral release acknowledged; waiting for a new command'
        if r and r['ordinal'] > self.progress_ordinal:
            self.progress_ordinal, self.progress_time = r['ordinal'], now

    def arm(self, now):
        self.check(now)
        r = self.ack_record
        if (self.latched or self.state != 'STOPPED' or self.hb_time is None or now-self.hb_time > .5
                or self.error is None or self.error & ~36 or r is None
                or now-r['time'] > .5 or r['vector'] != (1500,)*8 or r['arm']):
            return False, 'fresh neutral acknowledgement required'
        self.pwm, self.requested_n, self.command_time = 1500, None, None
        self._enter('ARMING', now)
        self.reason = 'request accepted, NOT ready; waiting for armed neutral acknowledgement'
        return True, self.reason

    def command(self, value, now):
        if self.state not in ('READY', 'RUNNING'):
            return False
        self.check(now)
        if self.state == 'FAULT':
            return False
        try:
            if self.config.input_mode == 'newtons':
                if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > self.config.max_n:
                    raise ValueError('nonfinite/out-of-bounds newtons')
                pwm = self.mapper.map_force(value).pwm_us
                requested_n = value
            else:
                if type(value) is not int or abs(value-1500) > self.config.max_pwm_offset:
                    raise ValueError('PWM must be an integer in the configured bench envelope')
                pwm, requested_n = value, None
        except ValueError as exc:
            self.fault('invalid command: ' + str(exc), now)
            return False
        self.pwm, self.requested_n, self.command_time = pwm, requested_n, now
        if self.pwm != 1500 and self.state == 'READY':
            self._enter('RUNNING', now)
            self.active_since = now
        return True

    def fault(self, reason, now):
        if self.state == 'FAULT':
            return
        self._enter('FAULT', now)
        self.latched, self.reason = True, reason + '; restart required'
        self.pwm, self.requested_n, self.command_time = 1500, None, None

    def stop(self, now):
        if self.state == 'FAULT':
            return
        self._enter('STOPPED', now)
        self.latched, self.reason = True, 'operator stop; restart required'
        self.pwm, self.requested_n, self.command_time = 1500, None, None

    def check(self, now):
        if self.state == 'FAULT':
            return
        if self.last_tick is not None and (now < self.last_tick or now-self.last_tick > .06):
            self.fault('scheduler gap', now)
        elif self.hb_time is None and now-self.started >= 3.:
            self.fault('no THR heartbeat during initial grace', now)
        elif self.hb_time is not None and now-self.hb_time >= .5:
            self.fault('THR heartbeat lost', now)
        elif self.state in ('ARMING', 'RELEASING') and now-self.entered >= .75:
            self.fault('neutral handshake timeout', now)
        elif self.state in ('READY', 'RUNNING') and now-self.progress_time >= .3:
            self.fault('applied sequence not progressing', now)
        elif self.state == 'RUNNING':
            if now-self.command_time >= .25:
                self.fault('command timeout', now)
            # Vehicle mode permits zero to disable this cap; BenchConfig requires >0.
            elif self.config.max_active_s > 0 and now-self.active_since >= self.config.max_active_s:
                self.fault('finite pulse duration reached', now)

    def tick(self, now):
        self.check(now)
        self.last_tick = now
        self.seq = (self.seq + 1) & 65535
        seq = self.seq
        arm = self.state in ('ARMING', 'RELEASING', 'READY', 'RUNNING')
        stop = self.state not in ('RELEASING', 'READY', 'RUNNING')
        pwm = self.pwm if self.state == 'RUNNING' else 1500
        pulses = [1500]*8
        for channel in self.config.selected_channels:
            pulses[channel-1] = pwm
        frames = []
        if now + 1e-9 >= self.next_slow:
            frames.extend([(0, bytes([int(stop)])), (0x70, struct.pack('<BBH',
                           3 if self.state == 'FAULT' else 1, 1 if self.state == 'FAULT' else 0,
                           min(65535, max(0, int(now-self.started)))))])
            self.next_slow += .1
            if self.next_slow <= now:
                self.next_slow = now + .1  # skip missed slots, never catch up
        frames.extend([(0x10, struct.pack('<4H', seq, *pulses[:3])),
                       (0x11, struct.pack('<4H', seq, *pulses[3:6])),
                       (0x12, struct.pack('<3HBB', seq, *pulses[6:], int(arm), 9)),
                       (0x13, struct.pack('<3HBB', seq, 0, 0, 0, 9))])
        return frames
