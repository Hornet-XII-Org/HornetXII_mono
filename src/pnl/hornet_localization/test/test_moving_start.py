"""Relative yaw, delayed aids and readiness of the Hornet startup path."""
import math
import numpy as np
import pytest

from hornet_localization.ekf_estimator import QuaternionEkfEstimator, quat_to_rot, rotvec_to_quat, quat_mul
from hornet_localization.fusion_history import FusionHistory
from hornet_localization.moving_start import MovingStart, rotation_error


def sample(t, tilt):
    pitch = .05*math.sin(1.3*t) if tilt else 0.
    roll = .04*math.sin(1.5*t) if tilt else 0.
    angles = np.array([roll, pitch, math.radians(.5)*t])
    q = np.array([0., 0., 0., 1.])
    for v in np.diag(angles)[::-1]:
        q = quat_mul(q, rotvec_to_quat(v))
    return q


def run(tilt=False, fault=None):
    e = QuaternionEkfEstimator(use_mag=True, moving_start=True, hold_vertical_zero=False,
                               gravity_mps2=9.8, gyro_noise_std=.005, accel_noise_std=.05,
                               gyro_bias_init_std=.01222, mag_yaw_noise_std=.015)
    h = FusionHistory(e)
    start = MovingStart(3., 6)
    try:
        for i in range(401):
            t = i*.01
            q = sample(t, tilt)
            r = quat_to_rot(q)
            omega = rotation_error(sample(t-.0001, tilt), sample(t+.0001, tilt))/.0002
            if i % 2 == 0:
                m = np.array([-3.e-5, 1.e-7, 1.2e-5])
                if fault == 'disturbance' and i % 4 == 0:
                    m = np.array([0., 3.e-5, 1.2e-5])
                if fault != 'missing':
                    h.enqueue('mag', t, r.T @ m)
                h.enqueue('depth', t, 1., 1.e-5)
            if i % 5 == 0 and fault != 'flow':
                h.enqueue('flow', t, (0., 0.), np.eye(2)*.02**2)
            h.predict_imu(t, r.T @ [0., 0., 9.8], omega+[0., 0., math.radians(.5)])
            if i == 0:
                np.testing.assert_array_equal(e.q, [0., 0., 0., 1.])
            if e.startup_status == 'collecting':
                start.poll(h)
                if start.future:
                    start.future.result(timeout=10.)
            assert e._last_imu_sec == t
        return e, h
    finally:
        start.close()


@pytest.mark.parametrize('tilt', [False, True])
def test_moving_yaw_with_bias(tilt):
    e, h = run(tilt)
    assert e.startup_status == 'ready'
    print('yaw error, bg', np.degrees(rotation_error(e.q, sample(4., tilt))), np.degrees(e.bg))
    assert np.linalg.norm(rotation_error(e.q, sample(4., tilt))) < math.radians(.16)
    assert abs(math.degrees(e.bg[2])-.5) < .05
    assert e._flow_updates == 81
    assert e.flow_streak == 81
    assert not h.enqueue('flow', 4., (0., 0.), np.eye(2))
    joint = np.empty((16, 16))
    joint[:15, :15] = e.P
    joint[15, :] = joint[:, 15] = e.reference_cov
    assert np.linalg.eigvalsh(joint).min() > 0
    assert len(h.times) < 30


@pytest.mark.parametrize('fault', ['missing', 'disturbance', 'flow'])
def test_unsupported_startup_keeps_propagating(fault):
    e, _ = run(fault=fault)
    assert e.startup_status == 'collecting'
    assert not e._mag_active
    assert e._last_imu_sec == 4.
    assert e.q[2] > .02


