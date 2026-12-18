"""Optional IMU tilt compensation in bad_localization (use_imu)."""
import math

import pytest
import rclpy
from sensor_msgs.msg import FluidPressure, Imu, MagneticField

from hornet_localization.bad_localization import (
    AttitudeFilter, DepthYawOdometry, accel_tilt, magnetic_yaw, parse_axes, remap,
    tilt_compensate)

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


def test_imu_gap_keeps_yaw_and_counts_the_gap():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, 1.0)
    att.update(1.0, gravity(0.0, 0.0), (0, 0, 0))  # 1 s gap > max_gap_sec
    assert att.yaw == pytest.approx(1.0)
    assert att.gaps == 1
    assert att.roll == pytest.approx(0.0, abs=1e-12)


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


# --- Smooth fallback, gyro-only yaw, gyro bias, tilt check, axis maps ---

def test_blend_off_holds_yaw_then_resumes_without_a_jump():
    att = make_attitude()
    att.correct_yaw(0.0, 0.0)
    for i in range(1, 501):  # 10 s of a very different heading, ignored
        assert att.correct_yaw(i * 0.02, 1.0, blend=False) == 0.0
    # Blending resumes with a 20 ms step, not a 10 s one.
    assert att.correct_yaw(10.02, 1.0) == pytest.approx(
        1.0 * 0.02 / 2.02, rel=1e-6)


def make_biased(bias_sec=2.0):
    return AttitudeFilter(1.0, G, 0.2, 2.0, gyro_bias_sec=bias_sec)


def test_gyro_bias_is_measured_while_still_and_removes_drift():
    bias = (0.001, -0.002, 0.004)
    att = make_biased()
    att.update(0.0, gravity(0.0, 0.0), bias)
    att.correct_yaw(0.0, 0.0)
    t = 0.0
    while not att.bias_ready:
        t += 0.005
        att.update(t, gravity(0.0, 0.0), bias)
    assert t == pytest.approx(2.0, abs=0.02)
    assert att.gyro_bias == pytest.approx(bias, abs=1e-12)
    yaw_after_bias = att.yaw
    for i in range(1, 4001):  # 20 s still: no further drift
        att.update(t + i * 0.005, gravity(0.0, 0.0), bias)
    assert att.yaw == pytest.approx(yaw_after_bias, abs=1e-9)


def test_gyro_bias_window_restarts_after_motion():
    att = make_biased()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    for i in range(1, 301):  # 1.5 s still, then a turn
        att.update(i * 0.005, gravity(0.0, 0.0), (0, 0, 0.001))
    att.update(1.505, gravity(0.0, 0.0), (0, 0, 0.5))
    for i in range(1, 380):  # 1.9 s still again: not enough yet
        att.update(1.505 + i * 0.005, gravity(0.0, 0.0), (0, 0, 0.002))
    assert not att.bias_ready
    for i in range(380, 420):
        att.update(1.505 + i * 0.005, gravity(0.0, 0.0), (0, 0, 0.002))
    assert att.bias_ready
    assert att.gyro_bias[2] == pytest.approx(0.002)


def test_implausible_gyro_bias_is_rejected():
    att = make_biased()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0.04))
    for i in range(1, 500):
        att.update(i * 0.005, gravity(0.0, 0.0), (0, 0, 0.04))
    assert att.bias_ready
    assert att.gyro_bias == (0.0, 0.0, 0.0)
    assert att.bias_rejected[2] == pytest.approx(0.04)


def test_gyro_bias_estimation_is_off_by_default_in_the_filter():
    assert make_attitude().bias_ready


@pytest.mark.parametrize('spec,expected', [
    ('x,y,z', (1.0, 2.0, 3.0)),
    ('x,-y,-z', (1.0, -2.0, -3.0)),   # upside down (180 deg about x)
    ('-y,x,z', (-2.0, 1.0, 3.0)),     # rotated 90 deg about z
    (' X , -Y , -Z ', (1.0, -2.0, -3.0)),
])
def test_axis_maps(spec, expected):
    assert remap(parse_axes(spec), (1.0, 2.0, 3.0)) == expected


