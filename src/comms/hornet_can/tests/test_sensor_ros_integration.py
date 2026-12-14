"""Real ROS publishers and in-memory CAN only. Never opens a physical CAN bus."""
import importlib.util
import json
import struct
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(importlib.util.find_spec('rclpy') is None,
                                reason='requires real ROS 2 rclpy/messages')


@pytest.fixture
def pipeline(tmp_path):
    import can
    import rclpy
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.parameter import Parameter
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import FluidPressure, Imu, MagneticField
    from std_msgs.msg import String
    from hornet_can import sensor_ros

    assert hasattr(sensor_ros, 'create_node'), 'sensor-only ROS node factory missing'
    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    channel = 'sensor-ros-' + uuid4().hex
    node = listener = peer = None
    try:
        # Even a TX-enabled config cannot enable commands in the sensor-only node.
        cfg = tmp_path / 'tx.yaml'
        cfg.write_text('enable_tx: true\nprotocol_confirmed: true\nheartbeat_layout_confirmed: true\n')
        overrides = {'interface': 'virtual', 'channel': channel,
                     'config_file': str(cfg), 'log_directory': str(tmp_path),
                     'imu_frame_id': 'test_imu', 'mag_frame_id': 'test_mag',
                     'pressure_frame_id': 'test_pressure'}
        node = sensor_ros.create_node(context=context, parameter_overrides=[
            Parameter(name, value=value) for name, value in overrides.items()])
        listener = Node('sensor_probe_' + uuid4().hex[:8], context=context)
        executor.add_node(node)
        executor.add_node(listener)
        received = {key: [] for key in ('imu', 'mag', 'pressure', 'surface', 'metadata', 'status')}
        subscriptions = []
        for key, kind, topic in [
                ('imu', Imu, '/sensors/imu'),
                ('mag', MagneticField, '/sensors/magnetic_field'),
                ('pressure', FluidPressure, '/sensors/depth'),
                ('surface', FluidPressure, '/sensors/depth/surface_pressure'),
                ('metadata', String, '/sensors/can'),
                ('status', String, '/comms/can/status')]:
            subscriptions.append(listener.create_subscription(
                kind, topic, received[key].append, qos_profile_sensor_data))
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)

        def spin_until(predicate, timeout=5.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.01)
                if predicate():
                    return
            assert predicate(), 'ROS pipeline timed out'

        def send(aid, data, **flags):
            options = dict(arbitration_id=aid, data=data, is_extended_id=False)
            options.update(flags)
            peer.send(can.Message(**options))

        # Discovery before injecting the single CAN sample avoids dropped first publications.
        spin_until(lambda: all(pub.get_subscription_count() > 0 for pub in (
            node.imu_pub, node.mag_pub, node.pressure_pub, node.surface_pub, node.scalar_pub)))
        yield node, listener, peer, received, spin_until, send, executor
    finally:
        if node is not None:
            node.destroy_node()
        if listener is not None:
            listener.destroy_node()
        executor.shutdown()
        context.shutdown()
        if peer is not None:
            assert peer.recv(timeout=0) is None, 'sensor receiver transmitted a CAN frame'
            peer.shutdown()


def test_real_ros_sensor_pipeline_and_zero_can_tx(pipeline):
    node, listener, peer, got, spin_until, send, executor = pipeline
    assert not list(node.subscriptions)
    assert not any('/comms/' in service.srv_name for service in node.services)
    assert not node.bridge.safety.permitted
    assert not node.bridge.config['enable_tx']
    assert node.bridge.config['sensor_protocol_confirmed']
    send(0x20, struct.pack('<HHI', 11113, 10132, 123456))
    send(0x23, struct.pack('<3hH', 400, -800, 1200, 17))
    # Reordered multipart IMU sample.
    send(0x25, struct.pack('<IH', 123456, 17))
    send(0x22, struct.pack('<3hH', 655, 0, -655, 17))
    send(0x21, struct.pack('<3hH', 8192, 0, -8192, 17))
    spin_until(lambda: all(got[k] for k in got))
    pressure, surface, mag, imu = (got[k][0] for k in ('pressure', 'surface', 'mag', 'imu'))
    assert pressure.fluid_pressure == 111130.0
    assert surface.fluid_pressure == 101320.0
    assert pressure.header == surface.header
    assert pressure.header.frame_id == 'test_pressure'
    assert pressure.header.stamp.sec > 0
    assert pressure.variance == surface.variance == 0.0
    assert mag.header.frame_id == 'test_mag'
    assert (mag.magnetic_field.x, mag.magnetic_field.y, mag.magnetic_field.z) == pytest.approx(
        (1e-5, -2e-5, 3e-5))
    assert imu.header.frame_id == 'test_imu'
    assert imu.linear_acceleration.x == pytest.approx(9.80665)
    assert imu.angular_velocity.x == pytest.approx(0.1745329252)
    assert imu.orientation_covariance[0] == -1.0
    decoded = [json.loads(msg.data) for msg in got['metadata']]
    event = next(event for event in decoded if event['id'] == 0x20)
    assert event['decoded']['t_us'] == 123456
    assert event['decoded']['relative_pressure_pa'] == 9810
    assert event['header_time_source'] == 'host_system_receive_approximate'
    assert json.loads(got['status'][-1].data)['tx_permitted'] is False
    assert node.bridge.counters['tx_frames'] == 0
    assert peer.recv(timeout=0) is None
    node.bridge.close()
    records = [json.loads(line) for line in node.bridge.log.path.read_text().splitlines()]
    assert len(records) == 5
    assert {record['id'] for record in records} == {0x20, 0x21, 0x22, 0x23, 0x25}


def test_invalid_sensor_frames_do_not_publish_or_replay_old_values(pipeline):
    node, listener, peer, got, spin_until, send, executor = pipeline
    send(0x20, struct.pack('<HHI', 11113, 65535, 1))
    send(0x20, struct.pack('<HHI', 65535, 10132, 2))
    send(0x20, struct.pack('<HHI', 11113, 0, 3))
    send(0x20, bytes(6))  # legacy depth-in-mm packet
    send(0x23, bytes(8), is_extended_id=True)
    send(0x23, bytes(8), is_remote_frame=True)
    send(0x23, bytes(8), is_fd=True)
    send(0x23, bytes(8), is_error_frame=True)
    send(0x23, bytes(8))  # zero field is unusable for heading
    send(0x21, struct.pack('<3hH', 1, 2, 3, 1))  # incomplete IMU
    send(0x777, b'unknown')
    spin_until(lambda: node.bridge.counters['rx_frames'] == 11)
    assert all(not got[k] for k in ('imu', 'mag', 'pressure', 'surface'))
    send(0x20, struct.pack('<HHI', 10131, 10132, 4))
    send(0x23, struct.pack('<3hH', 400, 800, -1200, 1))
    spin_until(lambda: len(got['pressure']) == len(got['surface']) == len(got['mag']) == 1)
    assert got['pressure'][0].fluid_pressure - got['surface'][0].fluid_pressure == -10.0
    # A fresh sample takes its own baseline; no startup/reference cache on the host.
    send(0x20, struct.pack('<HHI', 11113, 10000, 5))
    spin_until(lambda: len(got['pressure']) == len(got['surface']) == 2)
    assert got['surface'][-1].fluid_pressure == 100000.0
    assert node.bridge.counters['tx_frames'] == 0
    assert peer.recv(timeout=0) is None
