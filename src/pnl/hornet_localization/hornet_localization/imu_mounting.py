"""Convert a rigidly mounted IMU's readings to the robot reference point.

Vectors use ROS axes and SI units. Quaternions use x, y, z, w order.
The mounting must be fixed relative to base_link. Gravity remains included.
"""

import math


def _rotate_vector(quaternion_xyzw, vector):
    """Rotate ``vector`` by a unit quaternion in x, y, z, w order."""
    x, y, z, w = quaternion_xyzw
    vx, vy, vz = vector

    # v' = v + w * t + (q_xyz cross t), where t = 2 * (q_xyz cross v).
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)

    return (
        vx + w * tx + y * tz - z * ty,
        vy + w * ty + z * tx - x * tz,
        vz + w * tz + x * ty - y * tx,
    )


def unit_quaternion(q):
    """Normalize a finite quaternion, rejecting an unusable rotation."""
    if len(q) != 4 or not all(math.isfinite(v) for v in q):
        raise ValueError('Invalid mounting or orientation quaternion')
    norm = math.hypot(*q)
    if norm < 1e-6:
        raise ValueError('Quaternion has no usable direction')
    return tuple(v / norm for v in q)


def multiply(a, b):
    """Compose rotations: R(result) = R(a) R(b)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw*bx + ax*bw + ay*bz - az*by,
            aw*by - ax*bz + ay*bw + az*bx,
            aw*bz + ax*by - ay*bx + az*bw,
            aw*bw - ax*bx - ay*by - az*bz)


def cross(a, b):
    """Return the three-dimensional cross product."""
    return (a[1]*b[2] - a[2]*b[1],
            a[2]*b[0] - a[0]*b[2],
            a[0]*b[1] - a[1]*b[0])


class ImuMountingCompensator:
    """Apply a fixed mounting rotation and rigid-body acceleration correction.

    r is the vector from the base origin to the IMU, expressed in base axes.
    a_base = R_base_imu a_imu - alpha x r - omega x (omega x r).
    alpha is a backward difference of timestamped, base-axis gyro readings.
    An offset IMU needs two consecutive samples before any result is returned.
    A gap/large clock jump or changed mounting restarts this history.
    """

    def __init__(self, max_dt_sec=0.5):
        self.max_dt_sec = max_dt_sec
        self._previous = None
        self._mounting = None

    def update(self, timestamp, acceleration, angular_velocity,
               orientation_map_from_imu, translation_base_from_imu,
               rotation_base_from_imu):
        """Return (acceleration_base, gyro_base, orientation_map_from_base).

        Return None while seeding history or for non-increasing timestamps.
        Reject invalid inputs with ValueError without changing history.
        """
        vectors = (acceleration, angular_velocity, translation_base_from_imu)
        if (not math.isfinite(timestamp)
                or any(len(v) != 3 for v in vectors)
                or not all(math.isfinite(x) for v in vectors for x in v)):
            raise ValueError('Non-finite or malformed IMU/mounting data')
        q = unit_quaternion(rotation_base_from_imu)
        orientation = unit_quaternion(orientation_map_from_imu)
        r = tuple(translation_base_from_imu)
        mounting = (*r, *q)
        changed = (self._mounting is None or any(
            abs(a-b) > 1e-12 for a, b in zip(mounting, self._mounting)))
        previous = None if changed else self._previous
        gyro = _rotate_vector(q, angular_velocity)
        accel = _rotate_vector(q, acceleration)
        inverse_mount = (-q[0], -q[1], -q[2], q[3])
        base_orientation = unit_quaternion(multiply(orientation, inverse_mount))
        offset = any(abs(v) > 1e-12 for v in r)
        dt = None if previous is None else timestamp-previous[0]

        if dt is not None and -self.max_dt_sec <= dt <= 0.0:
            return None
        seed = previous is None or abs(dt) > self.max_dt_sec
        if offset and not seed:
            alpha = tuple((a-b)/dt for a, b in zip(gyro, previous[1]))
            tangential = cross(alpha, r)
            centripetal = cross(gyro, cross(gyro, r))
            accel = tuple(a-t-c for a, t, c in zip(
                accel, tangential, centripetal))
        if not all(math.isfinite(x) for x in (*accel, *gyro, *base_orientation)):
            raise ValueError('Mounting correction overflowed')
        self._previous = (timestamp, gyro)
        self._mounting = mounting
        if offset and seed:
            return None
        return accel, gyro, base_orientation
