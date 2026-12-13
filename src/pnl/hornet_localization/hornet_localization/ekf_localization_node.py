"""ROS 2 node running the 15-state Quaternion ESKF on IMU + optical flow (+ optional mag/depth)."""

import math
from typing import Optional
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rclpy.time import Time
from geometry_msgs.msg import PoseWithCovarianceStamped, TransformStamped, TwistStamped
from nav_msgs.msg import Odometry
from sensor_msgs.msg import FluidPressure, Imu, MagneticField
from tf2_ros import Buffer, TransformBroadcaster, TransformException, TransformListener

from hornet_localization.ekf_estimator import QuaternionEkfEstimator, quat_to_rot, quat_mul, rotvec_to_quat
from hornet_localization.imu_mounting import ImuMountingCompensator, unit_quaternion
from hornet_localization.fusion_history import FusionHistory
from hornet_localization.moving_start import MovingStart, rotation_error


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


def camera_attitude(previous, target, gyro, dt, correction_rate):
    """Integrate real rotation immediately, slew only the posterior correction.

    An ESKF injection (including a replay correction) is not camera motion.
    Bound its contribution to frame-to-frame rotation in rad/s. The ESKF,
    odom and TF still use the full posterior.
    """
    predicted = quat_mul(previous, rotvec_to_quat(gyro * dt))
    delta = quat_mul(predicted * np.array([-1., -1., -1., 1.]), target)
    if delta[3] < 0:
        delta = -delta
    length = np.linalg.norm(delta[:3])
    if length < 1e-12:
        return predicted / np.linalg.norm(predicted)
    angle = 2. * math.atan2(length, delta[3])
    step = min(angle * (1. - math.exp(-dt)), correction_rate * dt)
    result = quat_mul(predicted, rotvec_to_quat(delta[:3] * (step / length)))
    return result / np.linalg.norm(result)


