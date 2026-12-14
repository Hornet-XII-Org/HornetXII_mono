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
    assert len(finals) == 9          # 11 props; the mat and starting zone are not detectable
    assert {o.object_type for o in finals} == {
        'gate', 'orange_flare', 'yellow_flare', 'red_flare', 'blue_flare', 'red_drum', 'blue_drum'}
    assert [o.instance_id for o in qual] == ['gate_01']
    # Qualification gate: opening centre 0.5 m above the post bottoms.
    np.testing.assert_allclose(qual[0].position, [-14.4, 0.0, -0.5])


SAUVC_WORLD = os.path.join(os.path.dirname(FIELD_OBJECTS), '..')


def raw_layouts():
    import yaml
    with open(FIELD_OBJECTS) as f:
        return yaml.safe_load(f)


def test_arena_contains_the_finals_props_unchanged():
    layouts = raw_layouts()
    by_name = {o['name']: o for o in layouts['arena']}
    for prop in layouts['finals']:
        assert by_name.get(prop['name']) == prop, f"arena drifted from finals: {prop['name']}"


def test_arena_has_three_qualification_gates_in_three_lanes():
    layouts = raw_layouts()
    gates = [o for o in layouts['arena'] if o['model'] == 'qualification_gate']
    assert sorted(g['y'] for g in gates) == [-10.0, 0.0, 10.0]
    assert {g['x'] for g in gates} == {-14.4}
    # The middle gate is the single gate of the qualification layout.
    middle = next(g for g in gates if g['y'] == 0.0)
    single = layouts['qualification'][0]
    for key in ('x', 'y', 'z', 'yaw', 'center'):
        assert middle[key] == single[key]
    # auv_navigation reads the qualification layout and wants exactly one gate.
    assert len(layouts['qualification']) == 1


def test_arena_has_surfacing_square_at_the_surface_and_not_detectable():
    square = [o for o in raw_layouts()['arena'] if o['model'] == 'surfacing_square']
    assert len(square) == 1
    assert square[0]['z'] == 0.0
    assert 'object_type' not in square[0]


def test_finals_starting_zone_floats_against_the_south_wall_around_the_spawn():
    zone = [o for o in raw_layouts()['finals'] if o['model'] == 'starting_zone']
    assert len(zone) == 1
    zone = zone[0]
    assert zone['z'] == 0.0
    assert 'object_type' not in zone
    # 140 x 140 cm frame, south edge on the south wall (y = -12.5).
    assert zone['y'] - 0.7 == pytest.approx(-12.5)
    # Same spot as the finals robot spawn in sauvc.launch.py.
    with open(os.path.join(SAUVC_WORLD, 'launch', 'sauvc.launch.py')) as f:
        assert '\'finals\': ("10.5", "-11.8"' in f.read()
    assert (zone['x'], zone['y']) == (10.5, -11.8)


def test_arena_detectable_props_have_unique_identities():
    arena = load_field_objects(FIELD_OBJECTS, 'arena')   # raises on duplicate instance_id
    assert len(arena) == 12                              # 9 finals props + 3 qualification gates
    gates = [o for o in arena if o.object_type == 'gate']
    assert sorted(o.instance_id for o in gates) == [
        'gate_01', 'qualification_gate_01', 'qualification_gate_02', 'qualification_gate_03']


def test_every_layout_has_unique_entity_names_and_installed_models():
    with open(os.path.join(SAUVC_WORLD, 'setup.py')) as f:
        setup_py = f.read()
    for mode, props in raw_layouts().items():
        names = [o['name'] for o in props]
        assert len(set(names)) == len(names), f'duplicate Gazebo entity name in {mode}'
        for o in props:
            sdf = os.path.join(SAUVC_WORLD, 'models', o['model'], 'model.sdf')
            assert os.path.isfile(sdf), f"{mode}: missing {sdf}"
            assert f"models/{o['model']}/model.sdf" in setup_py, (
                f"{o['model']} is not installed by sauvc_world/setup.py")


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
