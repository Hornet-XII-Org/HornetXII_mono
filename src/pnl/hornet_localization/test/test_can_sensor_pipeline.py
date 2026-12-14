"""Virtual CAN -> real DDS -> POR depth/yaw; never opens a hardware bus.

This integration belongs to localization, not to the reusable CAN bridge. It
requires both packages in the ROS environment; ordinary pure test runs may skip.
"""
import importlib.util
import struct
import time
from uuid import uuid4

import pytest


def test_virtual_can_through_real_dds_to_por_odometry(tmp_path, monkeypatch):
    can = pytest.importorskip('can', reason='requires optional python-can')
    rclpy = pytest.importorskip('rclpy', reason='requires real ROS 2')
    if importlib.util.find_spec('hornet_can') is None:
        pytest.skip('requires the sensor-only hornet_can package')
    sensor_ros = pytest.importorskip(
        'hornet_can.sensor_ros', reason='requires the sensor-only CAN bridge')
    from hornet_can.runtime import Bridge
    from hornet_can.safety import Safety
    from hornet_localization.bad_localization import DepthYawOdometry
    from nav_msgs.msg import Odometry
    from rclpy.context import Context
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.parameter import Parameter
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import FluidPressure

    forbidden_calls = []

    def forbidden(name):
        def reject(*args, **kwargs):
            forbidden_calls.append(name)
            raise AssertionError('sensor-only pipeline attempted ' + name)
        return reject

    # Install before construction: catch startup, steady-state and shutdown TX
    # or actuator command attempts, even if the runtime catches the exception.
    monkeypatch.setattr(Bridge, '_send', forbidden('CAN transmit'))
    monkeypatch.setattr(Safety, 'arm', forbidden('arm'))
    monkeypatch.setattr(Safety, 'update', forbidden('actuator command'))

    context = Context()
    rclpy.init(context=context)
    executor = SingleThreadedExecutor(context=context)
    channel = 'por-sensor-pipeline-' + uuid4().hex
    receiver = localizer = listener = peer = None
    try:
        # A caller's TX-enabled config must not defeat the receive-only factory.
        config = tmp_path / 'tx.yaml'
        config.write_text('enable_tx: true\nprotocol_confirmed: true\nheartbeat_layout_confirmed: true\n')
        receiver = sensor_ros.create_node(context=context, parameter_overrides=[
            Parameter(name, value=value) for name, value in {
                'interface': 'virtual', 'channel': channel,
                'config_file': str(config), 'log_directory': str(tmp_path),
            }.items()])
        localizer = DepthYawOdometry(context=context, parameter_overrides=[
            Parameter('mag_topic', value='/sensors/magnetic_field'),
            Parameter('pressure_topic', value='/sensors/depth'),
            Parameter('surface_pressure_topic', value='/sensors/depth/surface_pressure'),
        ])
        listener = Node('por_sensor_probe_' + uuid4().hex[:8], context=context)
        odometry, pressure, surface = [], [], []
        subscriptions = [
            listener.create_subscription(
                Odometry, '/localization/odometry', odometry.append, 10),
            listener.create_subscription(
                FluidPressure, '/sensors/depth', pressure.append,
                qos_profile_sensor_data),
            listener.create_subscription(
                FluidPressure, '/sensors/depth/surface_pressure', surface.append,
                qos_profile_sensor_data),
        ]
        for node in (receiver, localizer, listener):
            executor.add_node(node)
        peer = can.Bus(interface='virtual', channel=channel, ignore_config=True)

        def spin_until(predicate, timeout=5.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.01)
                if predicate():
                    return
            assert predicate(), 'virtual CAN / DDS / localization pipeline timed out'

        def send(arbitration_id, data):
            peer.send(can.Message(arbitration_id=arbitration_id, data=data,
                                  is_extended_id=False))

        assert not list(receiver.subscriptions)
        assert not any('/comms/' in service.srv_name for service in receiver.services)
        assert not receiver.bridge.safety.permitted
        assert receiver.bridge.config['enable_tx'] is False
        # Await discovery on every path before sending a single sample.
        spin_until(lambda: receiver.mag_pub.get_subscription_count() >= 1
                   and receiver.pressure_pub.get_subscription_count() >= 2
                   and receiver.surface_pub.get_subscription_count() >= 2
                   and localizer.publisher.get_subscription_count() >= 1)
        for count, (baseline, relative_pa) in enumerate(
                [(10132, 9810.0), (10000, 11130.0)], start=1):
            send(0x20, struct.pack('<HHI', 11113, baseline, 123455 + count))
            send(0x23, struct.pack('<3hH', 400, -800, 1200, count))
            spin_until(lambda: len(odometry) >= count
                       and len(pressure) >= count and len(surface) >= count)
            assert len(odometry) == len(pressure) == len(surface) == count
            assert pressure[-1].fluid_pressure == 111130.0
            assert surface[-1].fluid_pressure == baseline * 10.0
            assert pressure[-1].header == surface[-1].header
            assert odometry[-1].header.stamp == pressure[-1].header.stamp
            assert odometry[-1].pose.pose.position.z == pytest.approx(
                -relative_pa / (1000 * 9.80665))
            assert receiver.bridge.counters['tx_frames'] == 0
            assert receiver.bridge.safety.state == 'DISARMED'
            assert forbidden_calls == []
            assert peer.recv(timeout=0) is None
    finally:
        try:
            for node in (localizer, listener, receiver):
                if node is not None:
                    executor.remove_node(node)
                    node.destroy_node()
            executor.shutdown()
            context.shutdown()
        finally:
            if peer is not None:
                try:
                    assert peer.recv(timeout=0) is None, 'receiver transmitted on shutdown'
                finally:
                    peer.shutdown()
            assert forbidden_calls == [], forbidden_calls
