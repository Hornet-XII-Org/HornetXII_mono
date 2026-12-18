#!/usr/bin/env python3
"""Publish partial ENU odometry from pressure and a calibrated magnetometer.

Test version: ignore input frame IDs. Sensor axes are remapped to base_link
forward/left/up with imu_axes and mag_axes (default: already aligned).
Pressure is assumed at the body origin. Only z and yaw are measured.
Configure parameters at startup.

Without the IMU (use_imu: false, the default) the AUV is assumed level and yaw
is the raw magnetic heading. With use_imu: true, a complementary filter
estimates roll/pitch from the raw IMU and the magnetic field is
tilt-compensated. Yaw then depends on use_gyro_yaw and use_mag_yaw:

  gyro + mag (both true, default): the gyro yaw rate is integrated and the
      magnetic heading pulls it back with time constant
      imu_yaw_time_constant_sec.
  gyro only (use_mag_yaw: false): yaw is the integrated gyro, relative to
      the first magnetic heading; the magnetometer never corrects it, so
      thruster interference cannot get in, but gyro bias drifts unbounded.
      The gyro bias is measured during the first imu_gyro_bias_sec of
      stillness and subtracted.
  mag only (use_gyro_yaw: false): tilt-compensated magnetic heading.

Without a magnetometer (use_mag: false; needs use_imu and use_gyro_yaw) the
node publishes on every depth sample. Yaw is the integrated gyro starting at
world_yaw_offset_rad (default 0), so it is relative to the heading at
startup; use_mag_yaw is ignored. A stale IMU holds yaw; an untrusted one
(tilt beyond imu_max_tilt_rad) holds it too, with an error logged.

If the IMU goes stale, yaw is kept and slowly follows the (level) magnetic
heading until the IMU returns, so there is no jump either way. An IMU reading
more than imu_max_tilt_rad of tilt is treated as mounted wrong: it is not
trusted and yaw is the raw magnetic heading, with an error logged.
Roll and pitch are only used internally; they are not published.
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
# Gyro bias estimation: the IMU counts as still while every gyro axis is below
# this rate and |a| is within this fraction of gravity. A measured bias above
# MAX_GYRO_BIAS_RADPS is rejected as motion rather than bias.
STILL_GYRO_RADPS = 0.05
STILL_ACCEL_FRACTION = 0.03
MAX_GYRO_BIAS_RADPS = 0.035
AXIS_INDEX = {'x': 0, 'y': 1, 'z': 2}


def parse_axes(spec):
    """Parse an axis map like 'x,-y,-z' into ((index, sign), ...) per base axis.

    Entry i names the sensor axis, with sign, that becomes base_link axis i
    (forward, left, up). Only proper rotations are accepted: a sensor cannot
    be mirrored.
    """
    tokens = [t.strip().lower() for t in str(spec).split(',')]
    if len(tokens) != 3:
        raise ValueError(f'axis map {spec!r} needs three entries, e.g. "x,y,z"')
    axes = []
    for token in tokens:
        sign = -1.0 if token.startswith('-') else 1.0
        name = token.lstrip('+-')
        if name not in AXIS_INDEX:
            raise ValueError(f'axis map {spec!r}: unknown axis {token!r}')
        axes.append((AXIS_INDEX[name], sign))
    if sorted(index for index, _ in axes) != [0, 1, 2]:
        raise ValueError(f'axis map {spec!r} must use each of x, y, z once')
    m = [[0.0] * 3 for _ in range(3)]
    for row, (index, sign) in enumerate(axes):
        m[row][index] = sign
    det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
           - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
           + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    if det < 0:
        raise ValueError(f'axis map {spec!r} is a mirror image, not a rotation')
    return tuple(axes)


def remap(axes, vector):
    return tuple(sign * vector[index] for index, sign in axes)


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
    constant yaw_time_constant_sec, or only records the time when blending
    is off. Yaw starts at the first measured heading and is kept across IMU
    gaps (counted in self.gaps); only non-finite values drop it.

    Gyro bias: with gyro_bias_sec > 0, the first gyro_bias_sec of
    continuous stillness is averaged into self.gyro_bias, which is then
    subtracted from every sample.

    hold_yaw: while True, samples still update roll/pitch but not yaw.
    """

    def __init__(self, time_constant_sec, gravity, max_gap_sec,
                 yaw_time_constant_sec=2.0, gyro_bias_sec=0.0):
        self.time_constant_sec = time_constant_sec
        self.yaw_time_constant_sec = yaw_time_constant_sec
        self.gravity = gravity
        self.max_gap_sec = max_gap_sec
        self.gyro_bias_sec = gyro_bias_sec
        self.gyro_bias = (0.0, 0.0, 0.0)
        self.bias_ready = gyro_bias_sec <= 0.0
        self.bias_rejected = None  # the too-large bias, if one was rejected
        self.gaps = 0
        self.hold_yaw = False
        self._restart_bias_window()
        self.reset()
        self.reset_yaw()

    def reset(self):
        """Forget roll/pitch (yaw is kept; see reset_yaw)."""
        self.roll = self.pitch = self.stamp = None

    def reset_yaw(self):
        self.yaw = self.yaw_stamp = None

    def _restart_bias_window(self):
        self._bias_start = None
        self._bias_sum = [0.0, 0.0, 0.0]
        self._bias_n = 0

    def _update_bias(self, stamp, norm, gyro):
        if self.bias_ready:
            return
        still = (max(abs(g) for g in gyro) < STILL_GYRO_RADPS and
                 abs(norm - self.gravity) <= STILL_ACCEL_FRACTION * self.gravity)
        if not still:
            self._restart_bias_window()
            return
        if self._bias_start is None:
            self._bias_start = stamp
        for i in range(3):
            self._bias_sum[i] += gyro[i]
        self._bias_n += 1
        if stamp - self._bias_start >= self.gyro_bias_sec:
            bias = tuple(v / self._bias_n for v in self._bias_sum)
            if max(abs(b) for b in bias) <= MAX_GYRO_BIAS_RADPS:
                self.gyro_bias = bias
            else:
                self.bias_rejected = bias
            self.bias_ready = True

    def correct_yaw(self, stamp, measured_yaw, blend=True):
        """Blend a measured heading (stamp in seconds) and return fused yaw.

        The first heading initializes yaw. With blend=False later headings
        are ignored, but the time is still recorded so that blending can
        resume later without a jump.
        """
        if not (math.isfinite(stamp) and math.isfinite(measured_yaw)):
            return self.yaw
        if self.yaw is None:
            self.yaw, self.yaw_stamp = wrap_angle(measured_yaw), stamp
            return self.yaw
        dt = stamp - self.yaw_stamp
        if dt <= 0.0:
            return self.yaw  # duplicate or out of order
        if blend:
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
            self._restart_bias_window()
            if not accel_ok:
                self.reset()
                return False
            if dt is not None:
                self.gaps += 1  # rotation during the gap is missed
            self.roll, self.pitch = accel_tilt(*accel)
            self.stamp = stamp
            return True

        self._update_bias(stamp, norm, gyro)
        # ZYX Euler-angle rates from body rates; yaw does not enter.
        p, q, r = (g - b for g, b in zip(gyro, self.gyro_bias))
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
            self.reset_yaw()
            return False
        if yaw is not None and not self.hold_yaw:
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
            'use_mag_yaw': True,
            'use_mag': True,
            'imu_gyro_bias_sec': 2.0,
            'imu_max_tilt_rad': math.radians(45.0),
            'imu_axes': 'x,y,z',
            'mag_axes': 'x,y,z',
        }
        self.cfg = {
            name: self.declare_parameter(name, value).value
            for name, value in defaults.items()
        }
        cfg = self.cfg
        self.imu_axes = parse_axes(cfg['imu_axes'])
        self.mag_axes = parse_axes(cfg['mag_axes'])
        if cfg['use_imu'] and not (cfg['use_gyro_yaw'] or cfg['use_mag_yaw']):
            raise ValueError(
                'use_gyro_yaw and use_mag_yaw are both false: no yaw source')
        if not cfg['use_mag'] and not (cfg['use_imu'] and cfg['use_gyro_yaw']):
            raise ValueError(
                'use_mag: false needs use_imu and use_gyro_yaw: the gyro is '
                'then the only yaw source')
        if not cfg['use_imu'] and not cfg['use_mag_yaw']:
            self.get_logger().warning(
                'use_mag_yaw: false needs the IMU; without it (use_imu: false) '
                'yaw is the magnetic heading anyway.')
        self.publisher = self.create_publisher(Odometry, cfg['odom_topic'], 10)
        self.pressure_sub = message_filters.Subscriber(
            self, FluidPressure, cfg['pressure_topic'],
            qos_profile=qos_profile_sensor_data)
        if not cfg['use_mag']:
            # No magnetometer: publish on each depth sample (or exact
            # depth/surface pair); yaw comes from the gyro alone.
            if cfg['surface_pressure_topic']:
                self.surface_pressure_sub = message_filters.Subscriber(
                    self, FluidPressure, cfg['surface_pressure_topic'],
                    qos_profile=qos_profile_sensor_data)
                self.pressure_synchronizer = message_filters.TimeSynchronizer(
                    [self.pressure_sub, self.surface_pressure_sub],
                    queue_size=cfg['sync_queue_size'])
                self.pressure_synchronizer.registerCallback(
                    lambda pressure, surface: self.sensor_callback(
                        None, pressure, surface))
            else:
                self.pressure_sub.registerCallback(
                    lambda pressure: self.sensor_callback(None, pressure))
        else:
            self._subscribe_with_mag()
        self._setup_imu()

    def _subscribe_with_mag(self):
        cfg = self.cfg
        self.mag_sub = message_filters.Subscriber(
            self, MagneticField, cfg['mag_topic'],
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

    def _setup_imu(self):
        cfg = self.cfg
        # The IMU stays out of the synchronizer: it runs much faster than the
        # other sensors, and losing it must not stop the output.
        self.tilt = None
        if cfg['use_imu']:
            self.tilt = AttitudeFilter(
                cfg['imu_tilt_time_constant_sec'], cfg['gravity'],
                cfg['imu_timeout_sec'], cfg['imu_yaw_time_constant_sec'],
                cfg['imu_gyro_bias_sec'] if cfg['use_gyro_yaw'] else 0.0)
            self._bias_logged = self.tilt.bias_ready
            self._gaps_logged = 0
            self.imu_sub = self.create_subscription(
                Imu, cfg['imu_topic'], self.imu_callback,
                qos_profile_sensor_data)
        if not cfg['use_mag']:
            mode = ('gyro-only yaw without a magnetometer (use_mag: false), '
                    f"starting at {cfg['world_yaw_offset_rad']:g} rad; keep the "
                    f"AUV still for {cfg['imu_gyro_bias_sec']:g} s to measure "
                    'gyro bias')
        elif not cfg['use_imu']:
            mode = 'magnetic yaw, assuming a level AUV (use_imu: false)'
        elif not cfg['use_gyro_yaw']:
            mode = 'tilt-compensated magnetic yaw'
        elif cfg['use_mag_yaw']:
            mode = 'gyro yaw corrected by the magnetometer'
        else:
            mode = ('gyro-only yaw (use_mag_yaw: false); keep the AUV still '
                    f"for {cfg['imu_gyro_bias_sec']:g} s to measure gyro bias")
        self.get_logger().info(
            f"Publishing z/yaw on {cfg['odom_topic']}; {mode}; "
            f"imu_axes={cfg['imu_axes']} mag_axes={cfg['mag_axes']}.")

    def imu_callback(self, msg):
        if (msg.linear_acceleration_covariance[0] < 0.0
                or msg.angular_velocity_covariance[0] < 0.0):
            return
        a, w = msg.linear_acceleration, msg.angular_velocity
        tilt = self.tilt
        tilt.update(stamp_to_sec(msg.header.stamp),
                    remap(self.imu_axes, (a.x, a.y, a.z)),
                    remap(self.imu_axes, (w.x, w.y, w.z)))
        if tilt.bias_ready and not self._bias_logged:
            self._bias_logged = True
            if tilt.bias_rejected is not None:
                self.get_logger().error(
                    'Gyro bias {} rad/s is implausibly large (was the AUV '
                    'moving?); not subtracting it.'.format(
                        ', '.join(f'{b:+.4f}' for b in tilt.bias_rejected)))
            else:
                self.get_logger().info(
                    'Gyro bias measured: {} rad/s.'.format(
                        ', '.join(f'{b:+.5f}' for b in tilt.gyro_bias)))
        if tilt.gaps != self._gaps_logged:
            self._gaps_logged = tilt.gaps
            self.get_logger().warning(
                f"IMU gap over {self.cfg['imu_timeout_sec']:g} s "
                f'({tilt.gaps} so far): rotation during it is missed.',
                throttle_duration_sec=5.0)

    def imu_state(self, stamp):
        """Return (state, roll, pitch) for the IMU at stamp.

        state is 'off' (use_imu false), 'stale' (no fresh estimate),
        'untrusted' (fresh, but tilted beyond imu_max_tilt_rad, so mounted
        wrong or upside down) or 'ok'.
        """
        tilt = self.tilt
        if tilt is None:
            return 'off', None, None
        if tilt.stamp is None or abs(
                stamp_to_sec(stamp) - tilt.stamp) > self.cfg['imu_timeout_sec']:
            self.get_logger().warning(
                'No fresh IMU data; yaw ' + (
                    'follows the magnetometer' if self.cfg['use_mag']
                    else 'is held') + ' until it returns.',
                throttle_duration_sec=5.0)
            return 'stale', None, None
        limit = self.cfg['imu_max_tilt_rad']
        if abs(tilt.roll) > limit or abs(tilt.pitch) > limit:
            self.get_logger().error(
                f'IMU reads roll {math.degrees(tilt.roll):.0f} deg, pitch '
                f'{math.degrees(tilt.pitch):.0f} deg: board mounted differently '
                'from base_link? Check imu_axes. Not using the IMU; yaw is ' + (
                    'the raw magnetic heading.' if self.cfg['use_mag']
                    else 'held.'), throttle_duration_sec=5.0)
            return 'untrusted', None, None
        return 'ok', tilt.roll, tilt.pitch

    def pressure_pair_callback(self, pressure, surface_pressure):
        self.pressure_pair_filter.signalMessage(SimpleNamespace(
            header=pressure.header, measurement=pressure,
            reference=surface_pressure))

    def paired_sensor_callback(self, mag, pair):
        self.sensor_callback(mag, pair.measurement, pair.reference)

    def sensor_callback(self, mag, pressure, surface_pressure=None):
        """Publish z and yaw; mag is None without a magnetometer."""
        cfg = self.cfg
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
        z = pressure_to_z(
            pressure.fluid_pressure, surface_pressure_pa,
            cfg['water_density'], cfg['gravity'], cfg['surface_z_m'])
        if mag is None:
            yaw = self.gyro_only_yaw(pressure.header.stamp)
        else:
            yaw = self.magnetic_and_gyro_yaw(mag, pressure.header.stamp)
            if yaw is None:
                return
        self.publish(pressure.header.stamp, z, yaw)

    def gyro_only_yaw(self, stamp):
        """Yaw without a magnetometer: integrated gyro from the start heading."""
        state, _, _ = self.imu_state(stamp)
        # Nothing to fall back on: hold yaw rather than integrate a gyro whose
        # axes look wrong.
        self.tilt.hold_yaw = state == 'untrusted'
        return self.tilt.correct_yaw(
            stamp_to_sec(stamp), self.cfg['world_yaw_offset_rad'], blend=False)

    def magnetic_and_gyro_yaw(self, mag, stamp):
        """Yaw from the magnetometer, fused with the gyro when configured."""
        cfg = self.cfg
        field = mag.magnetic_field
        if not all(math.isfinite(value) for value in (field.x, field.y, field.z)):
            return None
        fx, fy, fz = remap(self.mag_axes, (field.x, field.y, field.z))
        bx, by = fx, fy
        state, roll, pitch = self.imu_state(stamp)
        if state == 'ok':
            bx, by = tilt_compensate(fx, fy, fz, roll, pitch)
        yaw = magnetic_yaw(
            bx, by, cfg['magnetic_declination_rad'],
            cfg['world_yaw_offset_rad'])
        if self.tilt is not None and cfg['use_gyro_yaw']:
            if state == 'untrusted':
                self.tilt.reset_yaw()  # never integrate a gyro we don't trust
            else:
                # The magnetometer corrects yaw when use_mag_yaw is on, and
                # always while the IMU is stale, so yaw neither jumps nor
                # freezes; the gyro takes over again when the IMU returns.
                yaw = self.tilt.correct_yaw(
                    stamp_to_sec(stamp), yaw,
                    blend=cfg['use_mag_yaw'] or state != 'ok')
        return yaw

    def publish(self, stamp, z, yaw):
        cfg = self.cfg
        odom = Odometry()
        # Depth is measured at this stamp; magnetic data is within sync_slop_sec.
        odom.header.stamp = stamp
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
