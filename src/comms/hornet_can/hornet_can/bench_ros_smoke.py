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


def run(log_directory, *, input_mode='newtons', thruster=3, thrusters=None):
    import can
    import rclpy
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from std_msgs.msg import Float64, UInt16, String
    from std_srvs.srv import Trigger
    from .bench import BenchConfig
    from .bench_ros import create_node

    # Validate the immutable selection before creating even a virtual transport.
    config = BenchConfig(voltage=16, thruster=thruster, thrusters=thrusters, input_mode=input_mode,
                         max_active_s=.45, log_directory=log_directory,
                         channel='ros-bench-smoke-' + uuid.uuid4().hex)
    selected = config.selected_channels
    single = selected[0] if config.thrusters is None else None
    channel = config.channel
    peer = can.Bus(interface='virtual', channel=channel, receive_own_messages=False)
    stop = Event()
    records, heartbeat_records, applied_vectors = [], [], []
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
                            applied_vectors.append((seq, pwm, armed))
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
        node = create_node(config)
        driver = Node('bench_smoke_driver')
        executor.add_node(node)
        executor.add_node(driver)
        kind, topic, value, expected_pwm = ((Float64, f'/hornet/thruster{thruster}/cmd_thrust', 1., 1544)
                                          if input_mode == 'newtons' else
                                          (UInt16, f'/comms/bench/thruster{thruster}/pwm_us', 1600, 1600))
        if config.thrusters is not None:
            topic = ('/comms/bench/group/cmd_thrust' if input_mode == 'newtons'
                     else '/comms/bench/group/pwm_us')
        pub = driver.create_publisher(kind, topic, 1)
        other_kind, other_topic, other_value = ((UInt16, f'/comms/bench/thruster{thruster}/pwm_us', 1800)
                                               if input_mode == 'newtons' else
                                               (Float64, f'/hornet/thruster{thruster}/cmd_thrust', 1600.))
        if config.thrusters is not None:
            other_topic = ('/comms/bench/group/pwm_us' if input_mode == 'newtons'
                           else '/comms/bench/group/cmd_thrust')
        inactive_pub = driver.create_publisher(other_kind, other_topic, 1)
        wrong_thruster = 1 if thruster != 1 else 2
        wrong_topic = (f'/hornet/thruster{wrong_thruster}/cmd_thrust' if input_mode == 'newtons'
                       else f'/comms/bench/thruster{wrong_thruster}/pwm_us')
        wrong = driver.create_publisher(kind, wrong_topic, 1)
        statuses = []
        status_sub = driver.create_subscription(String, '/comms/bench/status',
                                                 lambda m: statuses.append(json.loads(m.data)), 10)
        publish = [False]
        timer = driver.create_timer(.02, lambda: (pub.publish(kind(data=value)) if publish[0] else None,
                                                  wrong.publish(kind(data=1600. if input_mode == 'newtons' else 1800)),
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
        assert wrong.get_subscription_count() == inactive_pub.get_subscription_count() == 0
        command_topics = [s.topic_name for s in node.subscriptions
                          if s.topic_name.endswith(('/cmd_thrust', '/pwm_us'))]
        assert command_topics == [topic]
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
        for _, aid, d in records:
            if aid in (0x10, 0x11):
                assert struct.unpack('<4H', d)[1:] == (1500,)*3
            elif aid == 0x12:
                assert struct.unpack('<3HBB', d)[1:3] == (1500,)*2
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
        selected_id = 0x10 + (selected[0]-1)//3
        selected_offset = 2 + 2*((selected[0]-1) % 3)
        nonneutral = [d for _, aid, d in records if aid == selected_id
                      and struct.unpack_from('<H', d, selected_offset)[0] != 1500]
        assert nonneutral
        expected_vector = tuple(expected_pwm if n in selected else 1500 for n in range(1, 9))
        active_vectors = [v for _, v, _ in applied_vectors if v != (1500,)*8]
        assert active_vectors and all(v == expected_vector for v in active_vectors)
        assert applied_vectors[-1][1:] == ((1500,)*8, False)
        for _, aid, d in records:
            if aid in (0x10, 0x11, 0x12):
                pulses = (struct.unpack('<4H', d)[1:] if aid != 0x12
                          else struct.unpack('<3HBB', d)[1:3])
                for index, pulse in enumerate(pulses, start=1+3*(aid-0x10)):
                    assert pulse in ((1500, expected_pwm) if index in selected else (1500,))
                if aid == 0x12:
                    assert d[7] == 9
            elif aid == 0x13:
                assert d[2:] == bytes((0, 0, 0, 0, 0, 9))
        assert all(s['selected_thruster'] == single and s['selected_thrusters'] == list(selected)
                   for s in statuses)
        running = [s for s in statuses if s['state'] == 'RUNNING']
        assert running
        assert all(s['pwm_selected_us'] == expected_pwm and
                   s['pwm_t3_us'] == (expected_pwm if 3 in selected else 1500) for s in running)
        assert statuses[-1]['pwm_selected_us'] == statuses[-1]['pwm_t3_us'] == 1500
        assert all(counts[i] == counts[0x10] for i in (0x11, 0x12, 0x13))
        assert counts[0] == counts[0x70] and counts[0] > 5
        # Mid-session observations exclude startup/shutdown transition bursts.
        rates = {}
        for aid in (0, 0x70, 0x10, 0x11, 0x12, 0x13):
            times = [t for t, i, _ in records if i == aid]
            rates[f'{aid:03x}'] = (len(times)-1)/(times[-1]-times[0])
        assert 40 < rates['010'] < 65, rates
        t3_nonneutral = sum(1 for _, aid, d in records if aid == 0x10
                            and struct.unpack_from('<H', d, 6)[0] != 1500)
        return dict(state=state, input_mode=input_mode, selected_thruster=single,
                    selected_thrusters=list(selected),
                    nonneutral_selected_frames=len(nonneutral), only_selected_non_neutral=True,
                    all_selected_received_shared_command=True,
                    nonneutral_t3_frames=t3_nonneutral,
                    other_thrusters_neutral=True,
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
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--thruster', type=int, choices=range(1, 9), default=3)
    selection.add_argument('--thrusters', type=int, nargs='+')
    args = parser.parse_args(argv)
    print(json.dumps(run(args.log_directory, input_mode=args.input_mode, thruster=args.thruster,
                         thrusters=args.thrusters), allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
