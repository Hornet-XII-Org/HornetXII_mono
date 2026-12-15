"""ROS-independent receive/log runtime. python-can is imported only on use."""
from collections import Counter
from copy import deepcopy
import math
from pathlib import Path
import time
from .core import RESERVED, valid_ids
from .monitor import HeartbeatMonitor
from .registry import identify
from .protocol import decode, EXPECTED_HZ, PROVENANCE
from .rawlog import SessionLog
from .safety import Safety
from .sensor import Assembler

DEFAULTS = {
    'interface': 'socketcan', 'channel': 'can0',
    'enable_tx': False, 'protocol_confirmed': False,
    'heartbeat_layout_confirmed': False, 'sensor_protocol_confirmed': False,
    'thrust_ids': [None]*3, 'sensor_ids': [0x21, 0x22, 0x25], 'thrust_limits_n': [None]*8,
    'publish_can_scalars': False, 'imu_frame_id': 'imu_link',
    'thruster_voltage_v': None, 'thrust_signs': [1]*8, 'pwm_min_us': 1400, 'pwm_max_us': 1600,
    'command_timeout_s': .1, 'max_skew_s': .02, 'command_period_s': .02,
    'imu_assembly_timeout_s': .025, 'imu_pending_capacity': 32,
    'log_directory': '~/.ros/hornet_can/logs', 'log_queue_size': 4096,
    'rx_batch_size': 128,
    'heartbeat_timeout_s': 2., 'heartbeat_timeouts_s': {},
}


def load_config(path=None):
    cfg = deepcopy(DEFAULTS)
    if path:
        import yaml
        supplied = yaml.safe_load(Path(path).expanduser().read_text())
        if not isinstance(supplied, dict) or set(supplied) - set(DEFAULTS):
            raise ValueError('config must be a mapping of known keys')
        cfg.update(supplied)
    return validate_config(cfg)


def validate_config(config):
    cfg = deepcopy(DEFAULTS)
    if set(config) - set(DEFAULTS):
        raise ValueError('unknown config key')
    cfg.update(deepcopy(config))
    if not isinstance(cfg['heartbeat_timeouts_s'], dict):
        raise ValueError('heartbeat_timeouts_s must be a mapping')
    HeartbeatMonitor(cfg['heartbeat_timeout_s'], cfg['heartbeat_timeouts_s'])
    if cfg['interface'] not in ('socketcan', 'virtual') or not isinstance(cfg['channel'], str) or not cfg['channel']:
        raise ValueError('only explicit socketcan/virtual channel supported')
    for key in ('enable_tx', 'protocol_confirmed', 'heartbeat_layout_confirmed', 'sensor_protocol_confirmed', 'publish_can_scalars'):
        if type(cfg[key]) is not bool:
            raise ValueError(key + ' must be a boolean')
    if not isinstance(cfg['imu_frame_id'], str) or not cfg['imu_frame_id'].strip():
        raise ValueError('imu_frame_id must be a nonempty string')
    configured = []
    for key in ('thrust_ids', 'sensor_ids'):
        ids = cfg[key]
        if not isinstance(ids, list) or len(ids) != 3:
            raise ValueError(key + ' needs three IDs or nulls')
        for identifier in ids:
            if identifier is not None:
                if type(identifier) is not int or not 0 <= identifier <= 0x7ff or identifier in RESERVED:
                    raise ValueError('invalid/reserved ID')
                configured.append(identifier)
    if len(set(configured)) != len(configured):
        raise ValueError('all configured IDs must be distinct')
    if cfg['sensor_protocol_confirmed'] and not valid_ids(cfg['sensor_ids']):
        raise ValueError('sensor confirmation requires complete IDs')
    from .thrust_map import T200ThrustMap
    # Validate limits even with no voltage selected; missing voltage forbids arm, not RX.
    T200ThrustMap(cfg['thruster_voltage_v'] if cfg['thruster_voltage_v'] is not None else 16,
                  cfg['pwm_min_us'], cfg['pwm_max_us'])
    if (not isinstance(cfg['thrust_signs'], list) or len(cfg['thrust_signs']) != 8
            or any(type(s) is not int or s not in (-1,1) for s in cfg['thrust_signs'])):
        raise ValueError('eight thrust signs +1/-1 required')
    limits = cfg['thrust_limits_n']
    if not isinstance(limits, list) or len(limits) != 8:
        raise ValueError('eight actual limits or nulls required')
    for limit in limits:
        if limit is not None and (type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0):
            raise ValueError('limit must be positive finite newtons')
    for key in ('command_timeout_s', 'max_skew_s', 'command_period_s', 'imu_assembly_timeout_s'):
        val = cfg[key]
        if type(val) not in (int, float) or not math.isfinite(val) or val <= 0:
            raise ValueError('positive finite timing required: ' + key)
    if cfg['max_skew_s'] > cfg['command_timeout_s']:
        raise ValueError('skew exceeds timeout')
    for key in ('imu_pending_capacity', 'log_queue_size', 'rx_batch_size'):
        if type(cfg[key]) is not int or not 1 <= cfg[key] <= 100000:
            raise ValueError('invalid bound: ' + key)
    if not isinstance(cfg['log_directory'], str) or not cfg['log_directory']:
        raise ValueError('log directory required')
    return cfg


def open_bus(config, factory=None):
    if factory is None:
        import can
        factory = can.Bus
    # SocketCAN link/bitrate are operator prerequisites, never configured here.
    return factory(interface=config['interface'], channel=config['channel'],
                   ignore_config=True, receive_own_messages=False)


