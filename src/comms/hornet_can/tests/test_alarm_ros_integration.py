"""ROS alarm wiring uses fake LEDs and virtual CAN, never physical SPI or CAN."""
import importlib.util
import struct
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(importlib.util.find_spec('rclpy') is None, reason='requires ROS 2')


def test_service_led_heartbeat_health_fault_and_clean_shutdown(tmp_path):
    import can
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.parameter import Parameter
    from hornet_can.alarms import SpiLed
    from hornet_can.sensor_ros import create_node

    class Pixels:
        def __init__(self):
            self.colors = []
            self.closed = False

        def fill(self, color):
            self.colors.append(color)

        def show(self):
            pass

        def deinit(self):
            self.closed = True

    pixels = Pixels()
    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    node = peer = None
    try:
        channel = 'led-health-' + uuid4().hex
        node = create_node(context=context, led_factory=lambda **kw: SpiLed(pixels=pixels),
                           parameter_overrides=[Parameter(name, value=value) for name, value in {
                               'interface': 'virtual', 'channel': channel,
                               'log_directory': str(tmp_path), 'led_enabled': True}.items()])
        assert node.led.ready.wait(timeout=1.)
        executor.add_node(node)
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)

        def wait_color(color, *, fresh=False):
            start = len(pixels.colors)
            deadline = time.monotonic() + 1.4
            next_input = 0.
            while time.monotonic() < deadline:
                if fresh and time.monotonic() >= next_input:
                    for aid, data in ((0x001, struct.pack('<HI', 12000, 1)),
                                      (0x050, struct.pack('<HhHh', 12800, 0, 12800, 0))):
                        peer.send(can.Message(arbitration_id=aid, data=data, is_extended_id=False))
                    next_input = time.monotonic() + .1
                executor.spin_once(timeout_sec=.005)
                if color in pixels.colors[start:]:
                    return
            pytest.fail(f'LED never showed {color}; got {pixels.colors[start:]}')

        wait_color((64, 32, 0))  # Alive, but no alarm telemetry yet.
        wait_color((0, 64, 0), fresh=True)
        wait_color((0, 0, 0), fresh=True)
        wait_color((0, 64, 0), fresh=True)
        node.bridge.io_fault = True
        # Alarm values remain fresh: the I/O fault itself must suppress green.
        wait_color((64, 32, 0))
        assert node.bridge.counters['tx_frames'] == 0
        assert peer.recv(timeout=0) is None
    finally:
        if node is not None:
            node.destroy_node()
        executor.shutdown()
        context.shutdown()
        if peer is not None:
            peer.shutdown()
    assert pixels.closed and pixels.colors[-1] == (0, 0, 0)


def test_vehicle_bridge_led_is_green_only_while_stopped_feedback_is_healthy(tmp_path):
    import can
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.parameter import Parameter
    from hornet_can.alarms import SpiLed
    from hornet_can.vehicle_ros import create_node

    class Pixels:
        def __init__(self):
            self.colors = []
            self.closed = False

        def fill(self, color):
            self.colors.append(color)

        def show(self):
            pass

        def deinit(self):
            self.closed = True

    pixels = Pixels()
    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    node = peer = None
    try:
        channel = 'vehicle-led-health-' + uuid4().hex
        node = create_node(context=context, led_factory=lambda **kw: SpiLed(pixels=pixels),
                           parameter_overrides=[Parameter(name, value=value) for name, value in {
                               'interface': 'virtual', 'channel': channel,
                               'log_directory': str(tmp_path), 'enable_tx': True,
                               'protocol_confirmed': True, 'mapping_confirmed': True,
                               'thruster_voltage_v': 16.0, 'led_enabled': True}.items()])
        assert node.led.ready.wait(timeout=1.)
        executor.add_node(node)
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)
        last_feedback = last_sensors = 0.

        def pump(send_sensors=False):
            nonlocal last_feedback, last_sensors
            executor.spin_once(timeout_sec=.005)
            while (message := peer.recv(timeout=0)) is not None:
                if message.arbitration_id == 0x12:
                    seq = struct.unpack_from('<H', message.data)[0]
                    assert struct.unpack('<3HBB', message.data)[1:] == (1500, 1500, 0, 9)
                    now = time.monotonic()
                    if now - last_feedback >= .1:
                        peer.send(can.Message(arbitration_id=0x71, is_extended_id=False,
                                  data=struct.pack('<BBHHBB', 2, 36, 1, seq, 0, 0)))
                        last_feedback = now
            if send_sensors and time.monotonic() - last_sensors >= .1:
                for aid, data in ((0x001, struct.pack('<HI', 12000, 1)),
                                  (0x050, struct.pack('<HhHh', 12800, 0, 12800, 0))):
                    peer.send(can.Message(arbitration_id=aid, data=data, is_extended_id=False))
                last_sensors = time.monotonic()

        def wait_for(predicate):
            deadline = time.monotonic() + 2.
            while time.monotonic() < deadline:
                pump(send_sensors=True)
                if predicate():
                    return
            pytest.fail(f'LED condition not reached; got {pixels.colors[-20:]}')

        wait_for(lambda: (0, 64, 0) in pixels.colors)
        assert node.bridge.controller.state == 'STOPPED'
        node.bridge.stop()
        wait_for(lambda: (64, 32, 0) in pixels.colors[pixels.colors.index((0, 64, 0)):])
    finally:
        if node is not None:
            node.destroy_node()
        executor.shutdown()
        context.shutdown()
        if peer is not None:
            peer.shutdown()
    assert pixels.closed and pixels.colors[-1] == (0, 0, 0)


