"""Optional IMU tilt compensation in bad_localization (use_imu)."""
import math

import pytest
import rclpy
from sensor_msgs.msg import FluidPressure, Imu, MagneticField

from hornet_localization.bad_localization import (
    DepthYawOdometry, AttitudeFilter, accel_tilt, magnetic_yaw, tilt_compensate)

G = 9.80665
# ENU Earth field pointing north and down (tesla), like the northern hemisphere.
WORLD_FIELD = (0.0, 20e-6, -40e-6)


def matrix(yaw, pitch, roll):
    """Body-to-world rotation R = Rz(yaw) Ry(pitch) Rx(roll)."""
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    return ((cy*cp, cy*sp*sr - sy*cr, cy*sp*cr + sy*sr),
            (sy*cp, sy*sp*sr + cy*cr, sy*sp*cr - cy*sr),
            (-sp, cp*sr, cp*cr))


def to_body(vector, yaw, pitch, roll):
    r = matrix(yaw, pitch, roll)
    return tuple(sum(r[row][col] * vector[row] for row in range(3))
                 for col in range(3))


def angle_error(a, b):
    return abs(math.atan2(math.sin(a - b), math.cos(a - b)))


ATTITUDES = [(yaw, pitch, roll)
             for yaw in (-2.5, -0.7, 0.0, 1.2, 3.0)
             for pitch in (-0.4, 0.0, 0.3)
             for roll in (-0.5, 0.0, 0.35)]


def test_tilt_compensate_is_identity_when_level():
    assert tilt_compensate(1.0, 2.0, 3.0, 0.0, 0.0) == pytest.approx((1.0, 2.0))


@pytest.mark.parametrize('yaw,pitch,roll', ATTITUDES)
def test_tilt_compensated_heading_recovers_yaw(yaw, pitch, roll):
    bx, by, bz = to_body(WORLD_FIELD, yaw, pitch, roll)
    hx, hy = tilt_compensate(bx, by, bz, roll, pitch)
    assert angle_error(magnetic_yaw(hx, hy, 0.0, 0.0), yaw) < 1e-9


def test_uncompensated_heading_is_wrong_when_tilted():
    """Guards the premise: the level assumption errs under tilt."""
    bx, by, _ = to_body(WORLD_FIELD, 0.5, 0.2, 0.3)
    assert angle_error(magnetic_yaw(bx, by, 0.0, 0.0), 0.5) > math.radians(5)


@pytest.mark.parametrize('yaw,pitch,roll', ATTITUDES)
def test_accel_tilt_recovers_roll_and_pitch(yaw, pitch, roll):
    accel = to_body((0.0, 0.0, G), yaw, pitch, roll)
    assert accel_tilt(*accel) == pytest.approx((roll, pitch), abs=1e-12)


def make_filter():
    return AttitudeFilter(time_constant_sec=1.0, gravity=G, max_gap_sec=0.2)


def gravity(pitch, roll, scale=1.0):
    return tuple(scale * v for v in to_body((0.0, 0.0, G), 0.0, pitch, roll))


def test_filter_initializes_from_first_accel_sample():
    tilt = make_filter()
    assert tilt.update(10.0, gravity(0.2, -0.1), (0.0, 0.0, 0.0))
    assert (tilt.roll, tilt.pitch) == pytest.approx((-0.1, 0.2))


def test_filter_waits_for_quiet_accel_to_initialize():
    tilt = make_filter()
    assert not tilt.update(10.0, gravity(0.0, 0.0, scale=1.5), (0, 0, 0))
    assert tilt.roll is None and tilt.stamp is None


def test_filter_integrates_gyro_when_accel_is_gated():
    tilt = make_filter()
    tilt.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    # Accelerating hard: |a| is 1.5 g, so only the gyro is trusted.
    for i in range(1, 201):
        assert tilt.update(i * 0.005, gravity(0.0, 0.0, scale=1.5), (0.1, 0, 0))
    assert tilt.roll == pytest.approx(0.1, abs=1e-6)
    assert tilt.pitch == pytest.approx(0.0, abs=1e-9)


