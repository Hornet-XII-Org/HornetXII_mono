"""ROS 2 node running the 12-state Quaternion ESKF on IMU + optical flow (+ optional mag/depth)."""

import math
from typing import Optional
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rclpy.time import Time
from geometry_msgs.msg import PoseWithCovarianceStamped, TransformStamped
from nav_msgs.msg import Odometry
from sensor_msgs.msg import FluidPressure, Imu, MagneticField
from tf2_ros import Buffer, TransformBroadcaster, TransformException, TransformListener

from hornet_localization.ekf_estimator import QuaternionEkfEstimator, quat_to_rot
from hornet_localization.imu_mounting import ImuMountingCompensator


def stamp_to_sec(stamp) -> float:
    return float(stamp.sec) + float(stamp.nanosec) * 1.0e-9


def pressure_to_depth_m(
    fluid_pressure_pa: float,
    surface_pressure_pa: float = 101325.0,
    pa_per_meter: float = 9806.38,
) -> Optional[float]:
    """Convert absolute fluid pressure (Pa) to positive-down depth in metres."""
    if not (
        math.isfinite(fluid_pressure_pa)
        and math.isfinite(surface_pressure_pa)
        and math.isfinite(pa_per_meter)
        and pa_per_meter > 0.0
    ):
        return None
    return (float(fluid_pressure_pa) - float(surface_pressure_pa)) / float(pa_per_meter)


def pressure_variance_to_depth_var_m2(
    pressure_variance_pa2: float,
    depth_noise_std_m: float,
    pa_per_meter: float = 9806.38,
) -> float:
    """Convert FluidPressure variance (Pa^2) to depth variance (m^2) with configured floor."""
    floor_var = float(depth_noise_std_m) ** 2
    if (
        math.isfinite(pressure_variance_pa2)
        and pressure_variance_pa2 > 0.0
        and math.isfinite(pa_per_meter)
        and pa_per_meter > 0.0
    ):
        msg_var = float(pressure_variance_pa2) / (float(pa_per_meter) ** 2)
        return max(floor_var, msg_var)
    return floor_var


def sanitize_flow_covariance(
    cov_body_3x3: np.ndarray,
    q_xyzw: np.ndarray,
    max_flow_var: float,
    unobserved_z_replacement_var: float = 0.04,
) -> Optional[np.ndarray]:
    """Gate optical-flow covariance in World XY and strip unobserved World-Z (~1e6) variance.

    Optical flow estimates horizontal World velocity (vx, vy) with finite 2x2 covariance
    while World vertical velocity vz is unobserved (variance ~1e6). Rotating diag(Sigma_xy, 1e6)
    into Body frame leaks 1e6 * sin^2(tilt) into Body X/Y variance even at tiny tilts (~0.3 deg).
    Rotating back to World via the flow message orientation, gating on true World XY variance,
    replacing World-Z variance with a bounded floor, and rotating back to Body preserves accurate
    measurement uncertainty without spurious tilt rejections.
    """
    q_norm = float(np.linalg.norm(q_xyzw))
    if np.all(np.isfinite(q_xyzw)) and q_norm > 0.5:
        R_flow = quat_to_rot(q_xyzw / q_norm)
        cov_w = R_flow @ cov_body_3x3 @ R_flow.T
        if (
            not np.all(np.isfinite(cov_w[0:2, 0:2]))
            or cov_w[0, 0] > max_flow_var
            or cov_w[1, 1] > max_flow_var
        ):
            return None
        cov_w_clean = np.zeros((3, 3), dtype=float)
        cov_w_clean[0:2, 0:2] = 0.5 * (cov_w[0:2, 0:2] + cov_w[0:2, 0:2].T)
        cov_w_clean[2, 2] = float(unobserved_z_replacement_var)
        cov_2x2 = (R_flow.T @ cov_w_clean @ R_flow)[0:2, 0:2]
    else:
        cov_2x2 = cov_body_3x3[0:2, 0:2]
        if (
            not np.all(np.isfinite(cov_2x2))
            or cov_2x2[0, 0] > max_flow_var
            or cov_2x2[1, 1] > max_flow_var
        ):
            return None
    return 0.5 * (cov_2x2 + cov_2x2.T)