@pytest.mark.parametrize('spec', ['x,y', 'x,x,z', 'x,y,-z', 'q,y,z', '-x,y,z'])
def test_invalid_or_mirrored_axis_maps_are_rejected(spec):
    with pytest.raises(ValueError):
        parse_axes(spec)


def test_bad_axis_parameter_stops_the_node(make_node):
    with pytest.raises(ValueError):
        make_node(use_imu='true', imu_axes='x,y,-z')


def test_no_yaw_source_is_rejected(make_node):
    with pytest.raises(ValueError):
        make_node(use_imu='true', use_gyro_yaw='false', use_mag_yaw='false')


def test_mag_axes_are_remapped(make_node):
    node, messages = make_node(mag_axes='-y,x,z')
    mag, pressure = sensors(12.0, 0.7, 0.0, 0.0)
    b = mag.magnetic_field
    # base_x = -sensor_y, base_y = sensor_x  =>  sensor = (base_y, -base_x).
    b.x, b.y = b.y, -b.x
    node.sensor_callback(mag, pressure)
    assert published_yaw(messages[0]) == pytest.approx(0.7)


def upside_down(vector):
    """A base_link vector as an IMU rolled 180 deg about x reads it."""
    return (vector[0], -vector[1], -vector[2])


def turn_with_imu(node, rate, imu_frame=lambda v: v, seconds=3.0,
                  mag_offset=0.0):
    """Rotate at `rate` rad/s; return (true_yaw, published_yaw) per output."""
    out = []
    for i in range(int(seconds * 200) + 1):
        t = 100.0 + i * 0.005
        node.imu_callback(imu_msg(t, imu_frame(gravity(0.0, 0.0)),
                                  imu_frame((0.0, 0.0, rate))))
        if i % 4 == 0:
            true_yaw = math.atan2(math.sin(rate * (t - 100.0)),
                                  math.cos(rate * (t - 100.0)))
            node.sensor_callback(*sensors(t, true_yaw + mag_offset, 0.0, 0.0))
            out.append((true_yaw, published_yaw(node._last)))
    return out


def test_upside_down_imu_works_with_axis_map(fused_node):
    node, _ = fused_node(imu_axes='x,-y,-z')
    out = turn_with_imu(node, 0.8, upside_down)
    assert max(angle_error(p, t) for t, p in out) < 1e-3


def test_upside_down_imu_without_axis_map_is_not_trusted(fused_node):
    node, _ = fused_node()
    out = turn_with_imu(node, 0.8, upside_down, seconds=1.0)
    assert node.imu_state(node._last.header.stamp)[0] == 'untrusted'
    assert node.tilt.yaw is None  # its gyro never drives yaw
    # Raw magnetic heading (level), so yaw is still right while level.
    assert max(angle_error(p, t) for t, p in out[1:]) < 1e-6


def test_gyro_only_ignores_a_magnetic_disturbance(fused_node):
    node, _ = fused_node(use_mag_yaw='false')
    for i in range(0, 601):  # 3 s still at yaw 0.5; bias measured
        t = 10.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, 0.0)))
        if i % 4 == 0:
            node.sensor_callback(*sensors(t, 0.5, 0.0, 0.0))
    assert node.tilt.bias_ready
    for i in range(601, 1601):  # 5 s with thrusters bending the field 30 deg
        t = 10.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, 0.0)))
        if i % 4 == 0:
            node.sensor_callback(*sensors(t, 0.5 + math.radians(30), 0.0, 0.0))
    assert published_yaw(node._last) == pytest.approx(0.5, abs=1e-9)