class Bridge:
    def __init__(self, config, *, frame_observer=None):
        self.config = validate_config(config)
        self.frame_observer = frame_observer
        self.heartbeat = HeartbeatMonitor(self.config['heartbeat_timeout_s'], self.config['heartbeat_timeouts_s'])
        self.counters = Counter()
        self.latest = {}  # known classic IDs only: bounded by the registry
        self.decoded_events = []  # current poll only: bounded by rx_batch_size
        self.io_fault = False
        self.closed = False
        self.log = SessionLog(self.config['log_directory'], self.config['log_queue_size'])
        try:
            self.bus = open_bus(self.config)
        except Exception:
            self.log.close()
            raise
        self.safety = Safety(self.config, self._send)
        self.assembler = (Assembler(self.config['sensor_ids'], self.config['imu_assembly_timeout_s'],
                                    self.config['imu_pending_capacity'])
                          if self.config['sensor_protocol_confirmed'] else None)

    def _send(self, frame):
        if self.config['interface'] != 'virtual' or not self.safety.permitted:
            raise PermissionError('physical TX is intentionally unsupported')
        import can
        self.bus.send(can.Message(arbitration_id=frame.arbitration_id, data=frame.data,
                                  is_extended_id=False, is_fd=False, check=True), timeout=.01)
        self.counters['tx_frames'] += 1

    def poll(self, now=None):
        self.decoded_events = []
        if self.closed or self.io_fault:
            return []
        samples = []
        for _ in range(self.config['rx_batch_size']):
            try:
                msg = self.bus.recv(timeout=0)
            except Exception as exc:
                self.counters['rx_errors'] += 1
                self.io_fault = True
                self.safety.fault('receive failure: ' + str(exc))
                break
            if msg is None:
                break
            received = time.monotonic() if now is None else now
            self.counters['rx_frames'] += 1
            receive_wall_ns = time.time_ns()
            flags = {k: bool(getattr(msg, k)) for k in ('is_extended_id', 'is_remote_frame', 'is_fd', 'is_error_frame')}
            record = {'host_wall_ns': receive_wall_ns, 'host_monotonic_ns': time.monotonic_ns(),
                      'bus_timestamp': msg.timestamp, 'id': msg.arbitration_id,
                      'dlc': msg.dlc, 'data': bytes(msg.data).hex(), **flags,
                      **identify(msg.arbitration_id, **flags), 'protocol_provenance': PROVENANCE,
                      'decoded': None, 'decode_error': None}
            try:
                record['decoded'] = decode(msg.arbitration_id, msg.data, dlc=msg.dlc, **flags)
            except ValueError as exc:
                record['decode_error'] = str(exc)
                self.counters['decode_errors'] += 1
            # Retain every delivered raw frame even when type/DLC/semantic decoding fails.
            self.log.record(record)
            if self.frame_observer is not None:
                try:
                    self.frame_observer(record, received)
                except Exception as exc:
                    self.io_fault = True
                    self.safety.fault('receive observer failure: ' + str(exc))
                    break
            if (record['message_name'] != 'UNKNOWN' and msg.dlc == len(msg.data)
                    and 0 <= msg.dlc <= 8):
                name = record['message_name']
                old = self.latest.get(name)
                self.latest[name] = {**record, 'last_receive_monotonic': received,
                    'first_receive_monotonic': old['first_receive_monotonic'] if old else received,
                    'count': old['count'] + 1 if old else 1,
                    'expected_hz': EXPECTED_HZ[msg.arbitration_id]}
                if record['decode_error'] is None:
                    self.decoded_events.append({**record, 'receive_monotonic': received})
            self.heartbeat.feed(msg.arbitration_id, msg.data, received, dlc=msg.dlc, **flags)
            if self.assembler:
                sample = self.assembler.feed(msg.arbitration_id, msg.data, received, dlc=msg.dlc, **flags)
                if sample is not None:
                    sample['receive_wall_ns'] = receive_wall_ns
                    samples.append(sample)
        self.safety.tick(time.monotonic() if now is None else now)
        return samples

    def led_healthy(self, now):
        """Advisory transport health only; alarm-data freshness is checked separately."""
        return not self.closed and not self.io_fault

    def status(self, now=None):
        now = time.monotonic() if now is None else now
        latest = {}
        for name, entry in self.latest.items():
            elapsed = entry['last_receive_monotonic'] - entry['first_receive_monotonic']
            hz = (entry['count']-1)/elapsed if elapsed > 0 else None
            latest[name] = {**entry, 'age_s': now - entry['last_receive_monotonic'],
                            'observed_hz': hz if hz is None or math.isfinite(hz) else None}
        return {**dict(self.counters), 'state': self.safety.state, 'reason': self.safety.reason,
                'tx_permitted': self.safety.permitted, 'raw_log': str(self.log.path),
                'protocol_provenance': PROVENANCE, 'latest': latest,
                'mapping': deepcopy(self.safety.mapping_status),
                'log': dict(self.log.counters), 'log_error': self.log.last_error,
                'sensor': dict(self.assembler.counters) if self.assembler else {},
                'heartbeat': self.heartbeat.status(now)}

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.safety.disarm()  # at most one virtual neutral-vector attempt; NEVER physical
        finally:
            try:
                self.bus.shutdown()
            finally:
                self.log.close()
