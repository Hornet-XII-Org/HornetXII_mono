#!/usr/bin/env python3
"""Publish partial ENU odometry from pressure and a calibrated magnetometer.

Test version: ignore input frame IDs and use the readings directly.
Assume magnetic and IMU axes forward/left/up, and pressure at the body origin.
Only z and yaw are measured. Configure parameters at startup.

Without the IMU (use_imu: false, the default) the AUV is assumed level and yaw
is the raw magnetic heading. With use_imu: true, a complementary filter
estimates roll/pitch from the raw IMU and the magnetic field is
tilt-compensated before the heading is taken. With use_gyro_yaw (default true)
the gyro yaw rate is also integrated and the magnetic heading only corrects it
slowly, with time constant imu_yaw_time_constant_sec, so yaw is smooth and
follows fast turns. Roll and pitch are only used internally; they are not
published. If the IMU is silent or stale, the node falls back to the raw
magnetic heading and restarts the fused yaw from it when the IMU returns.
"""

import math
from types import SimpleNamespace

import message_filters
import rclpy
from nav_msgs.msg import Odometry
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import FluidPressure, Imu, MagneticField


UNOBSERVED_VARIANCE = 1.0e6
# Skip the accelerometer correction while |a| differs from gravity by more than
# this fraction: the AUV is accelerating, so a is no longer just gravity.
ACCEL_GATE_FRACTION = 0.1


def pressure_to_z(pressure_pa, surface_pressure_pa, density, gravity,
                  surface_z):
    """ENU height from hydrostatic pressure at the body origin."""
    depth = (pressure_pa - surface_pressure_pa) / (density * gravity)
    return surface_z - depth


def magnetic_yaw(bx, by, declination, world_yaw_offset):
    """ENU yaw from a magnetic field in level FLU body coordinates.

    Declination is positive east of true North. The optional world offset
    rotates ENU headings into a differently aligned output world frame.
    """
    yaw = math.pi / 2 - math.atan2(by, bx) - declination + world_yaw_offset
    return wrap_angle(yaw)