def test_filter_converges_to_gravity_with_its_time_constant():
    tilt = make_filter()
    tilt.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    for i in range(1, 201):  # 1 s = one time constant, gyro silent
        tilt.update(i * 0.005, gravity(0.2, 0.0), (0, 0, 0))
    assert tilt.pitch == pytest.approx(0.2 * (1 - math.exp(-1)), rel=0.01)
    for i in range(201, 1201):  # five more time constants
        tilt.update(i * 0.005, gravity(0.2, 0.0), (0, 0, 0))
    assert tilt.pitch == pytest.approx(0.2, abs=1e-3)


def test_filter_drops_out_of_order_and_non_finite_samples():
    tilt = make_filter()
    tilt.update(1.0, gravity(0.1, 0.1), (0, 0, 0))
    before = (tilt.roll, tilt.pitch, tilt.stamp)
    assert not tilt.update(1.0, gravity(0.0, 0.0), (1, 1, 1))
    assert not tilt.update(0.9, gravity(0.0, 0.0), (1, 1, 1))
    assert not tilt.update(1.1, (math.nan, 0.0, G), (0, 0, 0))
    assert not tilt.update(1.1, gravity(0.0, 0.0), (0, math.inf, 0))
    assert (tilt.roll, tilt.pitch, tilt.stamp) == before


def test_filter_reinitializes_after_a_gap():
    tilt = make_filter()
    tilt.update(1.0, gravity(0.0, 0.0), (0, 0, 0))
    assert tilt.update(2.0, gravity(0.3, -0.2), (5, 5, 5))
    assert (tilt.roll, tilt.pitch) == pytest.approx((-0.2, 0.3))


@pytest.fixture
def make_node():
    nodes = []

    def make(**params):
        args = ['--ros-args']
        for name, value in params.items():
            args += ['-p', f'{name}:={value}']
        rclpy.init(args=args)
        node = DepthYawOdometry()
        nodes.append(node)
        messages = []
        node.publisher = type('Capture', (), {'publish': staticmethod(messages.append)})
        return node, messages

    yield make
    for node in nodes:
        node.destroy_node()
    if rclpy.ok():
        rclpy.shutdown()


def stamp(msg, seconds):
    msg.header.stamp.sec = int(seconds)
    msg.header.stamp.nanosec = round((seconds % 1) * 1e9)


def imu_msg(seconds, accel, gyro=(0.0, 0.0, 0.0)):
    msg = Imu()
    stamp(msg, seconds)
    msg.orientation_covariance[0] = -1.0
    (msg.linear_acceleration.x, msg.linear_acceleration.y,
     msg.linear_acceleration.z) = accel
    msg.angular_velocity.x, msg.angular_velocity.y, msg.angular_velocity.z = gyro
    return msg


def sensors(seconds, yaw, pitch, roll):
    mag, pressure = MagneticField(), FluidPressure()
    for msg in (mag, pressure):
        stamp(msg, seconds)
    field = to_body(WORLD_FIELD, yaw, pitch, roll)
    mag.magnetic_field.x, mag.magnetic_field.y, mag.magnetic_field.z = field
    pressure.fluid_pressure = 120000.0
    return mag, pressure


def published_yaw(message):
    q = message.pose.pose.orientation
    return 2.0 * math.atan2(q.z, q.w)


def test_imu_is_off_by_default(make_node):
    node, messages = make_node()
    assert node.cfg['use_imu'] is False
    assert node.tilt is None and not hasattr(node, 'imu_sub')
    mag, pressure = sensors(12.0, 0.5, 0.2, 0.3)
    node.sensor_callback(mag, pressure)
    bx, by = mag.magnetic_field.x, mag.magnetic_field.y
    assert published_yaw(messages[0]) == pytest.approx(magnetic_yaw(bx, by, 0, 0))


def test_imu_subscription_follows_parameters(make_node):
    node, _ = make_node(use_imu='true', imu_topic='/custom/imu')
    assert node.imu_sub.topic_name == '/custom/imu'


