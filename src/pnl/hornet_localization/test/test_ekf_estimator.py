"""Comprehensive unit & theory-verification tests for QuaternionEkfEstimator."""

import math
from types import SimpleNamespace
from unittest.mock import Mock

from builtin_interfaces.msg import Time
import numpy as np
import pytest

from hornet_localization.ekf_estimator import (
    QuaternionEkfEstimator,
    quat_mul,
    quat_to_rot,
    rotvec_to_quat,
    right_jacobian,
    skew,
    wrap_angle,
)
from hornet_localization.ekf_localization_node import (
    EkfLocalizationNode,
    camera_attitude,
    pressure_to_depth_m,
    pressure_variance_to_depth_var_m2,
    sanitize_flow_covariance,
)


def _quat_inv(q: np.ndarray) -> np.ndarray:
    return np.array([-q[0], -q[1], -q[2], q[3]], dtype=float)


def _quat_to_rotvec(q: np.ndarray) -> np.ndarray:
    q = q / np.linalg.norm(q)
    if q[3] < 0.0:
        q = -q
    v = q[0:3]
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        return 2.0 * v
    ang = 2.0 * math.atan2(n, float(q[3]))
    return v * (ang / n)


def _boxplus(state, dx):
    p, v, q, bg, ba = state
    qn = quat_mul(q, rotvec_to_quat(dx[6:9]))
    qn /= np.linalg.norm(qn)
    return (p + dx[0:3], v + dx[3:6], qn, bg + dx[9:12], ba + dx[12:15])


def _boxminus(s_true, s_nom):
    pt, vt, qt, bgt, bat = s_true
    pn, vn, qn, bgn, ban = s_nom
    dq = quat_mul(_quat_inv(qn), qt)
    return np.concatenate([pt - pn, vt - vn, _quat_to_rotvec(dq), bgt - bgn, bat - ban])


def test_quaternion_and_skew_identities():
    u = np.array([0.3, -0.7, 1.2])
    w = np.array([-0.5, 0.2, 0.9])
    np.testing.assert_allclose(skew(u) @ w, np.cross(u, w), atol=1e-12)
    np.testing.assert_allclose(skew(u).T, -skew(u), atol=1e-12)

    q1 = rotvec_to_quat(np.array([0.2, -0.3, 0.5]))
    q2 = rotvec_to_quat(np.array([-0.4, 0.1, 0.6]))
    R1 = quat_to_rot(q1)
    R2 = quat_to_rot(q2)
    np.testing.assert_allclose(R1.T @ R1, np.eye(3), atol=1e-12)
    np.testing.assert_allclose(quat_to_rot(quat_mul(q1, q2)), R1 @ R2, atol=1e-12)

    assert wrap_angle(math.pi - 0.05 - (-math.pi + 0.05)) == pytest.approx(-0.10, abs=1e-12)