@pytest.mark.parametrize('delay', [0., 5., 9.9, 10.1, 11., 30.])
@pytest.mark.parametrize('degrees', [-5., 5.])
def test_delayed_flow_does_not_rebase_blind_travel(delay, degrees):
    e = QuaternionEkfEstimator(
        use_mag=True, moving_start=True, hold_vertical_zero=False, gravity_mps2=9.8,
        gyro_noise_std=.005, accel_noise_std=.05, gyro_bias_init_std=.01222,
        accel_bias_init_std=.25, mag_yaw_noise_std=.015)
    h, start = FusionHistory(e), MovingStart(3., 6)
    a = math.radians(degrees)
    tilt = quat_mul(rotvec_to_quat(np.array([0., -a, 0.])),
                    rotvec_to_quat(np.array([a, 0., 0.])))
    omega = math.radians(.5)
    mag = [3.e-5, 0., 3.e-5*math.tan(math.radians(50.8))]
    previous, ready = -1., None
    try:
        for k in range(round((delay+5.)*100)+1):
            t = k/100.
            q = quat_mul(rotvec_to_quat(np.array([0., 0., omega*t])), tilt)
            r = quat_to_rot(q)
            if k % 2 == 0:
                h.enqueue('mag', t, r.T @ mag)
                h.enqueue('depth', t, 1., .00286**2)
            if k % 5 == 0 and t >= delay:
                h.enqueue('flow', t, (0., 0.), np.eye(2)*.025**2)
            assert h.predict_imu(t, r.T @ [0., 0., 9.8]+[.196, -.196, .196],
                                 r.T @ [0., 0., omega]+[.00873, -.00873, .00873])
            if e.startup_status == 'collecting':
                done = start.poll(h)
                if start.future:
                    prefix = [x for x in h.accepted_flow
                              if h.times[0] < x < t-h.horizon]
                    assert len(prefix) >= start.streak
                    assert prefix[-1]-prefix[0] >= start.flow_span-1e-9
                    start.future.result(timeout=10.)
                if done:
                    ready = t
                    assert t >= delay + start.flow_span + h.horizon
                    assert np.linalg.norm(e.p[:2]) < .5
            assert previous < e._last_imu_sec == t
            previous = t
        print('delay, tilt, ready, position_degraded, trimmed, XY:', delay, degrees,
              ready, e.position_degraded, h.trimmed_during_startup, np.linalg.norm(e.p[:2]))
        if delay:
            assert ready is None and e.startup_status == 'collecting'
            assert e.position_degraded and 'degraded' in start.reason
            if delay >= 9.9:
                assert h.trimmed_during_startup and h.times[0] > 0
                assert h.states[0]['P'][8, 8] > 1.e-12
        else:
            assert ready and not e.position_degraded
            assert e.startup_status == 'ready'
    finally:
        start.close()


def test_solved_prefix_needs_accepted_span_not_queued_tail():
    from hornet_localization.moving_start import flow_window
    e = QuaternionEkfEstimator(use_mag=True, moving_start=True)
    h, start = FusionHistory(e), MovingStart(3., 6)
    try:
        for k in range(342):
            t = k*.01
            if k % 2 == 0:
                h.enqueue('mag', t, [3.e-5, 0., 1.e-5])
            if k % 5 == 0:
                # One early fix bounds position. Most queued fixes are invalid.
                valid = k == 0 or k >= 315
                h.enqueue('flow', t, (0., 0.), np.eye(2)*(.001 if valid else -1))
            h.predict_imu(t, [0., 0., 9.81], [0., 0., 0.])
        assert e.flow_streak >= 6 and not e.position_degraded
        assert not start.poll(h) and start.future is None
        assert start.reason == 'flow span in startup window'
        stamps = [k/10 for k in range(13)]
        assert flow_window(stamps, 0., 1.2, 6, 1.)
        assert not flow_window(stamps, .5, 1.2, 6, 1.)  # reset in window
        assert not flow_window(stamps[:5]+stamps[8:], 0., 1.2, 6, 1.)  # gap
    finally:
        start.close()


def test_reset_while_worker_is_running():
    from threading import Event
    e = QuaternionEkfEstimator(use_mag=True, moving_start=True)
    h, start = FusionHistory(e), MovingStart(3., 6)
    started, release = Event(), Event()

    def worker():
        started.set()
        release.wait(5.)
        return e, 'ready', 0.

    try:
        h.predict_imu(12., [0., 0., 9.81], [0., 0., 0.])
        start.worker_epoch = h.epoch
        old = start.future = start.pool.submit(worker)
        assert started.wait(2.)
        h.reset()
        h.predict_imu(.01, [0., 0., 9.81], [0., 0., 0.])
        assert not start.poll(h) and start.future is None
        release.set()
        old.result(timeout=2.)
        assert h.times == [.01] and e.startup_status == 'collecting'
        assert not h.trimmed_during_startup and not e.position_degraded
    finally:
        release.set()
        start.close()


def test_catchup_failure_is_transactional():
    from copy import deepcopy
    from hornet_localization.moving_start import readiness_error
    e = QuaternionEkfEstimator(use_mag=True, moving_start=True)
    h = FusionHistory(e)
    for k in range(41):
        h.predict_imu(k/100., [0., 0., 9.81], [0., 0., 0.])
    candidate = deepcopy(e)
    candidate.__dict__.update(deepcopy(h.states[10]))
    candidate.startup_status = 'ready'
    candidate._mag_locked = True
    candidate._last_mag_sec = candidate._last_mag_seen = .1
    candidate._last_flow_sec = .1
    candidate.flow_streak = 6
    candidate._ref_mag_yaw_rad = 0.
    candidate.P[6, 6] = candidate.P[7, 7] = .001
    candidate.P[11, 11] = .1*candidate._bg_init_var
    candidate.reference_cov = np.zeros(16)
    candidate.reference_cov[-1] = .01
    candidate.P = np.diag(np.diag(candidate.P))
    assert not readiness_error(candidate, 6)
    candidate.reference_cov[0] = 1.
    assert readiness_error(candidate, 6) == 'joint covariance'
    candidate.reference_cov[0] = 0.
    before = e.P.copy()
    assert h.handoff(candidate, lambda x: readiness_error(x, 6)) == 'fresh accepted flow streak'
    assert e.startup_status == 'collecting' and len(h.times) == 41
    np.testing.assert_array_equal(e.P, before)