@pytest.mark.parametrize('yaw,pitch,roll', [(0.5, 0.2, 0.3), (-2.0, -0.3, 0.4)])
def test_fresh_imu_tilt_compensates_published_yaw(make_node, yaw, pitch, roll):
    node, messages = make_node(use_imu='true')
    node.imu_callback(imu_msg(11.95, gravity(pitch, roll)))
    mag, pressure = sensors(12.0, yaw, pitch, roll)
    node.mag_sub.signalMessage(mag)
    node.pressure_sub.signalMessage(pressure)
    assert len(messages) == 1
    assert angle_error(published_yaw(messages[0]), yaw) < 1e-9
    # Only yaw changes: roll/pitch stay unobserved, covariances unchanged.
    q = messages[0].pose.pose.orientation
    assert q.x == 0.0 and q.y == 0.0
    assert messages[0].pose.covariance[21] == 1.0e6
    assert messages[0].pose.covariance[28] == 1.0e6


@pytest.mark.parametrize('imu_time', [None, 11.0, 13.0])
def test_missing_or_stale_imu_falls_back_to_level(make_node, imu_time):
    node, messages = make_node(use_imu='true')
    if imu_time is not None:
        node.imu_callback(imu_msg(imu_time, gravity(0.2, 0.3)))
    mag, pressure = sensors(12.0, 0.5, 0.2, 0.3)
    node.sensor_callback(mag, pressure)
    assert len(messages) == 1
    bx, by = mag.magnetic_field.x, mag.magnetic_field.y
    assert published_yaw(messages[0]) == pytest.approx(magnetic_yaw(bx, by, 0, 0))


@pytest.mark.parametrize('field', ['linear_acceleration', 'angular_velocity'])
def test_imu_without_accel_or_gyro_is_ignored(make_node, field):
    node, _ = make_node(use_imu='true')
    msg = imu_msg(12.0, gravity(0.2, 0.3))
    getattr(msg, field + '_covariance')[0] = -1.0
    node.imu_callback(msg)
    assert node.tilt.stamp is None


# --- Gyro-fused yaw (use_gyro_yaw) ---

def make_attitude(yaw_tau=2.0):
    return AttitudeFilter(time_constant_sec=1.0, gravity=G, max_gap_sec=0.2,
                          yaw_time_constant_sec=yaw_tau)


def test_yaw_starts_at_first_measured_heading():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    assert att.yaw is None
    assert att.correct_yaw(0.0, 1.0) == pytest.approx(1.0)


def test_yaw_integrates_gyro_rate_between_corrections():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, 0.0)
    for i in range(1, 201):  # 1 s at 200 Hz, 0.5 rad/s counter-clockwise
        att.update(i * 0.005, gravity(0.0, 0.0), (0, 0, 0.5))
    assert att.yaw == pytest.approx(0.5, abs=1e-9)


def test_yaw_rate_accounts_for_tilt():
    """Rolled 90 deg is out of range for an AUV; 30 deg roll checks the formula."""
    roll = math.radians(30)
    att = make_attitude()
    att.update(0.0, gravity(0.0, roll), (0, 0, 0))
    att.correct_yaw(0.0, 0.0)
    # A pure world-frame yaw rate w appears in body axes as (0, w sin r, w cos r).
    w = 0.4
    for i in range(1, 201):
        att.update(i * 0.005, gravity(0.0, roll),
                   (0, w * math.sin(roll), w * math.cos(roll)))
    assert att.yaw == pytest.approx(0.4, abs=1e-6)
    assert att.roll == pytest.approx(roll, abs=1e-6)


def test_yaw_converges_to_heading_with_its_time_constant():
    att = make_attitude(yaw_tau=2.0)
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, 0.0)
    for i in range(1, 101):  # 2 s of 50 Hz headings, gyro silent
        att.correct_yaw(i * 0.02, 0.3)
    assert att.yaw == pytest.approx(0.3 * (1 - math.exp(-1)), rel=0.01)


def test_yaw_correction_takes_the_short_way_across_pi():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, math.pi - 0.05)
    for i in range(1, 501):
        att.correct_yaw(i * 0.02, -math.pi + 0.05)
    assert angle_error(att.yaw, -math.pi + 0.05) < 1e-3