def test_numerical_jacobians_match_theory():
    """Verify 15x15 F, H_flow, and 3D H_mag (with Earth magnetic dip) against finite differences."""
    q0 = rotvec_to_quat(np.array([0.15, -0.22, 0.75]))
    s0 = (
        np.array([1.2, -0.5, -0.8]),
        np.array([0.4, -0.25, 0.15]),
        q0,
        np.array([0.01, -0.02, 0.005]),
        np.array([0.18, -0.24, 0.12]),
    )
    a_m = np.array([1.2, -0.8, 9.7])
    a_end = np.array([1.1, -0.6, 9.9])
    w_m = np.array([0.3, -0.4, 0.5])
    dt = 0.01
    eps = 1e-6

    def propagate(state):
        p, v, q, bg, ba = state
        a = a_m - ba
        w = w_m - bg
        R = quat_to_rot(q)
        qn = quat_mul(q, rotvec_to_quat(w * dt))
        qn /= np.linalg.norm(qn)
        a_w = .5*(R @ a + quat_to_rot(qn) @ (a_end-ba)) - np.array([0., 0., 9.81])
        return (p + v * dt + 0.5 * a_w * dt * dt, v + a_w * dt, qn, bg.copy(), ba.copy())

    s1_nom = propagate(s0)
    F_num = np.zeros((15, 15))
    for i in range(15):
        d = np.zeros(15)
        d[i] = eps
        F_num[:, i] = (_boxminus(propagate(_boxplus(s0, d)), s1_nom)
                       - _boxminus(propagate(_boxplus(s0, -d)), s1_nom)) / (2.0 * eps)

    R = quat_to_rot(q0)
    a = a_m - s0[4]
    w = w_m - s0[3]
    F_ana = QuaternionEkfEstimator._transition(
        dt, R, quat_to_rot(rotvec_to_quat(w*dt)), w*dt, a, a_end-s0[4])
    assert np.max(np.abs(F_ana - F_num)) < 1e-8

    # Optical flow Jacobian (2x15)
    def h_flow(s):
        return (quat_to_rot(s[2]).T @ s[1])[0:2]

    H_flow_num = np.zeros((2, 15))
    for i in range(15):
        d = np.zeros(15)
        d[i] = eps
        H_flow_num[:, i] = (h_flow(_boxplus(s0, d)) - h_flow(_boxplus(s0, -d))) / (2.0 * eps)

    vb = R.T @ s0[1]
    H_flow_ana = np.zeros((2, 15))
    H_flow_ana[:, 3:6] = R.T[0:2, :]
    H_flow_ana[:, 6:9] = skew(vb)[0:2, :]
    np.testing.assert_allclose(H_flow_ana, H_flow_num, atol=1e-9)

    # 3D magnetometer Jacobian (1x15) under realistic magnetic inclination (dip)
    m_world = np.array([0.8, 0.6, -0.35])
    ref_yaw = math.atan2(m_world[1], m_world[0])

    def mag_innov(s_true):
        m_b = quat_to_rot(s_true[2]).T @ m_world
        mw = R @ m_b
        return wrap_angle(ref_yaw - math.atan2(mw[1], mw[0]))

    H_mag_num = np.zeros((1, 15))
    for i in range(15):
        d = np.zeros(15)
        d[i] = eps
        H_mag_num[0, i] = (mag_innov(_boxplus(s0, d)) - mag_innov(_boxplus(s0, -d))) / (2.0 * eps)

    mh2 = float(m_world[0] ** 2 + m_world[1] ** 2)
    H_mag_ana = np.zeros((1, 15))
    H_mag_ana[0, 6:9] = (np.array([m_world[1], -m_world[0], 0.0]) @ skew(m_world) @ R) / mh2
    np.testing.assert_allclose(H_mag_ana, H_mag_num, atol=1e-9)


def test_stationary_level_and_tilted_zero_drift():
    ekf = QuaternionEkfEstimator(hold_vertical_zero=False)
    q_tilt = rotvec_to_quat(np.array([0.1, -0.15, 0.4]))
    ekf.q = q_tilt.copy()
    R = quat_to_rot(q_tilt)
    a_body = tuple(R.T @ np.array([0.0, 0.0, 9.81]))

    for k in range(200):
        assert ekf.predict_imu(k * 0.01, a_body, (0.0, 0.0, 0.0))

    np.testing.assert_allclose(ekf.p, np.zeros(3), atol=1e-12)
    np.testing.assert_allclose(ekf.v, np.zeros(3), atol=1e-12)
    np.testing.assert_allclose(ekf.q, q_tilt, atol=1e-12)
    np.testing.assert_allclose(ekf.P, ekf.P.T, atol=1e-15)
    assert np.min(np.linalg.eigvalsh(ekf.P)) > 0.0