def orientation_covariance_rpy(P: np.ndarray) -> tuple[float, float, float]:
    """Bound attitude covariance published on /bottom/orientation.

    metric_estimator.hpp treats consecutive orientation samples as independent
    errors divided by dt^2. Passing multi-minute open-loop EKF drift (P[6,6] >> 0.05)
    into /bottom/orientation inflates /bottom/flow/odometry covariance above
    max_flow_var (25.0) and permanently locks out optical-flow recovery.
    """
    roll_var = min(max(float(P[6, 6]), 1e-6), 1e-3)
    pitch_var = min(max(float(P[7, 7]), 1e-6), 1e-3)
    yaw_var = min(max(float(P[8, 8]), 1e-6), 1e-4)
    return roll_var, pitch_var, yaw_var


class EkfLocalizationNode(Node):
    def __init__(self) -> None:
        super().__init__('ekf_localization_node')

        self.declare_parameter('imu_topic', '/sensors/imu')
        self.declare_parameter('magnetic_field_topic', '/sensors/magnetic_field')
        self.declare_parameter('depth_topic', '/sensors/depth')
        self.declare_parameter('flow_topic', '/bottom/flow/odometry')
        self.declare_parameter('odometry_topic', '/localization/odometry')
        self.declare_parameter('orientation_topic', '/bottom/orientation')
        self.declare_parameter('publish_bottom_orientation', True)

        self.declare_parameter('use_mag', False)
        self.declare_parameter('mag_yaw_noise_std', 0.08)

        self.declare_parameter('use_depth', False)
        self.declare_parameter('depth_noise_std', 0.05)
        self.declare_parameter('depth_relative_to_start', True)
        self.declare_parameter('surface_pressure_pa', 101325.0)
        self.declare_parameter('pressure_pa_per_meter', 9806.38)

        self.declare_parameter('map_frame', 'map')
        self.declare_parameter('odom_frame', 'odom')
        self.declare_parameter('base_frame', 'base_link')
        self.declare_parameter('accel_noise_std', 0.25)
        self.declare_parameter('gyro_noise_std', 0.015)
        self.declare_parameter('gyro_bias_rw_std', 1e-4)
        self.declare_parameter('gravity_mps2', 9.81)
        self.declare_parameter('hold_vertical_zero', True)
        self.declare_parameter('max_flow_var', 25.0)

        self.map_frame = self.get_parameter('map_frame').value
        self.odom_frame = self.get_parameter('odom_frame').value
        self.base_frame = self.get_parameter('base_frame').value
        self.use_mag = bool(self.get_parameter('use_mag').value)
        self.use_depth = bool(self.get_parameter('use_depth').value)
        self.depth_noise_std = float(self.get_parameter('depth_noise_std').value)
        self.surface_pressure_pa = float(self.get_parameter('surface_pressure_pa').value)
        self.pressure_pa_per_meter = float(self.get_parameter('pressure_pa_per_meter').value)
        self.publish_bottom_orientation = bool(
            self.get_parameter('publish_bottom_orientation').value
        )
        self.max_flow_var = float(self.get_parameter('max_flow_var').value)

        hold_vertical_zero = bool(self.get_parameter('hold_vertical_zero').value)
        if self.use_depth and hold_vertical_zero:
            self.get_logger().warn(
                'use_depth=true overrides hold_vertical_zero=true so p_z and v_z are estimated.'
            )
            hold_vertical_zero = False

        self.ekf = QuaternionEkfEstimator(
            accel_noise_std=float(self.get_parameter('accel_noise_std').value),
            gyro_noise_std=float(self.get_parameter('gyro_noise_std').value),
            gyro_bias_rw_std=float(self.get_parameter('gyro_bias_rw_std').value),
            mag_yaw_noise_std=float(self.get_parameter('mag_yaw_noise_std').value),
            use_mag=self.use_mag,
            depth_noise_std=self.depth_noise_std,
            depth_relative_to_start=bool(
                self.get_parameter('depth_relative_to_start').value
            ),
            gravity_mps2=float(self.get_parameter('gravity_mps2').value),
            hold_vertical_zero=hold_vertical_zero,
        )
        self._last_gyro_corr = np.zeros(3, dtype=float)
        self.tf_buffer = Buffer(node=self)
        self.tf_listener = TransformListener(self.tf_buffer, self)
        self.imu_mounting = ImuMountingCompensator()

        self.odom_pub = self.create_publisher(
            Odometry, self.get_parameter('odometry_topic').value, 10
        )
        self.orient_pub = self.create_publisher(
            PoseWithCovarianceStamped,
            self.get_parameter('orientation_topic').value,
            qos_profile_sensor_data,
        )
        self.tf_broadcaster = TransformBroadcaster(self)

        self.create_subscription(
            Imu,
            self.get_parameter('imu_topic').value,
            self.imu_callback,
            qos_profile_sensor_data,
        )
        self.create_subscription(
            Odometry,
            self.get_parameter('flow_topic').value,
            self.flow_callback,
            10,
        )
        if self.use_mag:
            self.create_subscription(
                MagneticField,
                self.get_parameter('magnetic_field_topic').value,
                self.mag_callback,
                qos_profile_sensor_data,
            )
        if self.use_depth:
            self.create_subscription(
                FluidPressure,
                self.get_parameter('depth_topic').value,
                self.depth_callback,
                qos_profile_sensor_data,
            )
        self.get_logger().info(
            f'Quaternion ESKF ready (use_mag={self.use_mag}, use_depth={self.use_depth}, '
            f'hold_vertical_zero={hold_vertical_zero})'
        )

    def imu_callback(self, msg: Imu) -> None:
        t = stamp_to_sec(msg.header.stamp)
        a = (msg.linear_acceleration.x, msg.linear_acceleration.y, msg.linear_acceleration.z)
        w = (msg.angular_velocity.x, msg.angular_velocity.y, msg.angular_velocity.z)
        if (
            not msg.header.frame_id
            or msg.linear_acceleration_covariance[0] < 0.0
            or msg.angular_velocity_covariance[0] < 0.0
        ):
            self.get_logger().warning(
                'Ignoring IMU without a frame, acceleration or gyro data',
                throttle_duration_sec=5.0,
            )
            return

        if msg.header.frame_id == self.base_frame:
            translation = (0.0, 0.0, 0.0)
            mounting_rotation = (0.0, 0.0, 0.0, 1.0)
        else:
            try:
                mounting = self.tf_buffer.lookup_transform(
                    self.base_frame,
                    msg.header.frame_id,
                    Time.from_msg(msg.header.stamp),
                ).transform
            except TransformException as error:
                self.get_logger().warning(
                    f'Waiting for IMU mounting TF: {error}',
                    throttle_duration_sec=5.0,
                )
                return
            tr, rot = mounting.translation, mounting.rotation
            translation = (tr.x, tr.y, tr.z)
            mounting_rotation = (rot.x, rot.y, rot.z, rot.w)

        try:
            # ESKF uses 6-axis raw IMU only; pass identity orientation to the mounting compensator.
            converted = self.imu_mounting.update(
                t,
                a,
                w,
                (0.0, 0.0, 0.0, 1.0),
                translation,
                mounting_rotation,
            )
        except ValueError as error:
            self.get_logger().warning(
                f'Ignoring invalid IMU mounting sample: {error}',
                throttle_duration_sec=5.0,
            )
            return
        if converted is None:
            return
        a_base, w_base, _ = converted

        if not self.ekf.predict_imu(t, a_base, w_base):
            return
        self._last_gyro_corr = np.array(w_base, dtype=float) - self.ekf.bg
        self._publish_state(msg.header.stamp, self._last_gyro_corr, publish_orientation=True)

    def flow_callback(self, msg: Odometry) -> None:
        t = stamp_to_sec(msg.header.stamp)
        cov_b = np.array([
            [msg.twist.covariance[r * 6 + c] for c in range(3)]
            for r in range(3)
        ], dtype=float)
        ori = msg.pose.pose.orientation
        q_msg = np.array([ori.x, ori.y, ori.z, ori.w], dtype=float)
        cov = sanitize_flow_covariance(cov_b, q_msg, self.max_flow_var)
        if cov is None:
            return
        if self.ekf.update_flow(t, (msg.twist.twist.linear.x, msg.twist.twist.linear.y), cov):
            self._publish_state(msg.header.stamp, self._last_gyro_corr, publish_orientation=False)

    def mag_callback(self, msg: MagneticField) -> None:
        t = stamp_to_sec(msg.header.stamp)
        m = (msg.magnetic_field.x, msg.magnetic_field.y, msg.magnetic_field.z)
        if self.ekf.update_mag(t, m):
            self._publish_state(msg.header.stamp, self._last_gyro_corr, publish_orientation=False)

    def depth_callback(self, msg: FluidPressure) -> None:
        """Fuse sea-pressure depth (sensor_msgs/FluidPressure in Pa)."""
        depth_down_m = pressure_to_depth_m(
            msg.fluid_pressure,
            self.surface_pressure_pa,
            self.pressure_pa_per_meter,
        )
        if depth_down_m is None:
            return
        depth_var_m2 = pressure_variance_to_depth_var_m2(
            msg.variance,
            self.depth_noise_std,
            self.pressure_pa_per_meter,
        )
        t = stamp_to_sec(msg.header.stamp)
        if self.ekf.update_depth(t, depth_down_m, depth_var_m2=depth_var_m2):
            self._publish_state(msg.header.stamp, self._last_gyro_corr, publish_orientation=False)

    def _publish_state(self, stamp, gyro_corr: np.ndarray, publish_orientation: bool) -> None:
        p = self.ekf.p
        q = self.ekf.q
        vb = self.ekf.body_velocity()
        R = quat_to_rot(q)

        odom = Odometry()
        odom.header.stamp = stamp
        odom.header.frame_id = self.odom_frame
        odom.child_frame_id = self.base_frame
        odom.pose.pose.position.x = float(p[0])
        odom.pose.pose.position.y = float(p[1])
        odom.pose.pose.position.z = float(p[2])
        odom.pose.pose.orientation.x = float(q[0])
        odom.pose.pose.orientation.y = float(q[1])
        odom.pose.pose.orientation.z = float(q[2])
        odom.pose.pose.orientation.w = float(q[3])

        for r in range(3):
            for c in range(3):
                odom.pose.covariance[r * 6 + c] = float(self.ekf.P[r, c])
                odom.pose.covariance[(r + 3) * 6 + (c + 3)] = float(self.ekf.P[6 + r, 6 + c])

        odom.twist.twist.linear.x = float(vb[0])
        odom.twist.twist.linear.y = float(vb[1])
        odom.twist.twist.linear.z = float(vb[2])
        odom.twist.twist.angular.x = float(gyro_corr[0])
        odom.twist.twist.angular.y = float(gyro_corr[1])
        odom.twist.twist.angular.z = float(gyro_corr[2])

        cov_v_body = R.T @ self.ekf.P[3:6, 3:6] @ R
        for r in range(3):
            for c in range(3):
                odom.twist.covariance[r * 6 + c] = float(cov_v_body[r, c])
        self.odom_pub.publish(odom)

        tf_msg = TransformStamped()
        tf_msg.header.stamp = stamp
        tf_msg.header.frame_id = self.odom_frame
        tf_msg.child_frame_id = self.base_frame
        tf_msg.transform.translation.x = float(p[0])
        tf_msg.transform.translation.y = float(p[1])
        tf_msg.transform.translation.z = float(p[2])
        tf_msg.transform.rotation.x = float(q[0])
        tf_msg.transform.rotation.y = float(q[1])
        tf_msg.transform.rotation.z = float(q[2])
        tf_msg.transform.rotation.w = float(q[3])
        self.tf_broadcaster.sendTransform(tf_msg)

        if publish_orientation and self.publish_bottom_orientation:
            ori = PoseWithCovarianceStamped()
            ori.header.stamp = stamp
            ori.header.frame_id = self.odom_frame
            ori.pose.pose.orientation.x = float(q[0])
            ori.pose.pose.orientation.y = float(q[1])
            ori.pose.pose.orientation.z = float(q[2])
            ori.pose.pose.orientation.w = float(q[3])
            roll_var, pitch_var, yaw_var = orientation_covariance_rpy(self.ekf.P)
            ori.pose.covariance[21] = roll_var
            ori.pose.covariance[28] = pitch_var
            ori.pose.covariance[35] = yaw_var
            self.orient_pub.publish(ori)


def main(args=None) -> None:
    rclpy.init(args=args)
    node = EkfLocalizationNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