def test_gyro_corrected_by_mag_follows_the_same_disturbance(fused_node):
    """The contrast: with use_mag_yaw the offset leaks in within seconds."""
    node, _ = fused_node()
    for i in range(0, 1601):
        t = 10.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, 0.0)))
        if i % 4 == 0:
            offset = math.radians(30) if i > 600 else 0.0
            node.sensor_callback(*sensors(t, 0.5 + offset, 0.0, 0.0))
    assert published_yaw(node._last) > 0.5 + math.radians(25)


def test_gyro_only_follows_a_turn_despite_a_bad_magnetometer(fused_node):
    node, _ = fused_node(use_mag_yaw='false')
    out = turn_with_imu(node, 0.8, mag_offset=math.radians(40))
    # Starts at the (40 deg off) magnetic heading, then turns exactly.
    first_error = out[0][1] - out[0][0]
    assert first_error == pytest.approx(math.radians(40), abs=1e-6)
    assert max(angle_error(p - first_error, t) for t, p in out) < 1e-3


@pytest.mark.parametrize('use_mag_yaw', ['true', 'false'])
def test_stale_imu_never_jumps_or_freezes_yaw(fused_node, use_mag_yaw):
    node, _ = fused_node(use_mag_yaw=use_mag_yaw)
    published = []
    for i in range(0, 401):  # 2 s with the IMU, heading 0
        t = 10.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, 0.0)))
        if i % 4 == 0:
            node.sensor_callback(*sensors(t, 0.0, 0.0, 0.0))
            published.append(published_yaw(node._last))
    for i in range(401, 1401):  # 5 s IMU outage; magnetometer says 1 rad
        t = 10.0 + i * 0.005
        if i % 4 == 0:
            node.sensor_callback(*sensors(t, 1.0, 0.0, 0.0))
            published.append(published_yaw(node._last))
    assert node.imu_state(node._last.header.stamp)[0] == 'stale'
    assert 0.8 < published[-1] < 1.0  # followed the magnetometer, slowly
    for i in range(1401, 1801):  # IMU back
        t = 10.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, 0.0)))
        if i % 4 == 0:
            node.sensor_callback(*sensors(t, 1.0, 0.0, 0.0))
            published.append(published_yaw(node._last))
    steps = [abs(b - a) for a, b in zip(published, published[1:])]
    assert max(steps) < 0.02  # no jump at either switch


def test_gyro_bias_is_logged_once_measured(fused_node):
    node, _ = fused_node(use_mag_yaw='false')
    for i in range(0, 500):
        node.imu_callback(imu_msg(10.0 + i * 0.005, gravity(0.0, 0.0),
                                  (0.0, 0.0, 0.003)))
    assert node.tilt.bias_ready and node._bias_logged
    assert node.tilt.gyro_bias[2] == pytest.approx(0.003)


# --- No magnetometer (use_mag: false): gyro-only yaw on depth + IMU ---

def depth_msg(seconds, pressure_pa=120000.0):
    msg = FluidPressure()
    stamp(msg, seconds)
    msg.fluid_pressure = pressure_pa
    return msg


@pytest.fixture
def magless_node(fused_node):
    def make(**params):
        return fused_node(use_mag='false', use_mag_yaw='false', **params)
    return make


def test_filter_hold_yaw_freezes_yaw_but_not_tilt():
    att = make_attitude()
    att.update(0.0, gravity(0.0, 0.0), (0, 0, 0))
    att.correct_yaw(0.0, 0.0)
    att.hold_yaw = True
    for i in range(1, 101):
        att.update(i * 0.005, gravity(0.2, 0.0), (0.0, 0.0, 1.0))
    assert att.yaw == 0.0
    assert att.pitch > 0.05  # roll/pitch still track gravity
    att.hold_yaw = False
    att.update(0.505, gravity(0.2, 0.0), (0.0, 0.0, 1.0))
    assert att.yaw > 0.0