def test_hold_vertical_zero_keeps_vertical_covariance_bounded():
    """Verify p_z/v_z stay decoupled and bounded when hold_vertical_zero=True."""
    ekf = QuaternionEkfEstimator(hold_vertical_zero=True, use_mag=False)
    ekf.q = rotvec_to_quat(np.array([0.05, -0.08, 0.0]))
    R = quat_to_rot(ekf.q)
    a_body = tuple(R.T @ np.array([0.0, 0.0, 9.81]))

    for k in range(1, 501):
        t = k * 0.01
        assert ekf.predict_imu(t, a_body, (0.0, 0.0, 0.0))
        if k % 10 == 0:
            assert ekf.update_flow(t, (0.0, 0.0), np.diag([0.01, 0.01]))

    assert ekf.p[2] == 0.0
    assert ekf.v[2] == 0.0
    assert ekf.ba[2] == 0.0
    # Vertical lock is exact. Unaided yaw must accumulate gyro uncertainty.
    assert ekf.P[2, 2] == pytest.approx(1e-6, rel=1e-6)
    assert ekf.P[5, 5] == pytest.approx(1e-6, rel=1e-6)
    assert ekf.P[8, 8] > 1e-3
    assert ekf.P[11, 11] >= 1.5e-4
    assert ekf.P[14, 14] == pytest.approx(1e-12, rel=1e-6)
    assert np.max(np.abs(ekf.P[2, np.arange(15) != 2])) < 1e-15
    assert np.max(np.abs(ekf.P[5, np.arange(15) != 5])) < 1e-15
    assert ekf.P[8, 11] < 0
    assert np.max(np.abs(ekf.P[14, np.arange(15) != 14])) < 1e-15


def test_optical_flow_recovers_tilt_and_gyro_bias():
    """Closed-loop test: optical flow corrects initial pitch error and roll/pitch gyro bias."""
    ekf = QuaternionEkfEstimator(
        accel_noise_std=0.25,
        gyro_noise_std=0.015,
        gyro_bias_rw_std=5e-4,
        use_mag=False,
        hold_vertical_zero=True,
    )
    # Inject initial 5 deg pitch error while true vehicle is level at 0.3 m/s forward
    ekf.q = rotvec_to_quat(np.array([0.0, math.radians(5.0), 0.0]))
    true_bg = np.array([0.008, -0.012, 0.0])

    dt = 0.01
    for k in range(1, 2001):
        t = k * dt
        assert ekf.predict_imu(t, (0.0, 0.0, 9.81), tuple(true_bg))
        if k % 5 == 0:
            assert ekf.update_flow(t, (0.3, 0.0), np.diag([0.002, 0.002]))

    att_err = _quat_to_rotvec(ekf.q)
    assert abs(att_err[0]) < math.radians(0.5)
    assert abs(att_err[1]) < math.radians(0.5)
    assert ekf.body_velocity()[0] == pytest.approx(0.3, abs=0.01)
    assert ekf.bg[0] == pytest.approx(true_bg[0], abs=0.003)
    assert ekf.bg[1] == pytest.approx(true_bg[1], abs=0.003)
    assert ekf.bg[2] == 0.0


def test_magnetometer_tracks_yaw_with_dip_and_wraparound():
    """Verify magnetometer fusion corrects yaw error & gyro yaw bias across +/-pi with dip."""
    m_world = np.array([0.0, 0.97, -0.24])  # North + Singapore-like downward dip
    ekf = QuaternionEkfEstimator(
        gyro_bias_rw_std=5e-4,
        mag_yaw_noise_std=0.03,
        use_mag=True,
        hold_vertical_zero=True,
    )
    # Startup lock at true yaw = 0
    assert ekf.predict_imu(0.0, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))
    assert ekf.update_mag(0.0, tuple(m_world))

    # Simulate vehicle turning past +/-pi while gyro has +0.02 rad/s Z bias
    true_yaw = 0.0
    true_wz = 0.8
    true_bgz = 0.02
    dt = 0.01
    for k in range(1, 1501):
        t = k * dt
        true_yaw = wrap_angle(true_yaw + true_wz * dt)
        R_true = quat_to_rot(rotvec_to_quat(np.array([0.0, 0.0, true_yaw])))
        assert ekf.predict_imu(t, (0.0, 0.0, 9.81), (0.0, 0.0, true_wz + true_bgz))
        if k % 5 == 0:
            m_b = R_true.T @ m_world
            assert ekf.update_mag(t, tuple(m_b))

    R_est = quat_to_rot(ekf.q)
    est_yaw = math.atan2(R_est[1, 0], R_est[0, 0])
    assert abs(wrap_angle(est_yaw - true_yaw)) < math.radians(1.5)
    assert ekf.bg[2] == pytest.approx(true_bgz, abs=0.005)


