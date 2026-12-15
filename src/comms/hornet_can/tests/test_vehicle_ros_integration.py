"""Real ROS commands -> in-memory MCU model. Never opens SocketCAN or SPI."""
import importlib.util
import struct
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(importlib.util.find_spec('rclpy') is None, reason='requires ROS 2')


@pytest.mark.parametrize('enabled, stalled_led, queued, servo_stale', [
    (False, False, False, False), (True, False, False, False), (True, True, False, False),
    (True, False, True, False), (True, False, False, True)])
def test_ros_vehicle_outputs_are_gated_and_watchdog_stops_each_channel(
        tmp_path, enabled, stalled_led, queued, servo_stale):
    import can
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.parameter import Parameter
    from std_msgs.msg import Float64
    from std_srvs.srv import Trigger
    from hornet_can.thrust_map import T200ThrustMap

    assert importlib.util.find_spec('hornet_can.vehicle_ros'), 'vehicle ROS adapter missing'
    from hornet_can.vehicle_ros import create_node

    from threading import Event
    led_entered, led_release = Event(), Event()

    class BlockingLed:
        def __init__(self, pixel_count=30):
            pass

        def set_color(self, color):
            led_entered.set()
            led_release.wait(timeout=5.0)

        def close(self):
            pass

    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    node = probe = peer = None
    try:
        channel = 'vehicle-ros-' + uuid4().hex
        node = create_node(context=context, led_factory=BlockingLed if stalled_led else None,
                           parameter_overrides=[
            Parameter(name, value=value) for name, value in {
                'interface': 'virtual', 'channel': channel, 'log_directory': str(tmp_path),
                'enable_tx': enabled, 'protocol_confirmed': enabled,
                'mapping_confirmed': enabled, 'thruster_voltage_v': 16.0,
                'command_timeout_s': .2, 'max_active_s': 0.0, 'led_enabled': stalled_led,
                'ignore_servo_stale': servo_stale,
            }.items()])
        assert node.get_parameter('max_active_s').value == 0.0
        if enabled:
            assert node.bridge.controller.config.max_active_s == 0.0
        probe = Node('vehicle_probe_' + uuid4().hex[:8], context=context)
        publishers = [probe.create_publisher(Float64, f'/hornet/thruster{i}/cmd_thrust', 1)
                      for i in range(1, 9)]
        arm_client = probe.create_client(Trigger, '/comms/can/arm')
        executor.add_node(node)
        executor.add_node(probe)
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)
        pieces, captured, received = {}, [], []
        model = {'stop': True, 'seq': 0, 'arm': False, 'pwm': [1500] * 8, 'last_hb': 0.0}

        def pump(spin=True):
            if spin:
                executor.spin_once(timeout_sec=.001)
            else:
                node.bridge.poll()
                time.sleep(.001)
            while (message := peer.recv(timeout=0)) is not None:
                aid, data = message.arbitration_id, bytes(message.data)
                received.append((aid, data))
                if aid == 0:
                    model['stop'] = bool(data[0])
                elif aid in (0x10, 0x11, 0x12):
                    seq = struct.unpack_from('<H', data)[0]
                    pieces.setdefault(seq, {})[aid] = data
                    if len(pieces[seq]) == 3:
                        group = pieces.pop(seq)
                        model['seq'] = seq
                        model['pwm'] = [*struct.unpack('<4H', group[0x10])[1:],
                                        *struct.unpack('<4H', group[0x11])[1:],
                                        *struct.unpack('<3HBB', group[0x12])[1:3]]
                        model['arm'] = bool(group[0x12][6] & 1)
                        assert group[0x12][7] == 9
                        if model['arm'] and not model['stop']:
                            captured.append(list(model['pwm']))
                elif aid == 0x13:
                    assert data[2:7] == bytes(5), 'unexpected servo activation'
            now = time.monotonic()
            if enabled and now - model['last_hb'] >= .1:
                model['last_hb'] = now
                error = (32 if not model['arm'] else 0) | (4 if model['stop'] else 0)
                if servo_stale:
                    error |= 0x40
                feedback = struct.pack('<BBHHBB', 2 if error else 1, error, 1,
                                       model['seq'], int(model['arm'] and not model['stop']), 0)
                peer.send(can.Message(arbitration_id=0x71, data=feedback, is_extended_id=False))

        def until(predicate, timeout=4.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                pump()
                if predicate():
                    return
            assert predicate(), node.bridge.status()

        until(lambda: all(publisher.get_subscription_count() > 0 for publisher in publishers)
              and arm_client.service_is_ready())
        values = [-1.0, -.75, -.5, -.25, .25, .5, .75, 1.0]
        if not enabled:
            for publisher, value in zip(publishers, values):
                publisher.publish(Float64(data=value))
            future = arm_client.call_async(Trigger.Request())
            until(future.done)
            assert future.result().success is False
            assert received == []
            assert node.bridge.status()['tx_permitted'] is False
            return

        if queued:
            # Stop the executor entirely: middleware receives all eight while STOPPED.
            assert node.bridge.controller.state == 'STOPPED'
            for publisher, value in zip(publishers, values):
                publisher.publish(Float64(data=value))
            time.sleep(.05)
            states = set()

            def manually_until(predicate):
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    pump(spin=False)
                    states.add(node.bridge.controller.state)
                    if predicate():
                        return
                assert predicate(), node.bridge.status()

            manually_until(lambda: node.bridge.controller.ack_record is not None)
            assert node.bridge.arm()[0]
            states.add(node.bridge.controller.state)
            manually_until(lambda: node.bridge.controller.state == 'READY')
            assert {'ARMING', 'RELEASING', 'READY'} <= states
            # No subscription callback has run since the STOPPED publications.
            for _ in range(60):
                pump()
            assert node.bridge.controller.state == 'READY', node.bridge.status()
            assert node.bridge.controller.requested_n is None
            assert all(pwm == [1500] * 8 for pwm in captured)
            assert node.bridge.status()['vehicle']['rejected_commands'] == 8
            assert node.bridge.status()['vehicle']['last_command_rejection'] == 'receipt is not after READY'
            for aid, data in received:
                if aid in (0x10, 0x11):
                    assert struct.unpack('<4H', data)[1:] == (1500,) * 3
                elif aid == 0x12:
                    assert struct.unpack('<3HBB', data)[1:3] == (1500,) * 2
        else:
            until(lambda: node.bridge.controller.ack_record is not None)
            future = arm_client.call_async(Trigger.Request())
            until(future.done)
            assert future.result().success
            until(lambda: node.bridge.controller.state == 'READY')
        expected = [T200ThrustMap(16).map_force(value).pwm_us for value in values]
        start = last_publish = time.monotonic()
        while time.monotonic() - start < .3:
            if time.monotonic() - last_publish >= .02:
                for publisher, value in zip(publishers, values):
                    publisher.publish(Float64(data=value))
                last_publish = time.monotonic()
            pump()
        assert expected in captured, node.bridge.status()
        assert node.bridge.controller.state == 'RUNNING'
        if servo_stale:
            status = node.bridge.status()['vehicle']
            assert status['configuration']['ignore_servo_stale'] is True
            assert status['error'] == 0
            assert status['raw_feedback']['decoded']['error'] == 0x40
        if stalled_led:
            assert led_entered.is_set(), 'blocked SPI scenario was not exercised'
        # Keep seven channels fresh while channel 4 expires: complete-vector watchdog.
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and node.bridge.controller.state != 'FAULT':
            if time.monotonic() - last_publish >= .02:
                for index, (publisher, value) in enumerate(zip(publishers, values)):
                    if index != 3:
                        publisher.publish(Float64(data=value))
                last_publish = time.monotonic()
            pump()
        assert node.bridge.controller.state == 'FAULT'
        until(lambda: not model['arm'] and model['stop'] and model['pwm'] == [1500] * 8)
        assert node.bridge.arm()[0] is False, 'fault must not auto-rearm'
    finally:
        led_release.set()
        if node is not None:
            node.destroy_node()
        if probe is not None:
            probe.destroy_node()
        executor.shutdown()
        context.shutdown()
        if peer is not None:
            peer.shutdown()
        if node is not None and servo_stale:
            import json
            records = [json.loads(line) for line in node.bridge.log.path.read_text().splitlines()]
            assert any(record.get('id') == 0x71 and
                       record.get('decoded', {}).get('error', 0) & 0x40 for record in records)
