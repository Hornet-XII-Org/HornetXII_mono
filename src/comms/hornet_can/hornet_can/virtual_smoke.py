"""Real python-can in-memory integration only. NEVER opens SocketCAN/vcan."""
import argparse
import json
import struct
import time
from uuid import uuid4
from .runtime import Bridge, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=20)
    parser.add_argument('--log-directory', default='~/.ros/hornet_can/virtual-smoke')
    args = parser.parse_args(argv)
    if not 1 <= args.samples <= 1000:
        parser.error('--samples must be between 1 and 1000')
    import can
    channel = 'hornet_bringup_' + uuid4().hex
    cfg = load_config()
    cfg.update(interface='virtual', channel=channel, log_directory=args.log_directory,
               sensor_protocol_confirmed=True, sensor_ids=[0x21, 0x22, 0x25])
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)
    received = []
    started = time.monotonic()
    try:
        for seq in range(args.samples):
            frames = [(0x25, struct.pack('<IH', seq*5000, seq)),
                      (0x21, struct.pack('<3hH', 8192, 0, -8192, seq)),
                      (0x22, struct.pack('<3hH', 655, 0, -655, seq))]
            for aid, payload in frames:
                peer.send(can.Message(arbitration_id=aid, data=payload, is_extended_id=False), timeout=.01)
            received.extend(bridge.poll())
            if seq == 0:
                for aid, payload in frames:
                    peer.send(can.Message(arbitration_id=aid, data=payload, is_extended_id=False), timeout=.01)
                received.extend(bridge.poll())
            time.sleep(max(0., started + (seq+1)*.005 - time.monotonic()))
        peer.send(can.Message(arbitration_id=0x777, data=b'unknown', is_extended_id=False))
        peer.send(can.Message(arbitration_id=0x21, data=b'bad', is_extended_id=False))
        received.extend(bridge.poll())
        assert peer.recv(timeout=.01) is None, 'bridge unexpectedly transmitted'
        assert len(received) == args.samples, 'incomplete or duplicate samples'
        assert bridge.status()['rx_frames'] == args.samples*3 + 5
    finally:
        bridge.close()
        peer.shutdown()
    records = [json.loads(line) for line in bridge.log.path.read_text().splitlines()]
    assert len(records) == bridge.log.counters['written'] == args.samples*3 + 5
    assert records[0]['decoded'] == {'t_us': 0, 'seq': 0}
    assert records[-1]['decoded'] is None and records[-1]['decode_error']
    assert bridge.log.counters['dropped'] == 0 and bridge.log.counters['errors'] == 0
    print(json.dumps({'interface': 'virtual', 'channel': channel,
                      'samples': len(received), 'raw_frames': bridge.counters['rx_frames'],
                      'tx_frames': bridge.counters['tx_frames'], 'log_written': bridge.log.counters['written'],
                      'raw_log': str(bridge.log.path)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