def test_depth_sensor_tracks_vertical_position_and_velocity():
    """Verify update_depth tracks diving/climbing cleanly when hold_vertical_zero=False."""
    # Should refuse updates if hold_vertical_zero=True
    ekf_locked = QuaternionEkfEstimator(hold_vertical_zero=True)
    assert not ekf_locked.update_depth(0.1, 1.0)

    # Relative-to-start depth fusion
    ekf = QuaternionEkfEstimator(
        accel_noise_std=0.25,
        depth_noise_std=0.02,
        depth_relative_to_start=True,
        hold_vertical_zero=False,
    )
    dt = 0.01
    p_z = 0.0
    v_z = 0.0
    start_depth = 0.5  # 0.5 m below surface at startup
    assert ekf.predict_imu(0.0, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))
    assert ekf.update_depth(0.0, start_depth)

    for k in range(1, 401):
        t = k * dt
        # Smooth sinusoidal dive (-0.6 m amplitude)
        a_z_true = -0.6 * (math.pi / 2.0) ** 2 * math.sin(math.pi * t / 2.0)
        # Integrate true kinematics
        p_z_true = -0.6 * (1.0 - math.cos(math.pi * t / 2.0)) / 2.0
        v_z_true = -0.3 * (math.pi / 2.0) * math.sin(math.pi * t / 2.0)
        a_z_true = -0.3 * (math.pi / 2.0) ** 2 * math.cos(math.pi * t / 2.0)
        # Add +0.15 m/s^2 accel bias to ensure depth sensor bounds vertical drift
        assert ekf.predict_imu(t, (0.0, 0.0, 9.81 + a_z_true + 0.15), (0.0, 0.0, 0.0))
        if k % 5 == 0:
            depth_down = start_depth - p_z_true
            assert ekf.update_depth(t, depth_down)
        p_z, v_z = p_z_true, v_z_true

    assert ekf.p[2] == pytest.approx(p_z, abs=0.04)
    assert ekf.v[2] == pytest.approx(v_z, abs=0.10)
    assert np.min(np.linalg.eigvalsh(ekf.P)) > 0.0


def test_sanitize_flow_covariance_handles_tilt_projected_unobserved_z():
    """Verify 1e6 unobserved World-Z variance does not cause false rejection at 2 deg tilt."""
    q_tilt = rotvec_to_quat(np.array([math.radians(2.0), math.radians(-1.5), 0.3]))
    R_flow = quat_to_rot(q_tilt)
    cov_w_raw = np.diag([0.02, 0.03, 1.0e6])
    cov_b_raw = R_flow.T @ cov_w_raw @ R_flow

    # Naive body-frame diagonal would exceed max_flow_var=25 due to 1e6 * sin^2(2 deg) ~ 1218!
    assert cov_b_raw[0, 0] > 500.0

    cov_clean = sanitize_flow_covariance(cov_b_raw, q_tilt, max_flow_var=25.0)
    assert cov_clean is not None
    assert cov_clean.shape == (2, 2)
    assert cov_clean[0, 0] < 0.1
    assert cov_clean[1, 1] < 0.1

    # Genuinely huge World XY variance must still be rejected
    cov_bad_w = np.diag([50.0, 0.03, 1.0e6])
    assert sanitize_flow_covariance(R_flow.T @ cov_bad_w @ R_flow, q_tilt, max_flow_var=25.0) is None