def wrap_angle(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


def tilt_compensate(bx, by, bz, roll, pitch):
    """Rotate a FLU body-frame field into the level (yaw-only) frame.

    Roll and pitch follow the ZYX (yaw-pitch-roll) convention. Returns the
    horizontal components (x, y) for magnetic_yaw().
    """
    sr, cr = math.sin(roll), math.cos(roll)
    sp, cp = math.sin(pitch), math.cos(pitch)
    z_rolled = by * sr + bz * cr
    return bx * cp + z_rolled * sp, by * cr - bz * sr


def accel_tilt(ax, ay, az):
    """Roll and pitch from specific force (reads +g on z when level)."""
    return math.atan2(ay, az), math.atan2(-ax, math.hypot(ay, az))


class AttitudeFilter:
    """Complementary attitude filter for a raw 6-axis IMU and a heading.

    Roll/pitch: the gyro is integrated for short-term motion and the estimate
    is pulled toward the gravity direction with time constant
    time_constant_sec. The accelerometer correction is skipped while |a| is
    far from gravity. The first usable accelerometer sample, or one after a
    gap longer than max_gap_sec, (re)initializes roll/pitch.

    Yaw: the gyro yaw rate is integrated on every IMU sample and
    correct_yaw() pulls it toward a measured (magnetic) heading with time
    constant yaw_time_constant_sec. Yaw starts at the first measured heading
    and is dropped whenever roll/pitch reinitialize.
    """

    def __init__(self, time_constant_sec, gravity, max_gap_sec,
                 yaw_time_constant_sec=2.0):
        self.time_constant_sec = time_constant_sec
        self.yaw_time_constant_sec = yaw_time_constant_sec
        self.gravity = gravity
        self.max_gap_sec = max_gap_sec
        self.reset()

    def reset(self):
        self.roll = self.pitch = self.stamp = None
        self.reset_yaw()

    def reset_yaw(self):
        self.yaw = self.yaw_stamp = None

    def correct_yaw(self, stamp, measured_yaw):
        """Blend a measured heading (stamp in seconds) and return fused yaw."""
        if not (math.isfinite(stamp) and math.isfinite(measured_yaw)):
            return self.yaw
        if self.yaw is None:
            self.yaw, self.yaw_stamp = wrap_angle(measured_yaw), stamp
            return self.yaw
        dt = stamp - self.yaw_stamp
        if dt <= 0.0:
            return self.yaw  # duplicate or out of order
        gain = dt / (self.yaw_time_constant_sec + dt)
        self.yaw = wrap_angle(
            self.yaw + gain * wrap_angle(measured_yaw - self.yaw))
        self.yaw_stamp = stamp
        return self.yaw

    def update(self, stamp, accel, gyro):
        """Feed one sample (stamp in seconds). Return True if it was used."""
        if not all(math.isfinite(v) for v in (stamp, *accel, *gyro)):
            return False
        norm = math.sqrt(sum(a * a for a in accel))
        accel_ok = abs(norm - self.gravity) <= ACCEL_GATE_FRACTION * self.gravity
        dt = None if self.stamp is None else stamp - self.stamp
        if dt is not None and dt <= 0.0:
            return False  # duplicate or out of order
        if dt is None or dt > self.max_gap_sec:
            if not accel_ok:
                self.reset()
                return False
            self.roll, self.pitch = accel_tilt(*accel)
            self.stamp = stamp
            self.reset_yaw()  # the gyro history is broken; restart from mag
            return True

        # ZYX Euler-angle rates from body rates; yaw does not enter.
        p, q, r = gyro
        sr, cr = math.sin(self.roll), math.cos(self.roll)
        tp = math.tan(self.pitch)
        yaw_rate = (q * sr + r * cr) / math.cos(self.pitch)
        roll = self.roll + dt * (p + (q * sr + r * cr) * tp)
        pitch = self.pitch + dt * (q * cr - r * sr)
        if accel_ok:
            gain = dt / (self.time_constant_sec + dt)
            accel_roll, accel_pitch = accel_tilt(*accel)
            roll += gain * wrap_angle(accel_roll - roll)
            pitch += gain * (accel_pitch - pitch)
        yaw = None if self.yaw is None else self.yaw + dt * yaw_rate
        if not all(math.isfinite(v) for v in (
                roll, pitch, 0.0 if yaw is None else yaw)):
            self.reset()
            return False
        if yaw is not None:
            self.yaw = wrap_angle(yaw)
        self.roll = wrap_angle(roll)
        self.pitch = max(-math.pi / 2, min(math.pi / 2, pitch))
        self.stamp = stamp
        return True


def stamp_to_sec(stamp):
    return stamp.sec + stamp.nanosec * 1e-9


class DepthYawOdometry(Node):
    def __init__(self, **node_kwargs):
        super().__init__('depth_yaw_odom', **node_kwargs)
        defaults = {
            'mag_topic': '/sensors/magnetic_field',
            'pressure_topic': '/sensors/depth',
            'odom_topic': '/localization/odometry',
            'odom_frame': 'odom',
            'base_frame': 'base_link',
            'surface_pressure_pa': 95980.0,
            'surface_pressure_topic': '',
            'water_density': 997.0,
            'gravity': 9.80665,
            'surface_z_m': 0.0,
            'magnetic_declination_rad': 0.0,
            'world_yaw_offset_rad': 0.0,
            'z_variance_floor': 0.0004,  # (0.02 m)^2
            'yaw_variance_floor': math.radians(5.0)**2,
            'sync_slop_sec': 0.1,
            'sync_queue_size': 30,
            'use_imu': False,
            'imu_topic': '/sensors/imu',
            'imu_timeout_sec': 0.2,
            'imu_tilt_time_constant_sec': 1.0,
            'use_gyro_yaw': True,
            'imu_yaw_time_constant_sec': 2.0,
        }
        self.cfg = {
            name: self.declare_parameter(name, value).value
            for name, value in defaults.items()
        }
        cfg = self.cfg
        self.publisher = self.create_publisher(Odometry, cfg['odom_topic'], 10)
        self.mag_sub = message_filters.Subscriber(
            self, MagneticField, cfg['mag_topic'],
            qos_profile=qos_profile_sensor_data)
        self.pressure_sub = message_filters.Subscriber(
            self, FluidPressure, cfg['pressure_topic'],
            qos_profile=qos_profile_sensor_data)
        subscribers = [self.mag_sub, self.pressure_sub]
        callback = self.sensor_callback
        if cfg['surface_pressure_topic']:
            self.surface_pressure_sub = message_filters.Subscriber(
                self, FluidPressure, cfg['surface_pressure_topic'],
                qos_profile=qos_profile_sensor_data)
            # Match the two halves of a pressure packet exactly before allowing
            # approximate magnetic matching to consume either half. Otherwise a
            # dropped half can leave the three-way approximate join out of phase.
            self.pressure_pair_filter = message_filters.SimpleFilter()
            self.pressure_synchronizer = message_filters.TimeSynchronizer(
                [self.pressure_sub, self.surface_pressure_sub],
                queue_size=cfg['sync_queue_size'])
            self.pressure_synchronizer.registerCallback(
                self.pressure_pair_callback)
            subscribers = [self.mag_sub, self.pressure_pair_filter]
            callback = self.paired_sensor_callback
        self.synchronizer = message_filters.ApproximateTimeSynchronizer(
            subscribers,
            queue_size=cfg['sync_queue_size'], slop=cfg['sync_slop_sec'])
        self.synchronizer.registerCallback(callback)
        # The IMU stays out of the synchronizer: it runs much faster than the
        # other sensors, and losing it must not stop the output.
        self.tilt = None
        if cfg['use_imu']:
            self.tilt = AttitudeFilter(
                cfg['imu_tilt_time_constant_sec'], cfg['gravity'],
                cfg['imu_timeout_sec'], cfg['imu_yaw_time_constant_sec'])
            self.imu_sub = self.create_subscription(
                Imu, cfg['imu_topic'], self.imu_callback,
                qos_profile_sensor_data)
        self.get_logger().info(
            f"Publishing z/yaw on {cfg['odom_topic']}; ignoring input frame IDs; "
            + ((f"tilt-compensating yaw with IMU on {cfg['imu_topic']}"
                + ('; gyro-fused yaw.' if cfg['use_gyro_yaw']
                   else '; magnetic yaw only.'))
               if cfg['use_imu'] else 'assuming a level AUV (use_imu: false).'))

    def imu_callback(self, msg):
        if (msg.linear_acceleration_covariance[0] < 0.0
                or msg.angular_velocity_covariance[0] < 0.0):
            return
        a, w = msg.linear_acceleration, msg.angular_velocity
        self.tilt.update(
            stamp_to_sec(msg.header.stamp), (a.x, a.y, a.z), (w.x, w.y, w.z))

    def current_tilt(self, stamp):
        """Return (roll, pitch) if the IMU estimate is fresh at stamp, else None."""
        tilt = self.tilt
        if tilt is None:
            return None
        if tilt.stamp is None or abs(
                stamp_to_sec(stamp) - tilt.stamp) > self.cfg['imu_timeout_sec']:
            self.get_logger().warning(
                'No fresh IMU data; assuming a level AUV for yaw.',
                throttle_duration_sec=5.0)
            return None
        return tilt.roll, tilt.pitch

    def pressure_pair_callback(self, pressure, surface_pressure):
        self.pressure_pair_filter.signalMessage(SimpleNamespace(
            header=pressure.header, measurement=pressure,
            reference=surface_pressure))

    def paired_sensor_callback(self, mag, pair):
        self.sensor_callback(mag, pair.measurement, pair.reference)

    def sensor_callback(self, mag, pressure, surface_pressure=None):
        cfg = self.cfg
        field = mag.magnetic_field
        if cfg['surface_pressure_topic'] and (
                surface_pressure is None or
                pressure.header.stamp != surface_pressure.header.stamp):
            return
        surface_pressure_pa = (
            surface_pressure.fluid_pressure if surface_pressure is not None
            else cfg['surface_pressure_pa'])
        if not all(math.isfinite(value) and value > 0.0 for value in (
                pressure.fluid_pressure, surface_pressure_pa)):
            return
        if not all(math.isfinite(value) for value in (field.x, field.y, field.z)):
            return
        z = pressure_to_z(
            pressure.fluid_pressure, surface_pressure_pa,
            cfg['water_density'], cfg['gravity'], cfg['surface_z_m'])
        bx, by = field.x, field.y
        tilt = self.current_tilt(pressure.header.stamp)
        if tilt is not None:
            bx, by = tilt_compensate(field.x, field.y, field.z, *tilt)
        yaw = magnetic_yaw(
            bx, by, cfg['magnetic_declination_rad'],
            cfg['world_yaw_offset_rad'])
        if self.tilt is not None and cfg['use_gyro_yaw']:
            if tilt is None:
                self.tilt.reset_yaw()  # restart from mag when the IMU returns
            else:
                yaw = self.tilt.correct_yaw(
                    stamp_to_sec(pressure.header.stamp), yaw)

        print(f"z: {z}, yaw: {yaw}")

        odom = Odometry()
        # Depth is measured at this stamp; magnetic data is within sync_slop_sec.
        odom.header.stamp = pressure.header.stamp
        odom.header.frame_id = cfg['odom_frame']
        odom.child_frame_id = cfg['base_frame']
        odom.pose.pose.position.z = z
        odom.pose.pose.orientation.z = math.sin(yaw / 2.0)
        odom.pose.pose.orientation.w = math.cos(yaw / 2.0)

        # Odometry cannot omit fields. Zeros elsewhere are unknown placeholders.
        for i in range(6):
            odom.pose.covariance[7*i] = UNOBSERVED_VARIANCE
            odom.twist.covariance[7*i] = UNOBSERVED_VARIANCE
        odom.pose.covariance[14] = cfg['z_variance_floor']
        odom.pose.covariance[35] = cfg['yaw_variance_floor']
        self.publisher.publish(odom)


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = DepthYawOdometry()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()