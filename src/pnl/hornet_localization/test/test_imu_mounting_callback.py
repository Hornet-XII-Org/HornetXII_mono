"""Exercise the real ESKF IMU callback with stub ROS interfaces, without a ROS runtime."""
import importlib
import math
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hornet_localization.imu_mounting import ImuMountingCompensator


class MissingTransform(Exception):
    pass


def module(name, **attrs):
    result = ModuleType(name)
    result.__dict__.update(attrs)
    return result


def pressure_message(t=1, sec_ns=0, pressure_pa=101325.0, variance_pa2=0.0):
    return NS(
        header=NS(stamp=NS(sec=t, nanosec=sec_ns)),
        fluid_pressure=pressure_pa,
        variance=variance_pa2,
    )


def vector(x=0, y=0, z=0):
    return NS(x=x, y=y, z=z)


def mounting(x=0, y=0, z=0, q=(0, 0, 0, 1)):
    return NS(transform=NS(translation=vector(x, y, z),
                          rotation=NS(x=q[0], y=q[1], z=q[2], w=q[3])))


def message(t=1, frame='imu_link', a=(0, 0, 9.8), w=(0, 0, 0),
            q=(0, 0, 0, 0)):
    return NS(header=NS(frame_id=frame, stamp=NS(sec=t, nanosec=0)),
              linear_acceleration=vector(*a), angular_velocity=vector(*w),
              orientation=NS(x=q[0], y=q[1], z=q[2], w=q[3]),
              orientation_covariance=[-1.0] + [0.0] * 8,
              linear_acceleration_covariance=[0.0] * 9,
              angular_velocity_covariance=[0.0] * 9)


class FakeNode:
    parameter_overrides = {}

    def __init__(self, name):
        self.parameters = dict(self.parameter_overrides)

    def declare_parameter(self, name, default):
        self.parameters.setdefault(name, default)

    def get_parameter(self, name):
        return NS(value=self.parameters[name])

    def create_subscription(self, *args):
        return Mock()

    def create_publisher(self, *args):
        return Mock()

    def get_clock(self):
        return NS(now=lambda: NS(nanoseconds=100))

    def get_logger(self):
        return Mock()


class CallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        modules = {
            'rclpy': module('rclpy'),
            'rclpy.node': module('rclpy.node', Node=FakeNode),
            'rclpy.qos': module('rclpy.qos', qos_profile_sensor_data=object()),
            'rclpy.time': module('rclpy.time', Time=NS(
                from_msg=lambda stamp: (stamp.sec, stamp.nanosec))),
            'geometry_msgs': module('geometry_msgs'),
            'geometry_msgs.msg': module(
                'geometry_msgs.msg',
                PoseWithCovarianceStamped=object,
                TransformStamped=object,
                TwistStamped=object,
            ),
            'sensor_msgs': module('sensor_msgs'),
            'sensor_msgs.msg': module(
                'sensor_msgs.msg',
                FluidPressure=object,
                Imu=object,
                MagneticField=object,
            ),
            'nav_msgs': module('nav_msgs'),
            'nav_msgs.msg': module('nav_msgs.msg', Odometry=object),
            'tf2_ros': module('tf2_ros',
                              Buffer=lambda *a, **kw: Mock(),
                              TransformListener=lambda *a, **kw: Mock(),
                              TransformBroadcaster=lambda *a, **kw: Mock(),
                              TransformException=MissingTransform),
        }
        # Restore sys.modules afterwards so these stubs cannot affect other tests.
        name = 'hornet_localization.ekf_localization_node'
        with patch.dict(sys.modules, modules):
            sys.modules.pop(name, None)
            cls.node_module = importlib.import_module(name)

    def setUp(self):
        self.node = object.__new__(self.node_module.EkfLocalizationNode)
        self.node.base_frame = 'base_link'
        self.node.tf_buffer = NS(lookup_transform=Mock(return_value=mounting()))
        self.node.imu_mounting = ImuMountingCompensator()
        self.node.surface_pressure_pa = 101325.0
        self.node.pressure_pa_per_meter = 9806.38
        self.node.depth_noise_std = 0.05
        self.node.history = NS(times=[], resets=0, enqueue=Mock(),
                               predict_imu=Mock(return_value=True))
        self.node.ekf = NS(bg=np.zeros(3), startup_status='ready')
        self.node._clock_ns = None
        self.node.get_logger = Mock(return_value=Mock())
        self.node._publish_state = Mock()

    def test_constructor_passes_configured_gravity_to_estimator(self):
        with patch.object(
            FakeNode,
            'parameter_overrides',
            {'gravity_mps2': 9.8, 'hold_vertical_zero': False},
        ):
            node = self.node_module.EkfLocalizationNode()
        self.assertEqual(node.ekf._g[2], 9.8)
        for t in (0.0, 0.1):
            node.ekf.predict_imu(t, (0.0, 0.0, 9.8), (0.0, 0.0, 0.0))
        np.testing.assert_allclose(node.ekf.v, (0.0, 0.0, 0.0), atol=1e-12)

    def test_constructor_retains_default_gravity(self):
        with patch.object(FakeNode, 'parameter_overrides', {'hold_vertical_zero': False}):
            node = self.node_module.EkfLocalizationNode()
        self.assertEqual(node.ekf._g[2], 9.81)
        for t in (0.0, 0.1):
            node.ekf.predict_imu(t, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))
        np.testing.assert_allclose(node.ekf.v, (0.0, 0.0, 0.0), atol=1e-12)

    def test_lookup_uses_message_frame_and_acquisition_time(self):
        self.node.imu_callback(message(frame='another_imu'))
        self.node.tf_buffer.lookup_transform.assert_called_once_with(
            'base_link', 'another_imu', (1, 0))
        self.node.history.predict_imu.assert_called_once()

    def test_missing_tf_does_not_integrate(self):
        self.node.tf_buffer.lookup_transform.side_effect = MissingTransform('missing')
        self.node.imu_callback(message())
        self.node.history.predict_imu.assert_not_called()
        self.node._publish_state.assert_not_called()

    def test_base_frame_input_does_not_need_lookup(self):
        self.node.imu_callback(message(frame='base_link'))
        self.node.tf_buffer.lookup_transform.assert_not_called()
        self.node.history.predict_imu.assert_called_once()

    def test_empty_frame_does_not_integrate(self):
        self.node.imu_callback(message(frame=''))
        self.node.history.predict_imu.assert_not_called()

    def test_missing_accelerometer_or_gyro_does_not_integrate(self):
        for field in ('linear_acceleration_covariance', 'angular_velocity_covariance'):
            msg = message()
            getattr(msg, field)[0] = -1
            self.node.imu_callback(msg)
        self.node.history.predict_imu.assert_not_called()

    def test_invalid_mount_does_not_integrate(self):
        self.node.tf_buffer.lookup_transform.return_value = mounting(q=(0, 0, 0, 0))
        self.node.imu_callback(message())
        self.node.history.predict_imu.assert_not_called()

    def test_rotated_readings_reach_estimator_with_unset_imu_orientation(self):
        s = math.sqrt(0.5)
        q = (s, 0, 0, s)
        self.node.tf_buffer.lookup_transform.return_value = mounting(q=q)
        # Raw 6-axis IMU msgs often carry (0, 0, 0, 0) in orientation.
        self.node.imu_callback(message(a=(0, 9.8, 0), w=(0, 1, 0), q=(0, 0, 0, 0)))
        _, acceleration, gyro = self.node.history.predict_imu.call_args.args
        for a, b in zip(acceleration, (0, 0, 9.8)):
            self.assertAlmostEqual(a, b)
        for a, b in zip(gyro, (0, 0, 1)):
            self.assertAlmostEqual(a, b)
        published_gyro = self.node._publish_state.call_args.args[1]
        for a, b in zip(published_gyro, (0, 0, 1)):
            self.assertAlmostEqual(a, b)

    def test_offset_first_sample_is_skipped_then_corrected(self):
        self.node.tf_buffer.lookup_transform.return_value = mounting(x=1)
        self.node.imu_callback(message(a=(-4, 0, 9.8), w=(0, 0, 2)))
        self.node.history.predict_imu.assert_not_called()
        msg = message(a=(-4, 0, 9.8), w=(0, 0, 2))
        msg.header.stamp.nanosec = 100000000
        self.node.imu_callback(msg)
        self.node.history.predict_imu.assert_called_once_with(
            1.1, (0.0, 0.0, 9.8), (0.0, 0.0, 2.0))

    def test_depth_callback_converts_fluid_pressure_and_respects_variance(self):
        # Hornet-like small variance (20 Pa std) clamps to depth_noise_std^2 = 0.0025
        self.node.depth_callback(
            pressure_message(t=2, sec_ns=500000000, pressure_pa=101325.0 + 9806.38 * 1.5, variance_pa2=400.0)
        )
        sensor, t_call, depth_call, variance = self.node.history.enqueue.call_args.args
        self.assertEqual(sensor, 'depth')
        self.assertAlmostEqual(t_call, 2.5)
        self.assertAlmostEqual(depth_call, 1.5)
        self.assertAlmostEqual(variance, 0.0025)
        self.node._publish_state.assert_not_called()

    def test_mag_uses_sensor_calibration_before_timestamped_tf(self):
        node = self.node_module.EkfLocalizationNode()
        node.mag_offset = np.array([1.e-5, 0, 0])
        node.mag_cal = np.diag([2., 1., 1.])
        node.tf_buffer.lookup_transform.return_value = mounting(q=(0, 0, 1, 1))
        msg = message(frame='mag_link')
        msg.magnetic_field = vector(3.e-5, 0., 0.)
        node.mag_callback(msg)
        node.tf_buffer.lookup_transform.assert_called_once_with('base_link', 'mag_link', (1, 0))
        np.testing.assert_allclose(node.history.events[0][0], [0, 4.e-5, 0], atol=1e-15)
        node.tf_buffer.lookup_transform.side_effect = MissingTransform('missing')
        msg.header.stamp.sec = 2
        node.mag_callback(msg)
        self.assertEqual(len(node.history.events), 1)

    def test_clock_rewind_resets_history_and_mount(self):
        node = self.node_module.EkfLocalizationNode()
        node._publish_state = Mock()
        node.imu_callback(message(t=10, frame='base_link'))
        node._clock_ns = 200
        node.imu_callback(message(t=1, frame='base_link'))
        self.assertEqual(node.history.times, [1.0])
        self.assertEqual(node.history.resets, 1)

    def test_depth_callback_ignores_non_finite_fluid_pressure(self):
        self.node.depth_callback(pressure_message(t=2, pressure_pa=float('nan')))
        self.node.history.enqueue.assert_not_called()
        self.node._publish_state.assert_not_called()


if __name__ == '__main__':
    unittest.main()
