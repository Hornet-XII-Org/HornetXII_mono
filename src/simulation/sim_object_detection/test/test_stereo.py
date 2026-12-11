"""Fake stereo pixels must round-trip through PL's real triangulation code.

Runs without ROS: hornet_depth.geometry and hornet_front_camera.models have no
ROS imports. Without an installed workspace, the source tree is used instead.
"""
import math
import os
import sys
import xml.etree.ElementTree as ET

import numpy as np
import pytest

SRC = os.path.join(os.path.dirname(__file__), '..', '..', '..')
try:
    from hornet_depth.geometry import StereoGeometry, transform_estimate
    from hornet_front_camera.models import CameraModel, validate_pair
except ImportError:
    sys.path[:0] = [os.path.join(SRC, 'pnl', 'front_camera'), os.path.join(SRC, 'pnl', 'depth_estimation')]
    from hornet_depth.geometry import StereoGeometry, transform_estimate
    from hornet_front_camera.models import CameraModel, validate_pair

from sim_object_detection.detector import (  # noqa: E402
    DetectorConfig, FakeDetector, FieldObject, StereoDetection, StereoRig, matrix_to_quaternion,
    rpy_to_matrix)

CALIB = os.path.join(SRC, 'pnl', 'front_camera', 'config', 'sim')
URDF = os.path.join(SRC, 'simulation', 'assembly_software_test', 'urdf', 'assembly_software_test.urdf')
LEFT = CameraModel.load(os.path.join(CALIB, 'left.yaml'))
RIGHT = CameraModel.load(os.path.join(CALIB, 'right.yaml'))
GEOMETRY = StereoGeometry(LEFT, RIGHT)
MOUNT_XYZ = (0.145079738963702, 0.0599997318570378, 0.0414290839752857)
MOUNT_RPY = (0.0, 0.523598775598303, 0.0)


def rig(**kw):
    return StereoRig(MOUNT_XYZ, MOUNT_RPY, LEFT.p, RIGHT.p, LEFT.width, LEFT.height, **kw)


def gate(x, y, z):
    return FieldObject('gate', 'gate', 'gate_01', np.array([x, y, z], dtype=float))


def triangulate_to_map(det, robot_position, robot_rotation, stereo):
    estimate = GEOMETRY.estimate(det.pixels[:2], det.pixels[2:], det.pixel_stddev)
    r, t = stereo.optical_pose_in_map(robot_position, robot_rotation)
    xyz, _ = transform_estimate(estimate, t, matrix_to_quaternion(r))
    return xyz, estimate


def test_sim_calibration_matches_urdf_and_gazebo_camera():
    joints = {j.get('name'): j for j in ET.parse(URDF).getroot().iter('joint')}
    y = [float(joints[f'front_camera_{s}_joint'].find('origin').get('xyz').split()[1])
         for s in ('left', 'right')]
    assert validate_pair(LEFT, RIGHT) == pytest.approx(y[0] - y[1], abs=1e-6)
    # Gazebo pinhole: 640 px wide, horizontal_fov 1.05 rad (hornet.urdf.xacro defaults).
    assert LEFT.p[0, 0] == pytest.approx(320 / math.tan(1.05 / 2))
    left_xyz = joints['front_camera_left_joint'].find('origin')
    np.testing.assert_allclose([float(v) for v in left_xyz.get('xyz').split()], MOUNT_XYZ)
    np.testing.assert_allclose([float(v) for v in left_xyz.get('rpy').split()], MOUNT_RPY)


@pytest.mark.parametrize('yaw', [0.0, 0.7, -2.0])
def test_noise_free_pixels_triangulate_back_to_the_true_position(yaw):
    stereo = rig(pixel_stddev=1e-9)
    robot_rotation = rpy_to_matrix(0.05, -0.03, yaw)
    robot_position = np.array([2.0, -1.0, -1.0])
    # 4 m ahead of the robot and ~2 m lower: inside the 30-degree-down view.
    target = robot_position + robot_rotation @ np.array([4.0, 0.3, -2.0])
    cfg = DetectorConfig(realistic=True, stereo=stereo)
    [det] = FakeDetector([gate(*target)], cfg, np.random.default_rng(0)).detect(
        robot_position, robot_rotation)
    assert isinstance(det, StereoDetection) and det.source == 'object_detection'
    xyz, estimate = triangulate_to_map(det, robot_position, robot_rotation, stereo)
    np.testing.assert_allclose(xyz, target, atol=1e-6)
    assert estimate.reprojection_rms_px < 1e-3