@pytest.mark.parametrize('params', [
    {'use_imu': 'false'},
    {'use_imu': 'true', 'use_gyro_yaw': 'false'},
])
def test_no_magnetometer_needs_the_gyro(make_node, params):
    with pytest.raises(ValueError, match='use_mag: false'):
        make_node(use_mag='false', **params)


def test_no_magnetometer_does_not_subscribe_to_it(magless_node):
    node, _ = magless_node()
    assert not hasattr(node, 'mag_sub')
    assert not any(t == '/sensors/magnetic_field' or 'magnet' in t
                   for t, _ in node.get_subscriber_names_and_types_by_node(
                       node.get_name(), node.get_namespace()))


def test_no_magnetometer_publishes_on_each_depth_sample(magless_node):
    node, messages = magless_node()
    for i in range(5):
        node.pressure_sub.signalMessage(depth_msg(10.0 + 0.02 * i))
    assert len(messages) == 5
    assert published_yaw(messages[0]) == 0.0
    assert messages[0].pose.pose.position.z < 0.0  # 120 kPa: under water


def test_no_magnetometer_pairs_depth_with_surface_pressure(magless_node):
    node, messages = magless_node(
        surface_pressure_topic='/sensors/depth/surface_pressure')
    node.pressure_sub.signalMessage(depth_msg(10.0))
    assert messages == []  # waits for the matching surface half
    node.surface_pressure_sub.signalMessage(depth_msg(10.0, 101325.0))
    assert len(messages) == 1
    expected_z = -(120000.0 - 101325.0) / (997.0 * G)
    assert messages[0].pose.pose.position.z == pytest.approx(expected_z)


def run_magless(node, steps, rate, start=10.0, imu=True):
    """IMU at 200 Hz (if imu), depth at 50 Hz; return published yaws."""
    yaws = []
    for i in range(steps):
        t = start + i * 0.005
        if imu:
            node.imu_callback(imu_msg(t, gravity(0.0, 0.0), (0.0, 0.0, rate)))
        if i % 4 == 0:
            node.sensor_callback(None, depth_msg(t))
            yaws.append(published_yaw(node._last))
    return yaws


def test_no_magnetometer_yaw_starts_at_offset_and_follows_the_gyro(magless_node):
    node, _ = magless_node(world_yaw_offset_rad=0.3)
    run_magless(node, 501, 0.0)                    # 2.5 s still: bias measured
    assert node.tilt.bias_ready
    yaws = run_magless(node, 400, 0.5, start=12.505)  # 2 s turning left
    assert yaws[0] == pytest.approx(0.3, abs=0.01)
    assert yaws[-1] == pytest.approx(0.3 + 0.5 * 2.0, abs=0.02)


def test_no_magnetometer_holds_yaw_while_the_imu_is_stale(magless_node):
    node, _ = magless_node()
    run_magless(node, 401, 0.0)
    before = run_magless(node, 200, 0.4, start=12.005)[-1]
    held = run_magless(node, 400, 0.4, start=13.005, imu=False)  # IMU gone
    assert node.imu_state(node._last.header.stamp)[0] == 'stale'
    assert all(y == pytest.approx(before, abs=0.01) for y in held)
    after = run_magless(node, 200, 0.4, start=15.005)  # IMU back, no jump
    assert abs(after[0] - before) < 0.02
    assert after[-1] > before + 0.3


def test_no_magnetometer_holds_yaw_when_the_imu_is_untrusted(magless_node):
    node, _ = magless_node()
    for i in range(400):  # board mounted upside down, AUV turning
        t = 10.0 + i * 0.005
        node.imu_callback(imu_msg(t, gravity(0.0, math.pi), (0.0, 0.0, 1.0)))
        if i % 4 == 0:
            node.sensor_callback(None, depth_msg(t))
            assert published_yaw(node._last) == 0.0  # its gyro never drives yaw
    assert node.imu_state(node._last.header.stamp)[0] == 'untrusted'
