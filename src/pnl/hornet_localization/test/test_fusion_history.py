import math
import numpy as np
import pytest

from hornet_localization.ekf_estimator import QuaternionEkfEstimator, quat_to_rot, rotvec_to_quat
from hornet_localization.fusion_history import FusionHistory

G = (0., 0., 9.81)
Z = (0., 0., 0.)


def test_aids_replayed_in_acquisition_order_and_only_once():
    events = [('mag', .01, (1., 0., .2)), ('depth', .015, 1.2),
              ('flow', .024, (.2, .1), np.eye(2)*.01), ('depth', .024, 1.1),
              ('mag', .03, (1., .01, .2))]
    outputs = []
    for late in [False, True]:
        e = QuaternionEkfEstimator(use_mag=True, hold_vertical_zero=False)
        h = FusionHistory(e)
        for k in range(40):
            if k == (10 if late else 0):
                for event in reversed(events) if late else events:
                    assert h.enqueue(*event)
                assert not h.enqueue(*events[2])
            h.predict_imu(k*.01, G, (0., .03, .1))
        assert e._last_imu_sec == .39
        assert e._flow_updates == 1
        assert not h.enqueue('depth', .01, 2.)
        assert not h.enqueue('depth', 10., 2.)
        assert not h.predict_imu(.12, G, Z)
        assert len(h.states) <= 27
        outputs.append(np.r_[e.p, e.v, e.q, e.bg, e.ba, e.P.ravel()])
    np.testing.assert_allclose(*outputs, atol=1e-13)


def test_between_imu_prediction_and_gap_reset():
    e = QuaternionEkfEstimator(hold_vertical_zero=False, startup_align_samples=4)
    h = FusionHistory(e)
    h.predict_imu(1., G, Z)
    h.enqueue('depth', 1.05, 1.2)
    h.enqueue('mag', 1.06, (1., 0., 0.))
    h.predict_imu(1.1, G, Z)
    assert len(e._align_accel_samples) == 2
    assert e._ref_depth_down_m == 1.2
    h.predict_imu(2., G, Z)
    assert e._ref_depth_down_m is None and not h.keys and h.times == [2.]
    assert e.startup_status == 'preparing'


def test_rotation_during_startup_timeout_and_no_flow():
    e = QuaternionEkfEstimator(use_mag=True, startup_align_samples=40,
                               startup_timeout_sec=.5, mag_ready_samples=3)
    for k in range(201):
        e.predict_imu(k*.005, (1., 0., 9.81), (0., 0., .5))
    assert e.startup_status == 'timed_out'
    np.testing.assert_allclose(e.q, rotvec_to_quat(np.array([0., 0., .5])), atol=1e-12)
    assert e.v[0] > .9
    for k in range(3):
        e.update_mag(1.+k*.02, (1., 0., 0.))
    assert e._mag_active and not e._flow_updates


def test_disturbance_does_not_rebase_heading_and_tilt_is_preserved():
    e = QuaternionEkfEstimator(use_mag=True, mag_ready_samples=3)
    e.q = rotvec_to_quat(np.array([.32, .5, 0.]))
    R = quat_to_rot(e.q)
    field = R.T @ [1., 0., .2]
    for k in range(3):
        e.update_mag(.02*k, field)
    assert e._mag_active
    before = e.q.copy()
    for k in range(3, 60):
        assert not e.update_mag(k*.02, R.T @ [0., 1., .2])
    assert not e.update_mag(1.2, 2.*field)
    np.testing.assert_array_equal(e.q, before)
    assert not e._mag_active
    for k in range(3):
        accepted = e.update_mag(1.22+.02*k, R.T @ [1., -.09, .2])
        assert accepted == (k == 2)
    assert e._mag_active and np.linalg.norm(e.q-before) > .01
    np.testing.assert_allclose(quat_to_rot(e.q)[2], R[2], atol=1e-12)
    assert np.linalg.eigvalsh(e.P).min() > 0
    assert e._ref_mag_yaw_rad == pytest.approx(0, abs=1e-12)


def test_camera_feedback_tracks_gyro_but_not_injection_jump():
    from hornet_localization.ekf_localization_node import camera_attitude
    target = rotvec_to_quat(np.array([.3, 0., .1]))
    w = np.array([0., 0., 2.])
    actual = camera_attitude(np.array([0., 0., 0., 1.]), -target, w, .04, .01)
    predicted = rotvec_to_quat(w*.04)
    assert abs(np.linalg.norm(actual)-1.) < 1e-12
    assert 2*math.acos(abs(actual @ predicted)) <= .000401


def test_delayed_measurement_at_first_stamp_and_history_boundary():
    e = QuaternionEkfEstimator()
    h = FusionHistory(e, horizon_sec=.125)
    h.predict_imu(0., G, Z)
    h.predict_imu(.0625, G, Z)
    assert h.enqueue('flow', 0., (.1, 0.), np.eye(2)*.01)
    h.predict_imu(.125, G, Z)
    assert e._flow_updates == 1
    h.predict_imu(.1875, G, Z)
    h.predict_imu(.25, G, Z)
    assert not h.enqueue('flow', 0., (0., 0.), np.eye(2))
    assert h.enqueue('flow', .125, (.2, 0.), np.eye(2)*.01)
    h.predict_imu(.3125, G, Z)
    assert e._flow_updates == 2


def test_no_false_alignment_from_acceleration_and_duplicate_stamps():
    e = QuaternionEkfEstimator(startup_align_samples=4, startup_timeout_sec=1.)
    for i in range(10):
        assert e.predict_imu(.01*i, (1., 0., 9.81), Z)
        assert not e.predict_imu(.01*i, G, Z)
    assert e.startup_status == 'preparing'
    for i in range(10, 14):
        e.predict_imu(.01*i, G, Z)
    assert e.startup_status == 'aligned'
    assert e.v[0] > .08


def test_field_dropout_requires_new_clean_sequence():
    e = QuaternionEkfEstimator(use_mag=True, mag_ready_samples=3)
    for i in range(10):
        e.predict_imu(.1*i, G, Z)
        if i < 3:
            e.update_mag(.1*i, (1., 0., .2))
    assert e._ref_mag_yaw_rad is not None and not e._mag_active
    for i in range(3):
        assert e.update_mag(1.0+.02*i, (1., 0., .2)) == (i == 2)