def test_rejects_invalid_timestamps_and_nan_inputs():
    ekf = QuaternionEkfEstimator()
    assert not ekf.predict_imu(float('nan'), (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))
    assert ekf.predict_imu(1.0, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))
    assert not ekf.predict_imu(1.0, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))  # dt == 0
    assert not ekf.predict_imu(0.9, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))  # dt < 0
    assert not ekf.predict_imu(5.0, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))  # dt > max_dt_sec
    assert not ekf.update_flow(5.0, (float('nan'), 0.0), np.eye(2) * 0.01)
    assert not ekf.update_flow(5.0, (0.0, 0.0), np.diag([-0.01, 0.01]))  # non-PD R


def test_bottom_orientation_publishes_full_fixed_axis_covariance_including_slew_lag():
    ekf = QuaternionEkfEstimator()
    ekf.q = rotvec_to_quat(np.array([.12, -.26, .74]))
    ekf.P[6:9, 6:9] = np.array([[4., -.7, .8], [-.7, 3., .2], [.8, .2, 2.]])*1e-3
    previous = rotvec_to_quat(np.array([.04, -.3, .67]))
    gyro = np.array([.12, -.04, .5])
    node = SimpleNamespace(ekf=ekf, odom_frame='odom', base_frame='base_link',
                           _camera_q=previous.copy(), publish_bottom_orientation=True,
                           camera_rate=.01, history=SimpleNamespace(times=[.995, 1.]),
                           odom_pub=Mock(), tf_broadcaster=Mock(), orient_pub=Mock(), bias_pub=Mock())
    stamp = Time(sec=1)
    EkfLocalizationNode._publish_state(node, stamp, gyro, True)
    node.orient_pub.publish.assert_called_once()
    msg = node.orient_pub.publish.call_args.args[0]
    assert msg.header.stamp == stamp and msg.header.frame_id == 'odom'
    o = msg.pose.pose.orientation
    expected_q = camera_attitude(previous, ekf.q, gyro, .005, .01)
    np.testing.assert_allclose([o.x, o.y, o.z, o.w], expected_q, atol=1e-12)
    rotation = quat_to_rot(ekf.q)
    lag = rotation @ _quat_to_rotvec(quat_mul(_quat_inv(ekf.q), expected_q))
    assert np.linalg.norm(lag) > .05
    expected = rotation @ ekf.P[6:9, 6:9] @ rotation.T + np.outer(lag, lag)
    published = np.array(msg.pose.covariance).reshape(6, 6)[3:, 3:]
    np.testing.assert_allclose(published, expected, atol=1e-12)
    np.testing.assert_allclose(published, published.T, atol=1e-12)
    assert np.linalg.eigvalsh(published).min() > 0 and abs(published[0, 1]) > 1e-5


def test_flow_recovers_after_long_open_loop():
    ekf = QuaternionEkfEstimator()
    for k in range(6000):
        ekf.predict_imu(k * .01, (.01, -.01, 9.81), (0., 0., 0.))
    assert ekf.P[6, 6] > .1
    # Once flow returns, velocity and attitude variance must recover promptly
    for k in range(6000, 6500):
        t = k * 0.01
        ekf.predict_imu(t, (0.01, -0.01, 9.81), (0.0, 0.0, 0.0))
        if k % 7 == 0:
            assert ekf.update_flow(t, (0.2, 0.0), np.diag([0.5, 0.5]))

    assert ekf.v[0] == pytest.approx(0.2, abs=0.01)
    assert ekf.v[1] == pytest.approx(0.0, abs=0.01)
    assert ekf.P[6, 6] < 1e-3