class EkfLocalizationNode(Node):
    def __init__(self) -> None:
        super().__init__('ekf_localization_node')

        self.declare_parameter('imu_topic', '/sensors/imu')
        self.declare_parameter('magnetic_field_topic', '/sensors/magnetic_field')
        self.declare_parameter('depth_topic', '/sensors/depth')
        self.declare_parameter('flow_topic', '/bottom/flow/odometry')
        self.declare_parameter('odometry_topic', '/localization/odometry')
        self.declare_parameter('orientation_topic', '/bottom/orientation')
        self.declare_parameter('imu_bias_topic', '/localization/imu_bias')
        self.declare_parameter('publish_bottom_orientation', True)

        self.declare_parameter('use_mag', False)
        self.declare_parameter('mag_yaw_noise_std', 0.025)
        self.declare_parameter('mag_ready_samples', 5)
        self.declare_parameter('mag_gate_deg', 15.0)
        self.declare_parameter('mag_norm_tolerance', 0.2)
        self.declare_parameter('mag_offset_t', [0.0] * 3)
        self.declare_parameter('mag_calibration', np.eye(3).ravel().tolist())
        self.declare_parameter('startup_timeout_sec', 2.0)
        self.declare_parameter('stationary_gyro_radps', 0.035)
        self.declare_parameter('stationary_accel_mps2', 0.5)
        self.declare_parameter('stationary_std_mps2', 0.12)
        self.declare_parameter('replay_horizon_sec', 0.25)
        self.declare_parameter('camera_correction_radps', 0.01)
        self.camera_rate = self.get_parameter('camera_correction_radps').value
        if not math.isfinite(self.camera_rate) or self.camera_rate <= 0:
            raise ValueError('Invalid camera correction rate')
        self._camera_q = None

        self.declare_parameter('use_depth', False)
        self.declare_parameter('depth_noise_std', 0.02)
        self.declare_parameter('depth_relative_to_start', True)
        self.declare_parameter('surface_pressure_pa', 101325.0)
        self.declare_parameter('pressure_pa_per_meter', 9806.38)

        self.declare_parameter('map_frame', 'map')
        self.declare_parameter('odom_frame', 'odom')
        self.declare_parameter('base_frame', 'base_link')
        self.declare_parameter('accel_noise_std', 0.05)
        self.declare_parameter('gyro_noise_std', 0.005)
        self.declare_parameter('gyro_bias_rw_std', 5.0e-5)
        self.declare_parameter('accel_bias_rw_std', 1.0e-4)
        self.declare_parameter('gyro_bias_init_std', math.sqrt(1.5e-4))
        self.declare_parameter('accel_bias_init_std', 0.20)
        self.declare_parameter('gravity_mps2', 9.81)
        self.declare_parameter('hold_vertical_zero', True)
        self.declare_parameter('max_flow_var', 25.0)
        self.declare_parameter('startup_align_samples', 0)
        self.declare_parameter('moving_start', False)
        self.declare_parameter('startup_mag_span_sec', 3.0)
        self.declare_parameter('startup_flow_streak', 6)
        self.declare_parameter('startup_flow_span_sec', 1.0)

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

        moving = self.get_parameter('moving_start').value and self.use_mag
        self.ekf = QuaternionEkfEstimator(
            moving_start=moving,
            accel_noise_std=float(self.get_parameter('accel_noise_std').value),
            gyro_noise_std=float(self.get_parameter('gyro_noise_std').value),
            gyro_bias_rw_std=float(self.get_parameter('gyro_bias_rw_std').value),
            accel_bias_rw_std=float(self.get_parameter('accel_bias_rw_std').value),
            gyro_bias_init_std=float(self.get_parameter('gyro_bias_init_std').value),
            accel_bias_init_std=float(self.get_parameter('accel_bias_init_std').value),
            mag_yaw_noise_std=float(self.get_parameter('mag_yaw_noise_std').value),
            use_mag=self.use_mag,
            mag_ready_samples=int(self.get_parameter('mag_ready_samples').value),
            mag_gate_rad=math.radians(self.get_parameter('mag_gate_deg').value),
            mag_norm_tolerance=self.get_parameter('mag_norm_tolerance').value,
            startup_timeout_sec=self.get_parameter('startup_timeout_sec').value,
            stationary_gyro_radps=self.get_parameter('stationary_gyro_radps').value,
            stationary_accel_mps2=self.get_parameter('stationary_accel_mps2').value,
            stationary_std_mps2=self.get_parameter('stationary_std_mps2').value,
            depth_noise_std=self.depth_noise_std,
            depth_relative_to_start=bool(
                self.get_parameter('depth_relative_to_start').value
            ),
            gravity_mps2=float(self.get_parameter('gravity_mps2').value),
            hold_vertical_zero=hold_vertical_zero,
            startup_align_samples=int(
                self.get_parameter('startup_align_samples').value
            ),
        )
        self.history = FusionHistory(self.ekf, self.get_parameter('replay_horizon_sec').value)
        self.startup = None
        if moving:
            from std_msgs.msg import Bool, Header
            self.startup = MovingStart(self.get_parameter('startup_mag_span_sec').value,
                                       self.get_parameter('startup_flow_streak').value,
                                       self.get_parameter('startup_flow_span_sec').value)
            self.ready_pub = self.create_publisher(Bool, '/localization/ready', 1)
            self.create_subscription(Header, '/bottom/flow/reset', self._tracker_reset, 10)
            self._report_at = -math.inf
        self.mag_offset = np.asarray(self.get_parameter('mag_offset_t').value).reshape(3)
        self.mag_cal = np.asarray(self.get_parameter('mag_calibration').value).reshape(3, 3)
        if (not np.isfinite(self.mag_offset).all() or not np.isfinite(self.mag_cal).all()
                or np.linalg.cond(self.mag_cal) > 1e4):
            raise ValueError('Invalid magnetometer calibration')
        self._clock_ns = None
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
        self.bias_pub = self.create_publisher(
            TwistStamped,
            self.get_parameter('imu_bias_topic').value,
            10,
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
            f'Quaternion ESKF started (use_mag={self.use_mag}, use_depth={self.use_depth}, '
            f'hold_vertical_zero={hold_vertical_zero})'
        )

    def _tracker_reset(self, msg):
        self.startup.last_reset = max(self.startup.last_reset, stamp_to_sec(msg.stamp))

    def destroy_node(self):
        if self.startup:
            self.startup.close()
        return super().destroy_node()

    def _reset_startup(self):
        self._camera_q = None
        if getattr(self, 'startup', None):
            self.startup.reset()
            self._report_at = -math.inf
            from std_msgs.msg import Bool
            self.ready_pub.publish(Bool(data=False))

    def _startup_tick(self, t):
        from std_msgs.msg import Bool
        if self.ekf.startup_status == 'collecting':
            try:
                done = self.startup.poll(self.history)
            except (ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
                self.startup.retry = t+1.
                self.startup.reason = str(exc)
                done = False
            if done:
                self.get_logger().info(
                    f'Localization ready at {t:.3f}s, solve {self.startup.solve_seconds:.3f}s, '
                    f'catch-up {self.startup.catchup_seconds:.3f}s, '
                    f'prefix flow span >= {self.startup.flow_span:.3f}s, '
                    f'position_degraded={self.ekf.position_degraded}, '
                    f'trimmed={self.history.trimmed_during_startup}')
                self._report_at = -math.inf
            elif t >= self._report_at:
                self.get_logger().info(
                    f'Provisional localization: {self.startup.reason}; '
                    f'position_degraded={self.ekf.position_degraded}, '
                    f'trimmed={self.history.trimmed_during_startup}')
        if t >= self._report_at:
            ready = self.ekf.startup_status == 'ready'
            self.ready_pub.publish(Bool(data=ready))
            self._report_at = t+(.1 if ready else 1.)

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

        # A delayed IMU alone is not evidence of a /clock reset.
        now = self.get_clock().now().nanoseconds
        if self._clock_ns is not None and now < self._clock_ns:
            self.history.reset()
            self._reset_startup()
            self.imu_mounting = ImuMountingCompensator()
            self.get_logger().warning('Clock moved backward, restarting localization')
        self._clock_ns = now
        if self.history.times and t <= self.history.times[-1]:
            return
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

        status = self.ekf.startup_status
        resets = self.history.resets
        if not self.history.predict_imu(t, a_base, w_base):
            return
        if self.history.resets != resets:
            self._reset_startup()
            self.get_logger().warning('IMU gap, restarted localization epoch')
        if getattr(self, 'startup', None):
            self._startup_tick(t)
        if status != self.ekf.startup_status and self.ekf.startup_status == 'timed_out':
            self.get_logger().warning('No quiet startup window, continuing without gravity alignment')
        self._publish_state(msg.header.stamp, np.asarray(w_base) - self.ekf.bg,
                            publish_orientation=True)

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
        self.history.enqueue('flow', t, (msg.twist.twist.linear.x, msg.twist.twist.linear.y), cov)

    def mag_callback(self, msg: MagneticField) -> None:
        frame = msg.header.frame_id
        if not frame:
            return
        field = msg.magnetic_field
        m = self.mag_cal @ (np.array([field.x, field.y, field.z]) - self.mag_offset)
        if frame != self.base_frame:
            try:
                rot = self.tf_buffer.lookup_transform(
                    self.base_frame, frame, Time.from_msg(msg.header.stamp)).transform.rotation
                m = quat_to_rot(unit_quaternion((rot.x, rot.y, rot.z, rot.w))) @ m
            except (TransformException, ValueError) as error:
                self.get_logger().warning(f'Invalid magnetic mounting TF {error}',
                                          throttle_duration_sec=5.0)
                return
        # ROS MagneticField uses tesla. Reject gross unit errors even before lock.
        if not 1e-5 <= np.linalg.norm(m) <= 1e-4:
            m = np.zeros(3)  # invalidate the lock on the measurement timeline
        self.history.enqueue('mag', stamp_to_sec(msg.header.stamp), tuple(m))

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
        self.history.enqueue('depth', t, depth_down_m, depth_var_m2)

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
            if self._camera_q is None or len(self.history.times) < 2:
                self._camera_q = q.copy()
            else:
                dt = self.history.times[-1] - self.history.times[-2]
                self._camera_q = camera_attitude(self._camera_q, q, gyro_corr, dt, self.camera_rate)
            ori = PoseWithCovarianceStamped()
            ori.header.stamp = stamp
            ori.header.frame_id = self.odom_frame
            ori.pose.pose.orientation.x = float(self._camera_q[0])
            ori.pose.pose.orientation.y = float(self._camera_q[1])
            ori.pose.pose.orientation.z = float(self._camera_q[2])
            ori.pose.pose.orientation.w = float(self._camera_q[3])
            # PoseWithCovariance uses fixed axes. Include actual camera lag,
            # including delayed replay and the startup handoff, in its second moment.
            rot = quat_to_rot(q)
            lag = rot @ rotation_error(q, self._camera_q)
            attitude = rot @ self.ekf.P[6:9, 6:9] @ rot.T + np.outer(lag, lag)
            for i in range(3):
                for j in range(3):
                    ori.pose.covariance[(3+i)*6+3+j] = float(attitude[i, j])
            self.orient_pub.publish(ori)

        bias_msg = TwistStamped()
        bias_msg.header.stamp = stamp
        bias_msg.header.frame_id = self.base_frame
        bias_msg.twist.angular.x = float(self.ekf.bg[0])
        bias_msg.twist.angular.y = float(self.ekf.bg[1])
        bias_msg.twist.angular.z = float(self.ekf.bg[2])
        bias_msg.twist.linear.x = float(self.ekf.ba[0])
        bias_msg.twist.linear.y = float(self.ekf.ba[1])
        bias_msg.twist.linear.z = float(self.ekf.ba[2])
        self.bias_pub.publish(bias_msg)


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
