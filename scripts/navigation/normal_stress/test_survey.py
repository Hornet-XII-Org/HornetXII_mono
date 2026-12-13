"""Fast offline checks for survey geometry and drift reconstruction."""
import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from course import DISTANCE, XY, YAW, Z, SPEED, CURVATURE
from plot import continuous, integrate


def test_pool_clearance_and_direction():
    assert XY[:, 0].min() > -5.7+1.
    assert XY[:, 0].max() < 25.-1.
    assert np.max(abs(XY[:, 1])) < 12.5-1.
    assert np.all((-1.0 < Z) & (Z < -.6))
    assert np.all((SPEED > 0) & (SPEED < .4))
    assert max(abs(SPEED*CURVATURE)) < .23
    tangent = np.diff(XY, axis=0)
    assert np.linalg.norm(tangent, axis=1).sum() == pytest.approx(50., abs=.001)
    np.testing.assert_allclose(tangent/np.diff(DISTANCE)[:, None],
                               np.c_[np.cos(YAW[:-1]), np.sin(YAW[:-1])], atol=.005)


def test_enu_left_and_forward_nonuniform_clock():
    times = np.array([0., .013, .1, 1.])
    v = np.tile([.3, .02], (4, 1))
    offset = [2., -1.]
    xy = integrate(times, v, np.full(4, np.pi/2), offset)
    np.testing.assert_allclose(xy, offset + times[:, None]*[-.02, .3])
    with pytest.raises(ValueError):
        integrate(times[::-1], v, np.zeros(4), offset)


def test_dead_reckoning_keeps_bias_and_wraps_heading():
    t = np.linspace(0, 100, 10001)
    yaw = np.angle(np.exp(1j*2*np.pi*t/100.))
    v = np.c_[np.full(len(t), .5), np.zeros(len(t))]
    np.testing.assert_allclose(integrate(t, v, yaw, [0, 0])[-1], 0., atol=1.e-10)
    np.testing.assert_allclose(integrate(t, v, yaw*0, [0, 0])[-1], [50., 0.])
    q = Rotation.from_euler('z', yaw).as_quat()
    q[::3] *= -1.
    q = continuous(q)
    assert ((q[1:]*q[:-1]).sum(axis=1) > .999).all()