def test_fluid_pressure_conversion_and_variance():
    """Verify Pa -> positive-down depth and variance conversion with configured floor."""
    # Surface pressure -> 0 m; 1.0 m below surface -> ~1.0 m
    assert pressure_to_depth_m(101325.0) == pytest.approx(0.0, abs=1e-9)
    assert pressure_to_depth_m(101325.0 + 9806.38 * 1.25) == pytest.approx(1.25, abs=1e-9)
    assert pressure_to_depth_m(float('nan')) is None
    assert pressure_to_depth_m(105000.0, pa_per_meter=0.0) is None

    # Small sensor variance uses configured depth_noise_std^2 floor
    assert pressure_variance_to_depth_var_m2(20.0 ** 2, depth_noise_std_m=0.05) == pytest.approx(0.0025)
    # Unknown/negative variance uses configured floor
    assert pressure_variance_to_depth_var_m2(0.0, depth_noise_std_m=0.05) == pytest.approx(0.0025)
    assert pressure_variance_to_depth_var_m2(-1.0, depth_noise_std_m=0.05) == pytest.approx(0.0025)
    # Large sensor variance (e.g. BlueROV 3 kPa) overrides smaller floor
    assert pressure_variance_to_depth_var_m2(3000.0 ** 2, depth_noise_std_m=0.05) == pytest.approx(
        (3000.0 / 9806.38) ** 2, rel=1e-6
    )


def test_15state_recovers_accel_bias_through_180_turn_and_depth():
    """Verify 15-state ESKF separates 3-axis accel bias from roll/pitch through a 180 deg turn."""
    true_ba = np.array([0.20, -0.35, 0.15])
    true_bg = np.array([0.005, -0.006, 0.004])
    m_world = np.array([3.0e-5, -0.5e-5, 3.86e-5])  # Gazebo 51.6 deg dip

    ekf = QuaternionEkfEstimator(
        accel_noise_std=0.05,
        gyro_noise_std=0.005,
        gyro_bias_rw_std=5e-5,
        accel_bias_rw_std=1e-4,
        accel_bias_init_std=0.35,
        mag_yaw_noise_std=0.025,
        use_mag=True,
        depth_noise_std=0.02,
        hold_vertical_zero=False,
        gravity_mps2=9.80,
    )
    dt = 0.01
    yaw = 0.0
    g_vec = np.array([0.0, 0.0, 9.80])
    # 10s straight -> 10s 180 deg U-turn -> 15s return
    for k in range(3501):
        t = k * dt
        wz = (math.pi / 10.0) if (10.0 <= t < 20.0) else 0.0
        if k > 0:
            yaw = wrap_angle(yaw + wz * dt)
        R_true = quat_to_rot(rotvec_to_quat(np.array([0.0, 0.0, yaw])))
        a_meas = R_true.T @ g_vec + true_ba
        w_meas = np.array([0.0, 0.0, wz]) + true_bg
        assert ekf.predict_imu(t, tuple(a_meas), tuple(w_meas))
        if k % 5 == 0:
            assert ekf.update_flow(t, (0.0, 0.0), np.diag([0.001, 0.001]))
        if k % 2 == 0:
            assert ekf.update_depth(t, 0.5)
            assert ekf.update_mag(t, tuple(R_true.T @ m_world))

    # After 180 deg turn, 3-axis accel bias is cleanly separated and roll/pitch/velocity are tight
    np.testing.assert_allclose(ekf.ba, true_ba, atol=0.04)
    np.testing.assert_allclose(ekf.body_velocity(), np.zeros(3), atol=0.01)
    dq = quat_mul(_quat_inv(rotvec_to_quat(np.array([0.0, 0.0, yaw]))), ekf.q)
    att_err_deg = np.degrees(np.abs(_quat_to_rotvec(dq)))
    assert att_err_deg[0] < 0.3
    assert att_err_deg[1] < 0.3


