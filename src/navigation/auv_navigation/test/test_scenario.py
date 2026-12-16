import copy
import math
from pathlib import Path

import pytest
import yaml

from auv_navigation.mission import Gate, Pose, qualification
from auv_navigation.scenario import gate_parameters, lane_gate_id, load_gate_parameters


COURSE = Path(__file__).resolve().parents[3]/'simulation/sauvc_world'


def test_gate_matches_actual_qualification_layout_and_inner_opening():
    params = load_gate_parameters(COURSE/'config/field_objects.yaml', COURSE/'models')
    assert params['gate_pose'] == pytest.approx([-14.4, 0.0, -0.5, 0.0])
    # 1.5 m outer span minus the two 4 cm posts, not a 1.5 m clear opening.
    assert params['gate_width'] == pytest.approx(1.42)
    assert params['gate_height'] == pytest.approx(1.0)
    assert params['gate_thickness'] == pytest.approx(0.04)
    gate = Gate(Pose(*params['gate_pose']), width=params['gate_width'],
                height=params['gate_height'], thickness=params['gate_thickness'],
                vehicle_length=0.75, vehicle_width=0.6, vehicle_height=0.5)
    route = qualification(Pose(-24.4, 0.2, -0.1, 0.2), gate)
    assert route[3].pose.x == pytest.approx(-13.4)
    assert route[-1].pose.x == pytest.approx(-15.9)
    assert all(not gate.clearance_error(w.pose) for w in route)


def test_changed_and_rotated_gate_uses_model_center_offset():
    layout = yaml.safe_load((COURSE/'config/field_objects.yaml').read_text())
    item = layout['qualification'][0]
    item.update(x=-13.0, y=2.0, yaw=math.pi/2, center=[0.2, 0.1, 0.5])
    model = (COURSE/'models/qualification_gate/model.sdf').read_text()
    params = gate_parameters(layout, model)
    assert params['gate_pose'] == pytest.approx([-13.1, 2.2, -0.5, math.pi/2])


@pytest.mark.parametrize('count', [0, 2])
def test_missing_or_ambiguous_gate_is_rejected(count):
    layout = yaml.safe_load((COURSE/'config/field_objects.yaml').read_text())
    layout['qualification'] = [copy.deepcopy(layout['qualification'][0]) for _ in range(count)]
    with pytest.raises(ValueError, match='exactly one'):
        gate_parameters(layout, (COURSE/'models/qualification_gate/model.sdf').read_text())


def test_inconsistent_center_is_rejected_instead_of_using_wrong_clearance():
    layout = yaml.safe_load((COURSE/'config/field_objects.yaml').read_text())
    layout['qualification'][0]['center'][2] = 0.7
    with pytest.raises(ValueError, match='vertical opening center'):
        gate_parameters(layout, (COURSE/'models/qualification_gate/model.sdf').read_text())


@pytest.mark.parametrize('lane, y', [(1, -10.0), (2, 0.0), (3, 10.0)])
def test_arena_lane_selects_that_lanes_gate(lane, y):
    params = load_gate_parameters(COURSE/'config/field_objects.yaml', COURSE/'models', lane)
    assert params['gate_pose'] == pytest.approx([-14.4, y, -0.5, 0.0])
    assert params['gate_width'] == pytest.approx(1.42)
    assert params['gate_height'] == pytest.approx(1.0)


def test_arena_lane_starts_match_the_simulator():
    # sauvc.launch.py start:=qualification_<lane> puts the robot 10 m before that gate.
    launch = (COURSE/'launch/sauvc.launch.py').read_text()
    for lane, y in ((1, '-10'), (2, '0'), (3, '10')):
        assert f"'qualification_{lane}': (\"-24.4\", \"{y}\"" in launch
        params = load_gate_parameters(COURSE/'config/field_objects.yaml', COURSE/'models', lane)
        gate = Gate(Pose(*params['gate_pose']), width=params['gate_width'],
                    height=params['gate_height'], thickness=params['gate_thickness'],
                    vehicle_length=0.75, vehicle_width=0.6, vehicle_height=0.5)
        route = qualification(Pose(-24.4, float(y), -0.1, 0.0), gate)
        assert all(not gate.clearance_error(w.pose) for w in route)
        assert all(w.pose.y == pytest.approx(float(y)) for w in route)


@pytest.mark.parametrize('lane', [0, 4, '1'])
def test_unknown_lane_is_rejected(lane):
    with pytest.raises(ValueError, match='lane must be'):
        lane_gate_id(lane)


def test_missing_arena_lane_gate_is_rejected():
    layout = yaml.safe_load((COURSE/'config/field_objects.yaml').read_text())
    layout['arena'] = [o for o in layout['arena'] if o.get('instance_id') != 'qualification_gate_03']
    with pytest.raises(ValueError, match='Arena lane 3'):
        gate_parameters(layout, (COURSE/'models/qualification_gate/model.sdf').read_text(), 3)
