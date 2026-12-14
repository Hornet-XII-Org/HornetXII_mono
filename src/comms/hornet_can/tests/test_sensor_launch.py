"""Evaluate the installed-launch contract without opening CAN or starting nodes."""
import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(importlib.util.find_spec('launch_ros') is None,
                                reason='requires ROS 2 launch_ros')


@pytest.mark.parametrize('overrides', [
    {},
    {'interface': 'virtual', 'channel': '123', 'mag_frame_id': 'false',
     'log_directory': '/logs/sensor: raw'},
    {'led_enabled': 'true'},
])
def test_sensor_launch_is_receive_only_and_keeps_arguments_as_strings(overrides):
    from launch import LaunchContext
    from launch.actions import DeclareLaunchArgument
    from launch_ros.actions import Node
    from launch_ros.utilities import evaluate_parameters

    path = Path(__file__).resolve().parents[1] / 'launch' / 'sensors.launch.py'
    spec = importlib.util.spec_from_file_location('sensor_launch', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    description = module.generate_launch_description()
    context = LaunchContext()
    context.launch_configurations.update(overrides)
    declarations = [action for action in description.entities if isinstance(action, DeclareLaunchArgument)]
    for declaration in declarations:
        declaration.execute(context)
    nodes = [action for action in description.entities if isinstance(action, Node)]
    assert len(nodes) == 1
    assert len(description.entities) == len(declarations) + 1
    assert nodes[0].node_package == 'hornet_can'
    assert nodes[0].node_executable == 'can_sensor_bridge'
    parameters = {}
    for values in evaluate_parameters(context, nodes[0]._Node__parameters):
        parameters.update(values)
    assert parameters['use_sim_time'] is False
    assert parameters['led_enabled'] is (overrides.get('led_enabled', 'false') == 'true')
    for declaration in declarations:
        if declaration.name == 'led_enabled':
            continue
        assert isinstance(parameters[declaration.name], str)
        assert parameters[declaration.name] == context.launch_configurations[declaration.name]