def test_left_right_pixels_are_a_rectified_pair():
    pixels = rig().project(np.array([3.0, 0.0, -1.5]))
    assert pixels is not None
    u_l, v_l, u_r, v_r = pixels
    assert v_l == pytest.approx(v_r)                  # same row
    depth = LEFT.p[0, 0] * 0.12 / (u_l - u_r)         # Z = f * B / disparity
    assert 2.0 < depth < 4.0


def test_out_of_view_out_of_range_and_one_eye_only_are_not_seen():
    stereo = rig()
    assert stereo.project(np.array([-3.0, 0.0, 0.0])) is None     # behind
    assert stereo.project(np.array([3.0, 0.0, 3.0])) is None      # above the tilted view
    assert stereo.project(np.array([20.0, 0.0, -10.0])) is None   # beyond max_range
    # Near the left edge of the left image, only the left camera sees it.
    point = np.array([1.0, 0.62, -0.5])
    r, t = stereo.optical_from_base()
    p = r @ point + t
    u_left = (LEFT.p @ np.append(p, 1))[:2] / (LEFT.p @ np.append(p, 1))[2]
    u_right = (RIGHT.p @ np.append(p, 1))[:2] / (RIGHT.p @ np.append(p, 1))[2]
    assert 0 <= u_left[0] < 640 and u_right[0] < 0
    assert stereo.project(point) is None


def test_stereo_error_grows_with_range():
    stereo = rig(pixel_stddev=1.0, max_range=12.0)
    robot_position, level = np.zeros(3), np.eye(3)
    rng = np.random.default_rng(1)

    def rms_error(ahead):
        target = np.array([ahead, 0.0, -ahead * math.tan(math.radians(30))])
        detector = FakeDetector([gate(*target)], DetectorConfig(realistic=True, stereo=stereo), rng)
        errors = []
        for _ in range(300):
            for det in detector.detect(robot_position, level):
                try:
                    xyz, _ = triangulate_to_map(det, robot_position, level, stereo)
                except ValueError:  # depth node gates (e.g. reprojection) reject it
                    continue
                errors.append(np.linalg.norm(xyz - target))
        return math.sqrt(np.mean(np.square(errors)))

    near, far = rms_error(1.5), rms_error(8.0)
    assert near < 0.1
    assert far > 10 * near    # error ~ range squared


def test_each_source_is_an_independent_observation_and_drops_out():
    stereo = rig(sources=('object_detection', 'color_threshold'))
    target = np.array([3.0, 0.0, -1.7])
    dets = FakeDetector([gate(*target)], DetectorConfig(realistic=True, stereo=stereo),
                        np.random.default_rng(0)).detect(np.zeros(3), np.eye(3))
    assert [d.source for d in dets] == ['object_detection', 'color_threshold']
    assert not np.allclose(dets[0].pixels, dets[1].pixels)
    none = FakeDetector([gate(*target)], DetectorConfig(realistic=True, stereo=stereo, dropout_prob=1.0),
                        np.random.default_rng(0)).detect(np.zeros(3), np.eye(3))
    assert none == []


def test_stereo_requires_realistic_mode():
    with pytest.raises(ValueError):
        FakeDetector([], DetectorConfig(realistic=False, stereo=rig()))


def test_matrix_to_quaternion_round_trip():
    from sim_object_detection.detector import quaternion_to_matrix
    for rpy in [(0, 0, 0), (0.3, -1.2, 2.9), (math.pi, 0, 0), (0, 0, -math.pi + 1e-3)]:
        r = rpy_to_matrix(*rpy)
        np.testing.assert_allclose(quaternion_to_matrix(*matrix_to_quaternion(r)), r, atol=1e-9)
