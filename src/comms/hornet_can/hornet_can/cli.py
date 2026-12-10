"""Receive/log CLI: no arm or transmit option, even with a TX-enabled config."""
import argparse
import json
import math
import sys
import time
from .runtime import Bridge, load_config


def dashboard(status):
    def number(value):
        return '-' if value is None else f'{value:.3f}'
    lines = ['Hornet CAN RX ONLY | provisional timeouts; liveness is NOT payload health or safety',
             status['protocol_provenance'],
             'Board     ID   state       age_s   Hz      max_gap_s count DLC changes payload (hex) expected_Hz decoded']
    for b in status['heartbeat']['boards'].values():
        lines.append(f"{b['board']:9} 0x{b['id']:02X} {b['state']:11} "
                     f"{number(b['age_s']):>7} {number(b['observed_hz']):>7} "
                     f"{number(b['max_gap_s']):>9} {b['count']:5} "
                     f"{str(b['dlc']):>3} {b['dlc_changes']:7} {b['payload_hex'] if b['payload_hex'] is not None else '-'} "
                     f"{b['expected_hz']:>6} {json.dumps(b['decoded']) if b['decoded'] is not None else b['decode_error'] or '-'}")
    lines.append('Received known IDs only (absence is NOT a health claim): ID name age_s observed_Hz expected_Hz decoded')
    for name, entry in status['latest'].items():
        lines.append(f"0x{entry['id']:03X} {name} {number(entry['age_s'])} "
                     f"{number(entry['observed_hz'])} {entry['expected_hz']} "
                     f"{json.dumps(entry['decoded']) if entry['decoded'] is not None else entry['decode_error']}")
    lines += [f"raw_log: {status['raw_log']}",
              f"rx={status.get('rx_frames', 0)} rx_errors={status.get('rx_errors', 0)} "
              f"tx={status.get('tx_frames', 0)} monitor={status['heartbeat']['counters']}",
              'log: ' + ' '.join(f'{key}={status["log"].get(key, 0)}'
                                 for key in ('queued', 'written', 'dropped', 'errors', 'shutdown_timeout')),
              f"log_error: {status['log_error'] or '-'}"]
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--interface', choices=('socketcan', 'virtual'))
    parser.add_argument('--channel')
    parser.add_argument('--log-directory')
    parser.add_argument('--seconds', type=float, default=0., help='0 = until Ctrl-C')
    parser.add_argument('--dashboard', action='store_true', help='human snapshots; redraw only on TTY')
    parser.add_argument('--heartbeat-timeout', type=float, help='provisional global timeout seconds, NOT a safety watchdog')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds < 0:
        parser.error('--seconds must be finite and nonnegative')
    if args.heartbeat_timeout is not None and (not math.isfinite(args.heartbeat_timeout) or args.heartbeat_timeout <= 0):
        parser.error('--heartbeat-timeout must be positive and finite')
    cfg = load_config(args.config)
    for key in ('interface', 'channel', 'log_directory'):
        value = getattr(args, key)
        if value is not None:
            cfg[key] = value
    if args.heartbeat_timeout is not None:
        cfg['heartbeat_timeout_s'] = args.heartbeat_timeout
    cfg.update(enable_tx=False, protocol_confirmed=False, heartbeat_layout_confirmed=False,
               sensor_protocol_confirmed=False)
    bridge = Bridge(cfg)
    def report(event):
        status = bridge.status()
        if args.dashboard:
            prefix = '\x1b[2J\x1b[H' if sys.stdout.isatty() else ''
            print(prefix + event + '\n' + dashboard(status), flush=True)
        else:
            print(json.dumps({'event': event, **status}, allow_nan=False), flush=True)
    report('session_start')
    started, last_report = time.monotonic(), time.monotonic()
    try:
        while not args.seconds or time.monotonic() - started < args.seconds:
            bridge.poll()
            if bridge.io_fault:
                break
            now = time.monotonic()
            if now - last_report >= 1:
                report('status')
                last_report = now
            time.sleep(.001)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        report('session_end')
    return 1 if bridge.io_fault or bridge.log.counters['errors'] or bridge.log.counters['shutdown_timeout'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
