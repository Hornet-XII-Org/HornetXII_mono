"""Receive/log CLI: no arm or transmit option, even with a TX-enabled config."""
import argparse
import json
import math
import time
from .runtime import Bridge, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--interface', choices=('socketcan', 'virtual'))
    parser.add_argument('--channel')
    parser.add_argument('--log-directory')
    parser.add_argument('--seconds', type=float, default=0., help='0 = until Ctrl-C')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds < 0:
        parser.error('--seconds must be finite and nonnegative')
    cfg = load_config(args.config)
    for key in ('interface', 'channel', 'log_directory'):
        value = getattr(args, key)
        if value is not None:
            cfg[key] = value
    cfg.update(enable_tx=False, protocol_confirmed=False, heartbeat_layout_confirmed=False)
    bridge = Bridge(cfg)
    print(json.dumps({'event': 'session_start', **bridge.status()}), flush=True)
    started, last_report = time.monotonic(), time.monotonic()
    try:
        while not args.seconds or time.monotonic() - started < args.seconds:
            bridge.poll()
            if bridge.io_fault:
                break
            now = time.monotonic()
            if now - last_report >= 1:
                print(json.dumps({'event': 'status', **bridge.status()}), flush=True)
                last_report = now
            time.sleep(.001)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        print(json.dumps({'event': 'session_end', **bridge.status()}), flush=True)
    return 1 if bridge.io_fault or bridge.log.counters['errors'] or bridge.log.counters['shutdown_timeout'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
