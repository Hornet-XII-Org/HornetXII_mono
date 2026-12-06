import math
import os

import numpy as np
import pytest

from sim_object_detection.detector import (
    Camera, DetectorConfig, FakeDetector, FieldObject, load_field_objects,
    quaternion_to_matrix, rpy_to_matrix)

FIELD_OBJECTS = os.path.join(
    os.path.dirname(__file__), '..', '..', 'sauvc_world', 'config', 'field_objects.yaml')
FRONT = Camera('front', '/objects', (0.145, 0.0, 0.0414), (0.0, 0.5236, 0.0),
               math.radians(90), math.radians(70), 8.0)
BOTTOM = Camera('bottom', '/bottom/objects', (0.0431, 0.051, -0.0095), (0.0, 1.5708, 0.0),
                math.radians(80), math.radians(60), 4.0)
LEVEL = np.eye(3)


def obj(x, y, z, name='thing'):
    return FieldObject(name, 'gate', name + '_01', np.array([x, y, z], dtype=float))


def realistic(objects, **kw):
    cfg = DetectorConfig(realistic=True, cameras=(FRONT, BOTTOM), stddev_base_m=0.0, **kw)
    return FakeDetector(objects, cfg, np.random.default_rng(0))


def test_field_objects_load_both_layouts():
    finals = load_field_objects(FIELD_OBJECTS, 'finals')
    qual = load_field_objects(FIELD_OBJECTS, 'qualification')
    assert len(finals) == 9          # 10 props, the mat is not detectable
    assert {o.object_type for o in finals} == {
        'gate', 'orange_flare', 'yellow_flare', 'red_flare', 'blue_flare', 'red_drum', 'blue_drum'}
    assert [o.instance_id for o in qual] == ['gate_01']
    # Qualification gate: opening centre 0.5 m above the post bottoms.
    np.testing.assert_allclose(qual[0].position, [-14.4, 0.0, -0.5])


def test_center_offset_is_rotated_by_yaw():
    finals = {o.name: o for o in load_field_objects(FIELD_OBJECTS, 'finals')}
    # Gate at (8, -0.5, -2) yaw 90 deg, centre (0.02, 0, 0.75) in its own frame.
    np.testing.assert_allclose(finals['sauvc_gate'].position, [8.0, -0.48, -1.25], atol=1e-6)


def test_unknown_mode_raises():
    with pytest.raises(ValueError):
        load_field_objects(FIELD_OBJECTS, 'semis')


def test_perfect_mode_reports_everything_exactly():
    objects = [obj(5, 0, -1, 'a'), obj(-30, 0, -1, 'b')]  # b is behind and far away
    dets = FakeDetector(objects).detect((0, 0, -1), LEVEL)
    assert [d.obj.name for d in dets] == ['a', 'b']
    np.testing.assert_array_equal(dets[0].position, [5, 0, -1])
    assert dets[0].topic_prefix == '/objects'
    assert dets[1].range_m == pytest.approx(30.0)


def test_front_camera_sees_ahead_not_behind_or_far():
    # Front camera points 30 deg down, so put targets on that line of sight.
    ahead = obj(4, 0, -4 * math.tan(0.5236), 'ahead')
    behind = obj(-4, 0, -2, 'behind')
    far = obj(20, 0, -20 * math.tan(0.5236), 'far')
    dets = realistic([ahead, behind, far]).detect((0, 0, 0), LEVEL)
    assert [(d.obj.name, d.topic_prefix) for d in dets] == [('ahead', '/objects')]


def test_bottom_camera_sees_straight_below():
    dets = realistic([obj(0.05, 0.05, -2.0)]).detect((0, 0, 0), LEVEL)
    assert [d.topic_prefix for d in dets] == ['/bottom/objects']


def test_robot_yaw_changes_what_is_visible():
    target = obj(0, 4, -4 * math.tan(0.5236))      # to the robot's left (+y)
    det = realistic([target])
    assert det.detect((0, 0, 0), LEVEL) == []
    turned_left = rpy_to_matrix(0, 0, math.pi / 2)
    assert len(det.detect((0, 0, 0), turned_left)) == 1


def test_dropout_and_noise():
    target = obj(4, 0, -4 * math.tan(0.5236))
    assert realistic([target], dropout_prob=1.0).detect((0, 0, 0), LEVEL) == []

    cfg = DetectorConfig(realistic=True, cameras=(FRONT,), stddev_base_m=0.1, stddev_per_m=0.05)
    det = FakeDetector([target], cfg, np.random.default_rng(1))
    samples = np.array([det.detect((0, 0, 0), LEVEL)[0].position for _ in range(4000)])
    expected_sigma = 0.1 + 0.05 * np.linalg.norm(target.position)
    np.testing.assert_allclose(samples.mean(axis=0), target.position, atol=0.03)
    np.testing.assert_allclose(samples.std(axis=0), expected_sigma, rtol=0.05)


def test_realistic_without_cameras_is_rejected():
    with pytest.raises(ValueError):
        FakeDetector([], DetectorConfig(realistic=True))


def test_quaternion_matches_rpy():
    yaw = 0.7
    q = (0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2))
    np.testing.assert_allclose(quaternion_to_matrix(*q), rpy_to_matrix(0, 0, yaw), atol=1e-12)