@pytest.mark.parametrize('led_fails', [False, True, 'constructor_empty', 'write_empty'])
def test_alarm_inputs_drive_optional_led_without_can_transmission(tmp_path, led_fails):
    import can
    import json
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.parameter import Parameter
    from std_msgs.msg import String
    from hornet_can.sensor_ros import create_node

    drivers = []

    class FakeLed:
        def __init__(self, pixel_count=30):
            self.colors = []
            self.closed = False
            assert pixel_count == 30
            drivers.append(self)
            if led_fails == 'constructor_empty':
                raise RuntimeError()

        def set_color(self, color):
            if led_fails == 'write_empty':
                raise RuntimeError()
            if led_fails:
                raise RuntimeError('fake SPI unavailable')
            self.colors.append(color)

        def close(self):
            self.closed = True

    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    node = peer = None
    try:
        channel = 'alarm-' + uuid4().hex
        node = create_node(context=context, led_factory=FakeLed, parameter_overrides=[
            Parameter(name, value=value) for name, value in {
                'interface': 'virtual', 'channel': channel, 'log_directory': str(tmp_path),
                'led_enabled': True,
            }.items()])
        assert node.led.ready.wait(timeout=1.0)
        assert len(drivers) == 1, 'enabled LED adapter was not constructed'
        statuses = []
        subscription = node.create_subscription(
            String, '/comms/can/status', lambda msg: statuses.append(json.loads(msg.data)), 1)
        executor.add_node(node)
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)
        for aid, data in [(0x001, struct.pack('<HI', 10302, 123)),
                          (0x050, struct.pack('<HhHh', 67, 0, 13185, 381))]:
            peer.send(can.Message(arbitration_id=aid, data=data, is_extended_id=False))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=.01)
            state = node.alarms.status(time.monotonic())
            if led_fails and node.led_error and statuses and statuses[-1]['led']['error']:
                break
            if not led_fails and (64, 0, 0) in drivers[0].colors and (0, 0, 64) in drivers[0].colors:
                break
        assert node.bridge.counters['rx_frames'] == 2
        assert node.bridge.counters['tx_frames'] == 0
        assert peer.recv(timeout=0) is None
        if led_fails:
            expected = 'RuntimeError' if isinstance(led_fails, str) else 'SPI unavailable'
            assert expected in node.led_error
            assert expected in statuses[-1]['led']['error']
            assert not node.bridge.io_fault
        else:
            assert state['leak_alarm'] is True and state['battery_alarm'] is True
            assert (64, 0, 0) in drivers[0].colors
            assert (0, 0, 64) in drivers[0].colors
    finally:
        if node is not None:
            node.destroy_node()
        executor.shutdown()
        context.shutdown()
        if peer is not None:
            assert peer.recv(timeout=0) is None
            peer.shutdown()
    assert drivers[0].closed == (led_fails != 'constructor_empty')


@pytest.mark.parametrize('stage', ['constructor', 'cleanup'])
def test_stalled_led_does_not_block_ros_receive_or_shutdown(tmp_path, stage):
    from threading import Event
    import can
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.parameter import Parameter
    from hornet_can.sensor_ros import create_node

    entered, release, finished = Event(), Event(), Event()

    class BlockingLed:
        def __init__(self, pixel_count):
            if stage == 'constructor':
                entered.set()
                release.wait(timeout=5)

        def set_color(self, color):
            pass

        def close(self):
            if stage == 'cleanup':
                entered.set()
                release.wait(timeout=5)
            finished.set()

    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    node = peer = None
    try:
        channel = 'alarm-stall-' + uuid4().hex
        node = create_node(context=context, led_factory=BlockingLed, parameter_overrides=[
            Parameter(name, value=value) for name, value in {
                'interface': 'virtual', 'channel': channel, 'log_directory': str(tmp_path),
                'led_enabled': True,
            }.items()])
        if stage == 'constructor':
            assert entered.wait(timeout=1)
            assert not node.led.ready.is_set()
        else:
            assert node.led.ready.wait(timeout=1)
        executor.add_node(node)
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)
        peer.send(can.Message(arbitration_id=0x001, data=struct.pack('<HI', 10302, 1),
                              is_extended_id=False))
        deadline = time.monotonic() + 1
        while not node.bridge.counters['rx_frames'] and time.monotonic() < deadline:
            executor.spin_once(timeout_sec=.01)
        assert node.bridge.counters['rx_frames'] == 1
        assert node.bridge.counters['tx_frames'] == 0
        assert not node.bridge.io_fault
        started = time.monotonic()
        node.update_led()
        node.destroy_node()
        node = None
        assert time.monotonic() - started < .5
        assert entered.wait(timeout=1)
        assert peer.recv(timeout=0) is None
    finally:
        release.set()
        if node is not None:
            node.destroy_node()
        executor.shutdown()
        context.shutdown()
        if peer is not None:
            peer.shutdown()
    assert finished.wait(timeout=1)