def test_update_mag_only_modifies_yaw_and_bgz():
    """Verify magnetometer updates never perturb roll, pitch, bg_xy, or b_a under steep dip."""
    ekf = QuaternionEkfEstimator(
        use_mag=True,
        mag_yaw_noise_std=0.02,
        accel_bias_init_std=0.25,
        hold_vertical_zero=False,
    )
    ekf.predict_imu(0.0, (0.0, 0.0, 9.81), (0.0, 0.0, 0.0))
    # Inject strong roll/pitch <-> b_a cross-covariance before mag update
    for k in range(1, 50):
        ekf.predict_imu(k * 0.01, (0.2, -0.2, 9.81), (0.0, 0.0, 0.0))
    m_world = np.array([3.0e-5, -0.5e-5, 3.86e-5])
    assert ekf.update_mag(0.50, tuple(m_world))  # latch ref

    p_before = ekf.p.copy()
    v_before = ekf.v.copy()
    bg_before = ekf.bg.copy()
    ba_before = ekf.ba.copy()
    R_before = quat_to_rot(ekf.q)

    # Apply a 5 deg yaw offset on magnetometer measurement with 51.6 deg dip
    R_yaw = quat_to_rot(rotvec_to_quat(np.array([0.0, 0.0, math.radians(5.0)])))
    assert ekf.update_mag(0.55, tuple(R_yaw.T @ m_world))

    np.testing.assert_allclose(ekf.p, p_before, atol=1e-12)
    np.testing.assert_allclose(ekf.v, v_before, atol=1e-12)
    np.testing.assert_allclose(ekf.bg[0:2], bg_before[0:2], atol=1e-12)
    np.testing.assert_allclose(ekf.ba, ba_before, atol=1e-12)
    # Only yaw changed; roll and pitch stayed unchanged
    R_after = quat_to_rot(ekf.q)
    dtheta = _quat_to_rotvec(quat_mul(_quat_inv(rotvec_to_quat(np.array([0.0, 0.0, 0.0]))), ekf.q))
    dq_diff = np.array([
        R_after[2, 1] - R_before[2, 1],
        R_after[0, 2] - R_before[0, 2],
    ])
    drot = _quat_to_rotvec(
        quat_mul(
            _quat_inv(ekf.q),
            np.array([0.0, 0.0, 0.0, 1.0]),
        )
    )
    assert abs(dtheta[0]) < 1e-12
    assert abs(dtheta[1]) < 1e-12
    assert abs(dtheta[2]) > math.radians(1.0)
    assert abs(ekf.bg[2]) > 0.0


def test_startup_align_integrates_yaw_without_flow():
    """Verify resting roll/pitch alignment preserves gyro heading without camera data."""
    roll0, pitch0 = math.radians(-2.5), math.radians(1.8)
    R_true = quat_to_rot(
        quat_mul(
            rotvec_to_quat(np.array([0.0, pitch0, 0.0])),
            rotvec_to_quat(np.array([roll0, 0.0, 0.0])),
        )
    )
    a_rest = tuple(R_true.T @ np.array([0.0, 0.0, 9.81]))
    true_bg = np.array([0.004, -0.005, 0.008])
    m_world = np.array([4.0e-5, 0.0, 8.5e-6])

    ekf = QuaternionEkfEstimator(
        gyro_noise_std=0.005,
        mag_yaw_noise_std=0.015,
        use_mag=True,
        startup_align_samples=10,
        hold_vertical_zero=False,
    )
    for k in range(10):
        assert ekf.predict_imu(k * 0.005, a_rest, tuple(true_bg))

    # Aligned roll/pitch without modifying bg/ba or velocity
    np.testing.assert_allclose(ekf.bg, np.zeros(3), atol=1e-12)
    np.testing.assert_allclose(ekf.ba, np.zeros(3), atol=1e-12)
    np.testing.assert_allclose(ekf.v, np.zeros(3), atol=1e-12)
    R_est = quat_to_rot(ekf.q)
    est_roll = math.atan2(R_est[2, 1], R_est[2, 2])
    est_pitch = math.asin(-R_est[2, 0])
    assert est_roll == pytest.approx(roll0, abs=1e-4)
    assert est_pitch == pytest.approx(pitch0, abs=1e-4)

    # Even before magnetic lock, gyro Z is integrated.
    for k in range(10, 100):
        t = k * 0.005
        assert ekf.predict_imu(t, a_rest, tuple(true_bg))
    R_warm = quat_to_rot(ekf.q)
    yaw_warm = math.atan2(R_warm[1, 0], R_warm[0, 0])
    assert 0.003 < yaw_warm < 0.005
    assert ekf.bg[2] == 0.0

    assert ekf._flow_updates == 0
    assert ekf.update_mag(0.79, tuple(R_true.T @ m_world))
    for k in range(160, 1600):
        t = k * 0.005
        assert ekf.predict_imu(t, a_rest, tuple(true_bg))
        if k % 4 == 0:
            assert ekf.update_mag(t, tuple(R_true.T @ m_world))
    assert ekf.bg[2] == pytest.approx(true_bg[2], abs=0.001)


