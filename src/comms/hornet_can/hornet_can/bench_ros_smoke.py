"""Real ROS services/subscribers/timers + in-process python-can virtual MCU.

SIMULATION ONLY: Power and correct v0.9 firmware are assumed by this peer.
No SocketCAN option exists. This is not electrical/watchdog/hardware validation.
"""
import argparse
from collections import Counter
import json
import struct
from threading import Event, Thread
import time
import uuid


def run(log_directory, *, input_mode='newtons'):
    import can
    import rclpy
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from std_msgs.msg import Float64, UInt16, String
    from std_srvs.srv import Trigger
    from .bench import BenchConfig
    from .bench_ros import create_node

    channel = 'ros-bench-smoke-' + uuid.uuid4().hex
    peer = can.Bus(interface='virtual', channel=channel, receive_own_messages=False)
    stop = Event()
    records, heartbeat_records = [], []
    errors = []

    def simulate():
        stopped, armed, host_ok, applied, pwm = True, False, True, 0, (1500,)*8
        partial = {}
        next_hb = time.monotonic()
        try:
            while not stop.is_set():
                msg = peer.recv(timeout=.002)
                now = time.monotonic()
                if msg is not None:
                    aid, d = msg.arbitration_id, bytes(msg.data)
                    records.append((now, aid, d))
                    if aid == 0:
                        stopped = bool(d[0])
                    elif aid == 0x70:
                        host_ok = d[0] == 1
                    elif aid in (0x10, 0x11, 0x12):
                        seq = struct.unpack_from('<H', d)[0]
                        parts = partial.setdefault(seq, {})
                        parts[aid] = d
                        if len(parts) == 3:
                            assert parts[0x12][7] == 9
                            armed = bool(parts[0x12][6] & 1)
                            pwm = (*struct.unpack('<4H', parts[0x10])[1:],
                                   *struct.unpack('<4H', parts[0x11])[1:],
                                   *struct.unpack('<3HBB', parts[0x12])[1:3])
                            applied = seq
                            partial.clear()
                if now >= next_hb:
                    err = (4 if stopped or not host_ok else 0) | (0 if armed else 32)
                    data = struct.pack('<BBHHBB', 2 if err else 1, err, 10, applied,
                                       int(armed and not stopped and host_ok and pwm != (1500,)*8), 0)
                    peer.send(can.Message(arbitration_id=0x71, is_extended_id=False, data=data))
                    heartbeat_records.append((now, applied, err))
                    next_hb = now + .1
        except Exception as exc:
            errors.append(repr(exc))

    thread = Thread(target=simulate, daemon=True)
    thread.start()
    owns_context = not rclpy.ok()
    if owns_context:
        rclpy.init(args=[])
    node = driver = None
    executor = SingleThreadedExecutor()
    try:
        node = create_node(BenchConfig(voltage=16, channel=channel, input_mode=input_mode, max_active_s=.45,
                                       log_directory=log_directory))
        driver = Node('bench_smoke_driver')
        executor.add_node(node)
        executor.add_node(driver)
        kind, topic, value, expected_pwm = ((Float64, '/hornet/thruster3/cmd_thrust', 1., 1544)
                                          if input_mode == 'newtons' else
                                          (UInt16, '/comms/bench/thruster3/pwm_us', 1600, 1600))
        pub = driver.create_publisher(kind, topic, 1)
        other_kind, other_topic, other_value = ((UInt16, '/comms/bench/thruster3/pwm_us', 1800)
                                               if input_mode == 'newtons' else
                                               (Float64, '/hornet/thruster3/cmd_thrust', 1600.))
        inactive_pub = driver.create_publisher(other_kind, other_topic, 1)
        wrong = driver.create_publisher(Float64, '/hornet/thruster1/cmd_thrust', 1)
        statuses = []
        status_sub = driver.create_subscription(String, '/comms/bench/status',
                                                 lambda m: statuses.append(json.loads(m.data)), 10)
        publish = [False]
        timer = driver.create_timer(.02, lambda: (pub.publish(kind(data=value)) if publish[0] else None,
                                                  wrong.publish(Float64(data=1600.)),
                                                  inactive_pub.publish(other_kind(data=other_value))))
        client = driver.create_client(Trigger, '/comms/bench/arm')

        def until(predicate, timeout=2.):
            deadline = time.monotonic() + timeout
            while not predicate():
                executor.spin_once(timeout_sec=.005)
                assert not errors, errors
                assert time.monotonic() < deadline, node.runtime.status()

        def pump(duration):
            end = time.monotonic()+duration
            until(lambda: time.monotonic() >= end, duration+1.)

        until(lambda: pub.get_subscription_count() == 1 and client.service_is_ready()
              and node.runtime.controller.ack_record is not None)
        publish[0] = True
        pump(.18)
        publish[0] = False
        assert node.runtime.controller.state == 'STOPPED'
        future = client.call_async(Trigger.Request())
        until(future.done)
        assert future.result().success, future.result().message
        until(lambda: node.runtime.controller.state in ('READY', 'FAULT'))
        assert node.runtime.controller.state == 'READY', node.runtime.status()
        pump(.12)
        assert node.runtime.controller.state == 'READY', 'pre-arm input was replayed'
        assert all(struct.unpack('<4H', d)[3] == 1500 for _, aid, d in records if aid == 0x10)
        publish[0] = True
        until(lambda: node.runtime.controller.state == 'RUNNING')
        until(lambda: node.runtime.controller.state == 'FAULT')
        publish[0] = False
        assert 'duration' in node.runtime.controller.reason, node.runtime.status()
        until(lambda: any(s['state'] == 'FAULT' for s in statuses), timeout=.6)
        pump(.05)
        state = node.runtime.controller.state
        raw_path = str(node.runtime.log.path)
        node.destroy_node()
        node = None
        # Allow simulator to consume final bounded stop burst.
        time.sleep(.02)
        assert not errors, errors
        counts = Counter(aid for _, aid, _ in records)
        nonneutral = [d for _, aid, d in records if aid == 0x10 and struct.unpack('<4H', d)[3] != 1500]
        assert nonneutral
        for _, aid, d in records:
            if aid == 0x10:
                assert struct.unpack('<4H', d)[1:3] == (1500, 1500)
                assert struct.unpack('<4H', d)[3] in (1500, expected_pwm)
            elif aid == 0x11:
                assert struct.unpack('<4H', d)[1:] == (1500,)*3
            elif aid == 0x12:
                assert struct.unpack('<3HBB', d)[1:3] == (1500,)*2
                assert d[7] == 9
            elif aid == 0x13:
                assert d[2:] == bytes((0, 0, 0, 0, 0, 9))
        assert all(counts[i] == counts[0x10] for i in (0x11, 0x12, 0x13))
        assert counts[0] == counts[0x70] and counts[0] > 5
        # Mid-session observations exclude startup/shutdown transition bursts.
        rates = {}
        for aid in (0, 0x70, 0x10, 0x11, 0x12, 0x13):
            times = [t for t, i, _ in records if i == aid]
            rates[f'{aid:03x}'] = (len(times)-1)/(times[-1]-times[0])
        assert 40 < rates['010'] < 65, rates
        return dict(state=state, input_mode=input_mode, nonneutral_t3_frames=len(nonneutral), other_thrusters_neutral=True,
                    tx_counts={f'{aid:03x}': n for aid, n in counts.items()},
                    observed_hz=rates, heartbeat_count=len(heartbeat_records), raw_log_path=raw_path,
                    validation='real ROS; in-process virtual CAN; synthetic v0.9 MCU; NO hardware')
    finally:
        if node is not None:
            node.destroy_node()
        if driver is not None:
            driver.destroy_node()
        executor.shutdown(timeout_sec=.2)
        stop.set()
        thread.join(timeout=.5)
        peer.shutdown()
        if owns_context and rclpy.ok():
            rclpy.shutdown()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log-directory', required=True)
    parser.add_argument('--input-mode', choices=('newtons', 'pwm'), default='newtons')
    args = parser.parse_args(argv)
    print(json.dumps(run(args.log_directory, input_mode=args.input_mode), allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
