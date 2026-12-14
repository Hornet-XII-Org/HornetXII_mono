"""The sensor-only launch must not start the POR controller or actuators."""
import importlib.util
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from launch import LaunchContext
from launch.actions import DeclareLaunchArgument
from launch_ros.actions import Node
from launch_ros.utilities import evaluate_parameters


PACKAGE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('overrides', [
    {}, {'interface': 'virtual', 'channel': 'bench_can', 'log_directory': '/logs/test'},
])
def test_launch_starts_only_receive_bridge_and_depth_yaw(overrides):
    path = PACKAGE / 'launch' / 'por_sensors.launch.py'
    assert path.is_file(), 'Sensor-only launch is missing'
    spec = importlib.util.spec_from_file_location('por_sensors_launch', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    description = module.generate_launch_description()
    context = LaunchContext()
    context.launch_configurations.update(overrides)
    declarations = [a for a in description.entities if isinstance(a, DeclareLaunchArgument)]
    assert {a.name for a in declarations} == {'interface', 'channel', 'log_directory'}
    for action in declarations:
        action.execute(context)
    nodes = [a for a in description.entities if isinstance(a, Node)]
    assert len(nodes) == 2
    assert len(description.entities) == len(declarations) + len(nodes)
    actual = {}
    for node in nodes:
        executable = node.node_executable
        package = node.node_package
        parameters = {}
        for values in evaluate_parameters(context, node._Node__parameters):
            parameters.update(values)
        actual[(package, executable)] = parameters
    assert set(actual) == {
        ('hornet_can', 'can_sensor_bridge'),
        ('hornet_localization', 'bad_localization'),
    }
    bridge = actual[('hornet_can', 'can_sensor_bridge')]
    assert bridge['interface'] == overrides.get('interface', 'socketcan')
    assert bridge['channel'] == overrides.get('channel', 'can0')
    assert isinstance(bridge['log_directory'], str)
    if 'log_directory' in overrides:
        assert bridge['log_directory'] == overrides['log_directory']
    localizer = actual[('hornet_localization', 'bad_localization')]
    assert localizer['mag_topic'] == '/sensors/magnetic_field'
    assert localizer['pressure_topic'] == '/sensors/depth'
    assert localizer['surface_pressure_topic'] == '/sensors/depth/surface_pressure'
    assert bridge['use_sim_time'] is False
    assert localizer['use_sim_time'] is False


def test_localization_console_entrypoints_have_unique_names(monkeypatch):
    import runpy
    import setuptools

    metadata = {}
    monkeypatch.setattr(setuptools, 'setup', lambda **kwargs: metadata.update(kwargs))
    runpy.run_path(str(PACKAGE / 'setup.py'))
    names = [entry.split('=', 1)[0].strip()
             for entry in metadata['entry_points']['console_scripts']]
    assert len(names) == len(set(names)), 'Duplicate console scripts prevent colcon installation'


def test_manifest_declares_bridge_and_message_filters_dependencies():
    root = ET.parse(PACKAGE / 'package.xml').getroot()
    runtime = {element.text for tag in ('depend', 'exec_depend') for element in root.findall(tag)}
    assert {'hornet_can', 'message_filters', 'launch', 'launch_ros'} <= runtime