def test_gyro_bias_leaves_small_bounded_yaw_error():
    """Steady error from a constant gyro bias is about bias * time constant."""
    bias = math.radians(0.1)
    att = make_attitude(yaw_tau=2.0)
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, 0.0)
    for i in range(1, 6001):  # 30 s at 200 Hz, mag at 50 Hz
        att.update(i * 0.005, gravity(0.0, 0.0), (0, 0, bias))
        if i % 4 == 0:
            att.correct_yaw(i * 0.005, 0.0)
    assert att.yaw == pytest.approx(bias * 2.0, rel=0.05)


def test_imu_gap_drops_fused_yaw():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, 1.0)
    att.update(1.0, gravity(0.0, 0.0), (0, 0, 0))  # 1 s gap > max_gap_sec
    assert att.yaw is None
    assert att.correct_yaw(1.0, -0.5) == pytest.approx(-0.5)


def test_out_of_order_heading_is_ignored():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(1.0, 0.0)
    assert att.correct_yaw(0.5, 1.0) == 0.0
    assert att.correct_yaw(1.0, 1.0) == 0.0


def run_turn(node, rate, mag_noise_std=0.0, seconds=4.0, seed=0):
    """Rotate in place at `rate` rad/s: IMU at 200 Hz, mag/depth at 50 Hz."""
    import random
    rng = random.Random(seed)
    errors, raw_errors = [], []
    for i in range(int(seconds * 200) + 1):
        t = 100.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, 0.0), (0.0, 0.0, rate)))
        if i % 4 == 0:
            true_yaw = math.atan2(math.sin(rate * (t - 100.0)),
                                  math.cos(rate * (t - 100.0)))
            measured = true_yaw + rng.gauss(0.0, mag_noise_std)
            mag, pressure = sensors(t, measured, 0.0, 0.0)
            node.sensor_callback(mag, pressure)
            errors.append(angle_error(published_yaw(node._last), true_yaw))
            raw_errors.append(angle_error(measured, true_yaw))
    return errors, raw_errors


@pytest.fixture
def fused_node(make_node):
    def make(**params):
        node, messages = make_node(use_imu='true', **params)
        node.publisher = type('Capture', (), {'publish': staticmethod(
            lambda m: (messages.append(m), setattr(node, '_last', m)))})
        return node, messages
    return make


def test_gyro_yaw_is_on_by_default(fused_node):
    node, _ = fused_node()
    assert node.cfg['use_gyro_yaw'] is True


def test_fused_yaw_follows_a_turn_and_rejects_mag_noise(fused_node):
    node, _ = fused_node()
    noise = math.radians(5.0)
    errors, raw_errors = run_turn(node, rate=0.8, mag_noise_std=noise)
    rms = lambda xs: math.sqrt(sum(x * x for x in xs) / len(xs))  # noqa: E731
    settled = errors[50:]  # after the first second
    assert rms(settled) < rms(raw_errors[50:]) / 3
    assert max(settled) < math.radians(5.0)


def test_disabling_gyro_yaw_publishes_raw_magnetic_heading(fused_node):
    node, _ = fused_node(use_gyro_yaw='false')
    errors, raw_errors = run_turn(node, rate=0.8,
                                  mag_noise_std=math.radians(5.0), seconds=0.5)
    assert errors == pytest.approx(raw_errors, abs=1e-9)


def test_stale_imu_falls_back_to_mag_and_restarts_fused_yaw(fused_node):
    node, _ = fused_node()
    node.imu_callback(imu_msg(10.0, gravity(0.0, 0.0)))
    node.sensor_callback(*sensors(10.0, 0.0, 0.0, 0.0))
    assert node.tilt.yaw == pytest.approx(0.0, abs=1e-9)
    node.sensor_callback(*sensors(11.0, 1.0, 0.0, 0.0))  # IMU 1 s old
    assert published_yaw(node._last) == pytest.approx(1.0)
    assert node.tilt.yaw is None
