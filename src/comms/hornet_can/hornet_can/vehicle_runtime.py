"""Opt-in vehicle TX runtime, separate from the receive-only transport guard.

One socket/reader serves sensors and actuator feedback. No autonomous TX worker
survives a stopped executor. Independent propulsion kill remains mandatory.
"""
from copy import deepcopy
from dataclasses import asdict
import fcntl
import hashlib
import math
from pathlib import Path
import time

from .bench_runtime import BenchRuntime, CONTROL_IDS
from .runtime import Bridge, validate_config


def can_error_reason(error_id):
    """Linux can/error.h class bits; an error frame is not necessarily bus-off."""
    names = ((0x01, 'TX timeout'), (0x02, 'lost arbitration'),
             (0x04, 'controller error'), (0x08, 'protocol violation'),
             (0x10, 'transceiver error'), (0x20, 'ACK error'),
             (0x40, 'bus-off'), (0x80, 'bus error'), (0x100, 'controller restarted'))
    return 'CAN error: ' + ', '.join(name for bit, name in names if error_id & bit)


class VehicleBridge(Bridge):
    # Reuse the bounded/logged batch writer, not its bench configuration or RX loop.
    _record = BenchRuntime._record

    def _send_batch(self, frames):
        if (not self.vehicle_tx_enabled or self.controller is None or
                not self.tx_protocol_confirmed or not self.mapping_confirmed or
                (self.config['interface'] == 'socketcan' and not self.hardware_enabled)):
            raise PermissionError('vehicle transport TX permission denied')
        return BenchRuntime._send_batch(self, frames)

    def __init__(self, config, *, enable_tx=False, enable_hardware=False,
                 protocol_confirmed=False, mapping_confirmed=False,
                 vehicle_config=None, clock=time.monotonic, wall_clock_ns=time.time_ns):
        cfg = validate_config(config)
        for value in (enable_tx, enable_hardware, protocol_confirmed, mapping_confirmed):
            if type(value) is not bool:
                raise ValueError('vehicle opt-ins must be booleans')
        if enable_tx and (not protocol_confirmed or not mapping_confirmed or
                          (cfg['interface'] == 'socketcan' and not enable_hardware)):
            raise PermissionError('vehicle TX requires protocol/mapping confirmation and physical hardware opt-in')
        if enable_hardware and cfg['interface'] != 'socketcan':
            raise ValueError('hardware opt-in requires SocketCAN')
        self.clock = clock
        self.wall_clock_ns = wall_clock_ns
        self.ready_receipt_boundary = None
        self.rejected_commands = 0
        self.last_command_rejection = None
        started = self.clock()
        if type(started) not in (int, float) or not math.isfinite(started) or started < 0:
            raise ValueError('finite nonnegative monotonic clock required')
        self.vehicle_tx_enabled = enable_tx
        self.hardware_enabled = enable_hardware
        self.tx_protocol_confirmed = protocol_confirmed
        self.mapping_confirmed = mapping_confirmed
        self.controller = None
        self.lock = None
        self.first_fault = None
        self.last_feedback = None
        self.last_feedback_time = None
        self.next_command = started
        self.max_batch_ms = 0.0
        if enable_tx:
            from .vehicle_control import VehicleConfig, VehicleController
            if not isinstance(vehicle_config, VehicleConfig):
                raise ValueError('explicit validated vehicle configuration/voltage required')
            vehicle_config = VehicleConfig(**asdict(vehicle_config))
            self.controller = VehicleController(vehicle_config, started)
            digest = hashlib.sha256((cfg['interface'] + ':' + cfg['channel']).encode()).hexdigest()
            directory = Path.home() / '.cache' / 'hornet_can' / 'locks'
            directory.mkdir(parents=True, exist_ok=True)
            self.lock = (directory / (digest + '.lock')).open('a')
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except Exception:
                self.lock.close()
                raise
        # Generic runtime still cannot use its own sender, even in vehicle mode.
        cfg.update(enable_tx=False, protocol_confirmed=False, heartbeat_layout_confirmed=False,
                   sensor_protocol_confirmed=True)
        try:
            super().__init__(cfg, frame_observer=self._observe_frame)
        except Exception:
            if self.lock is not None:
                self.lock.close()
            raise

    def _observe_frame(self, record, now):
        if self.controller is None:
            return
        previous = self.controller.state
        aid = record['id']
        if record['is_error_frame']:
            self.controller.fault(can_error_reason(aid), now)
        elif aid in CONTROL_IDS:
            self.controller.fault('external transmitter conflict', now)
        elif aid == 0x71:
            # Always update raw RX telemetry even when control feedback is latched/frozen.
            self.last_feedback = deepcopy(record)
            self.last_feedback_time = now
            if (any(record[key] for key in ('is_extended_id', 'is_remote_frame', 'is_fd'))
                    or record['dlc'] != 8 or len(bytes.fromhex(record['data'])) != 8):
                self.controller.fault('malformed THR heartbeat frame', now)
            else:
                self.controller.feedback(bytes.fromhex(record['data']), now)
        if previous != 'READY' and self.controller.state == 'READY':
            # Local RMW arrival stamps use system epoch, not ROS/simulation time.
            # Capture only after the neutral-release ACK actually opens the gate.
            self.ready_receipt_boundary = (self.wall_clock_ns(), self.clock())
        if previous != 'FAULT' and self.controller.state == 'FAULT' and self.first_fault is None:
            self.first_fault = deepcopy(record)

    def poll(self, now=None):
        if self.closed:
            return []
        if self.controller is not None:
            self.controller.check(self.clock())  # expired deadlines precede fresh RX
        samples = super().poll(now=self.clock() if now is None else now)
        if self.controller is not None:
            if self.io_fault:
                self.controller.fault(self.safety.reason, self.clock())
            current = self.clock()
            if self.controller.state in ('READY', 'RUNNING'):
                self._receipt_clock_coherent(current, self.wall_clock_ns())
            if current + 1e-9 >= self.next_command:
                self.next_command += .02
                if self.next_command <= current:
                    self.next_command = current + .02  # no catch-up bursts
                self._send_batch(self.controller.tick(current))
                finished = self.clock()
                if self.next_command <= finished:
                    self.next_command = finished + .02
        return samples

    def arm(self):
        if self.controller is None:
            return False, 'TX disabled; explicit vehicle opt-ins/configuration required'
        return self.controller.arm(self.clock())

    def stop(self):
        if self.controller is not None:
            self.controller.stop(self.clock())
            self.next_command = self.clock()

    def _receipt_clock_coherent(self, now, wall):
        boundary = self.ready_receipt_boundary
        # A 5 ms absolute drift budget since READY includes clock-pair sampling
        # jitter. Do not re-anchor: that could renew a queued receipt's lifetime.
        if (type(wall) is not int or wall <= 0 or boundary is None
                or type(boundary[0]) is not int or boundary[0] <= 0
                or abs((wall-boundary[0])/1e9 - (now-boundary[1])) > .005):
            self.controller.fault('local receipt clock invalid/incoherent', now)
            return False
        return True

    def command(self, channel, value, *, received_timestamp_ns=None):
        if self.controller is None:
            return False
        now = self.clock()
        self.controller.check(now)
        if self.controller.state not in ('READY', 'RUNNING'):
            return self.controller.command(channel, value, now)
        wall = self.wall_clock_ns()
        if not self._receipt_clock_coherent(now, wall):
            self.rejected_commands += 1
            self.last_command_rejection = self.controller.reason
            return False
        stamp = received_timestamp_ns
        reason = None
        if type(stamp) is not int or stamp <= 0:
            reason = 'missing/invalid local RMW received_timestamp'
        elif self.ready_receipt_boundary is None:
            reason = 'missing READY receipt boundary'
        elif stamp <= self.ready_receipt_boundary[0]:
            reason = 'receipt is not after READY'
        elif stamp > wall:
            reason = 'future receipt timestamp'
        elif (wall-stamp)/1e9 > self.controller.config.command_timeout_s:
            reason = 'stale receipt timestamp'
        if reason is not None:
            self.rejected_commands += 1
            self.last_command_rejection = reason
            return False
        # Fixed READY clock pair: neither executor delay nor a later callback
        # can move this receipt forward in monotonic time.
        ready_wall, ready_mono = self.ready_receipt_boundary
        received_at = (round(ready_mono*1e9) + (stamp-ready_wall))/1e9
        if received_at > now or now-received_at > self.controller.config.command_timeout_s:
            self.rejected_commands += 1
            self.last_command_rejection = 'future/stale monotonic receipt'
            return False
        return self.controller.command(channel, value, now, received_at=received_at)

    def led_healthy(self, now):
        """Read-only indicator: never renew deadlines or change actuator admission."""
        if not super().led_healthy(now):
            return False
        c = self.controller
        if c is None:
            return True  # Receive-only mode; alarm-data freshness still required.
        return (not c.latched and c.state != 'FAULT' and c.clean_seen and c.hb_time is not None
                and 0 <= now-c.hb_time < .5 and c.ack_record is not None
                and 0 <= now-c.progress_time < .3)

    def status(self, now=None):
        current = self.clock() if now is None else now
        result = super().status(now=current)
        vehicle = (self.controller.status(current) if self.controller is not None else
                   dict(state='DISABLED', reason='vehicle TX disabled', per_channel_pwm_us=[1500] * 8))
        vehicle.update(configuration=None if self.controller is None else asdict(self.controller.config),
                       rejected_commands=self.rejected_commands,
                       last_command_rejection=self.last_command_rejection,
                       hardware_enabled=self.hardware_enabled,
                       first_fault=deepcopy(self.first_fault),
                       raw_feedback=deepcopy(self.last_feedback),
                       raw_feedback_age_s=None if self.last_feedback_time is None else
                       max(0.0, current - self.last_feedback_time),
                       max_batch_ms=self.max_batch_ms)
        result.update(vehicle=vehicle, tx_permitted=self.vehicle_tx_enabled,
                      state=vehicle['state'], reason=vehicle['reason'])
        return result

    def close(self):
        if self.closed:
            return
        try:
            if self.controller is not None:
                self.controller.stop(self.clock())
                self.controller.next_slow = self.clock()
                # One bounded best-effort stop set. Never claim physical stopping.
                self._send_batch(self.controller.tick(self.clock()))
        finally:
            try:
                super().close()
            finally:
                if self.lock is not None:
                    self.lock.close()
