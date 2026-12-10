"""Single-owner, bounded synchronous CAN I/O for the isolated thruster bench only.

No BCM/periodic send worker: continued TX depends on this control loop's health.
The lock excludes this tool, not third-party transmitters. Independent PDB kill
is mandatory: bounded best-effort CAN writes cannot guarantee a physical stop.
"""
from collections import Counter
from dataclasses import asdict
import fcntl
import hashlib
from pathlib import Path
import time
from .bench import BenchConfig, BenchController
from .protocol import decode, PROVENANCE
from .rawlog import SessionLog

CONTROL_IDS = frozenset((0, 0x70, 0x10, 0x11, 0x12, 0x13, 0x18))
FLAGS = ('is_extended_id', 'is_remote_frame', 'is_fd', 'is_error_frame')


class BenchRuntime:
    def __init__(self, config, *, clock=time.monotonic, bus_factory=None):
        # Revalidate before creating files or opening any transport.
        self.config = BenchConfig(**asdict(config))
        self.clock = clock
        self.controller = BenchController(self.config, clock())
        self.next_command = clock()
        self.closed = False
        self.counters = Counter()
        self.max_batch_ms = 0.
        digest = hashlib.sha256((config.interface + ':' + config.channel).encode()).hexdigest()
        locks = Path.home() / '.cache' / 'hornet_can' / 'locks'
        locks.mkdir(parents=True, exist_ok=True)
        self.lock = (locks / (digest + '.lock')).open('a')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            self.lock.close()
            raise
        self.bus = None
        self.log = None
        try:
            self.log = SessionLog(config.log_directory)
            if bus_factory is None:
                import can
                bus_factory = can.Bus
            # Guard is intentionally separate from the old physical-TX hard block.
            if config.interface == 'socketcan' and not config.enable_hardware:
                raise PermissionError('physical bench requires explicit hardware opt-in')
            self.bus = bus_factory(interface=config.interface, channel=config.channel,
                                   ignore_config=True, receive_own_messages=False, fd=False)
        except Exception:
            if self.log:
                self.log.close()
            self.lock.close()
            raise

    def _record(self, msg, direction, send_error=None):
        flags = {name: bool(getattr(msg, name, False)) for name in FLAGS}
        record = dict(direction=direction, id=msg.arbitration_id, data=bytes(msg.data).hex(),
                      dlc=msg.dlc, host_wall_ns=time.time_ns(), host_monotonic_s=self.clock(),
                      bus_timestamp=msg.timestamp, decoded=None, decode_error=None,
                      send_error=send_error, protocol_provenance=PROVENANCE, **flags)
        try:
            record['decoded'] = decode(msg.arbitration_id, msg.data, dlc=msg.dlc, **flags)
        except ValueError as exc:
            record['decode_error'] = str(exc)
        self.log.record(record)

    def _receive(self):
        for _ in range(128):
            try:
                msg = self.bus.recv(timeout=0)
            except Exception as exc:
                self.counters['rx_errors'] += 1
                self.controller.fault('receive error: ' + str(exc), self.clock())
                break
            if msg is None:
                break
            self.counters['rx_frames'] += 1
            self._record(msg, 'rx')  # unknown/malformed/control traffic included
            now = self.clock()
            if msg.is_error_frame:
                self.controller.fault('CAN error frame/bus-off', now)
            elif msg.arbitration_id in CONTROL_IDS:
                self.controller.fault('external transmitter conflict', now)
            elif msg.arbitration_id == 0x71:
                if (any(getattr(msg, f, False) for f in FLAGS)
                        or msg.dlc != 8 or len(msg.data) != 8):
                    self.controller.fault('malformed THR heartbeat frame', now)
                else:
                    self.controller.feedback(bytes(msg.data), now)

    def _send_batch(self, frames):
        import can
        start = self.clock()
        success = False
        try:
            for aid, data in frames:
                if self.clock()-start >= .025:
                    raise TimeoutError('command batch exceeded 25ms budget')
                msg = can.Message(arbitration_id=aid, data=data, is_extended_id=False,
                                  is_fd=False, check=True)
                try:
                    self.bus.send(msg, timeout=.003)
                except Exception as exc:
                    self._record(msg, 'tx', send_error=str(exc))
                    raise
                self.counters['tx_frames'] += 1
                self.counters[f'tx_{aid:03x}'] += 1
                self._record(msg, 'tx')
            if self.clock()-start >= .025:
                raise TimeoutError('command batch exceeded 25ms budget')
            self.controller.sent(frames, self.clock())
            success = True
        except Exception as exc:
            self.counters['tx_errors'] += 1
            self.controller.fault('transmit error: ' + str(exc), self.clock())
            # No recursive neutral retry. Next normal deadline is best-effort stop.
        finally:
            self.max_batch_ms = max(self.max_batch_ms, (self.clock()-start)*1000)
        return success

    def step(self):
        if self.closed:
            return
        self.controller.check(self.clock())  # late feedback cannot erase a missed deadline
        self._receive()
        now = self.clock()
        if now + 1e-9 >= self.next_command:
            self.next_command += .02
            if self.next_command <= now:
                self.next_command = now + .02  # no catch-up bursts after a stall
            self._send_batch(self.controller.tick(now))
            finished = self.clock()
            if self.next_command <= finished:
                self.next_command = finished + .02  # overrun is not an extra send opportunity

    def status(self):
        c, now = self.controller, self.clock()
        remaining = None if c.active_since is None else max(0., c.config.max_active_s-(now-c.active_since))
        return dict(state=c.state, reason=c.reason, latched=c.latched,
                    requested_n=c.requested_n,
                    selected_thruster=c.config.thruster if c.config.thrusters is None else None,
                    selected_thrusters=list(c.config.selected_channels),
                    per_channel_pwm_us=[c.pwm if n in c.config.selected_channels else 1500
                                        for n in range(1, 9)],
                    pwm_selected_us=c.pwm,
                    pwm_t3_us=c.pwm if 3 in c.config.selected_channels else 1500, seq=c.seq, ack=c.ack,
                    heartbeat_age_s=None if c.hb_time is None else max(0., now-c.hb_time),
                    thr_error=c.error, remaining_s=remaining, tx_counts=dict(self.counters),
                    max_batch_ms=self.max_batch_ms, hardware_enabled=self.config.enable_hardware,
                    interface=self.config.interface, channel=self.config.channel,
                    input_mode=self.config.input_mode, voltage=self.config.voltage,
                    raw_log_path=str(self.log.path), log_counts=dict(self.log.counters),
                    log_error=self.log.last_error,
                    feedback_note='STOPPED warnings are not an armed/healthy indication')

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.controller.stop(self.clock())
            # Finite three-attempt burst; never retry an individual failed frame.
            for i in range(3):
                now = self.clock()
                self.controller.next_slow = now
                self._send_batch(self.controller.tick(now))
                if i < 2:
                    time.sleep(.02)
        finally:
            try:
                self.bus.shutdown()
            finally:
                try:
                    self.log.close()
                finally:
                    self.lock.close()