@pytest.mark.parametrize('angle', [0., 1.e-10, 1.e-4, .4, 2.8])
def test_reset_jacobian_by_independent_quaternion_difference(angle):
    phi = angle * np.array([.6, -.8, .2])
    q_inv = _quat_inv(rotvec_to_quat(phi))

    def residual(eps):
        return _quat_to_rotvec(quat_mul(q_inv, rotvec_to_quat(phi + eps)))

    h = 1.e-6
    numeric = np.column_stack([(residual(d) - residual(-d)) / (2*h)
                               for d in h*np.eye(3)])
    np.testing.assert_allclose(right_jacobian(phi), numeric, atol=5e-10, rtol=0.)


def test_joseph_reset_includes_cross_covariance_and_masked_heading():
    rng = np.random.default_rng(9)
    e = QuaternionEkfEstimator(use_mag=True, hold_vertical_zero=False)
    e.q = rotvec_to_quat(np.array([.5, -.4, .2]))
    A = rng.normal(size=(15, 15))
    P = e.P = A @ A.T * .01 + .01*np.eye(15)
    H = np.zeros((1, 15))
    up = quat_to_rot(e.q)[2]
    H[0, 6:9] = up
    R = np.array([[.002]])
    K = P @ H.T / (H @ P @ H.T + R).item()
    K[6:9] = np.outer(up, up) @ K[6:9]
    K[np.r_[0:6, 9:11, 12:15]] = 0.
    M = np.eye(15) - K @ H
    post = M @ P @ M.T + K @ R @ K.T
    G = np.eye(15)
    G[6:9, 6:9] = right_jacobian(K[6:9, 0] * .45)
    assert e._apply_update(H, np.array([.45]), R, heading_only=True)
    assert np.linalg.norm(e.P[6:9, :6] - post[6:9, :6]) > 1e-4
    np.testing.assert_allclose(e.P, G @ post @ G.T, atol=1.e-14)
    np.linalg.cholesky(e.P)


def test_depth_origin_uses_quiet_samples_only_once():
    e = QuaternionEkfEstimator(hold_vertical_zero=False, startup_align_samples=5,
                               depth_noise_std=.003)
    before = e.P.copy()
    for k, depth in enumerate([1.005, .996, .999, 1.]):
        e.predict_imu(k*.02, (0., 0., 9.81), (0., 0., 0.))
        assert e.update_depth(k*.02, depth)
    assert e.P[2, 2] >= before[2, 2]
    e.predict_imu(.08, (0., 0., 9.81), (0., 0., 0.))
    assert e.update_depth(.08, 1.)
    assert e._ref_depth_down_m == pytest.approx(1.)
    assert abs(e.p[2]) < 1e-12
    assert e.update_depth(.10, 1.01)
    assert e._ref_depth_down_m == pytest.approx(1.)


def test_changing_pressure_keeps_first_datum_during_alignment():
    e = QuaternionEkfEstimator(hold_vertical_zero=False, startup_align_samples=40,
                               depth_noise_std=.003)
    for k in range(4):
        e.predict_imu(k*.02, (0., 0., 9.81), (0., 0., 0.))
        assert e.update_depth(k*.02, 1.+.025*k)
    assert e._ref_depth_down_m == 1.
    assert e.p[2] < -.04


def test_endpoint_integration_during_rotation_about_body_x():
    e = QuaternionEkfEstimator(hold_vertical_zero=False)
    for k in range(101):
        t = k*.01
        R = quat_to_rot(rotvec_to_quat(np.array([t, 0., 0.])))
        e.predict_imu(t, R.T @ [0., 0., 9.81], (1., 0., 0.))
    np.testing.assert_allclose(e.v, np.zeros(3), atol=1.e-12)
