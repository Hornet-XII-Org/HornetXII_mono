from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def test_conservative_packaged_config_matches_runtime_defaults():
    from hornet_can.runtime import load_config
    path = ROOT/'config'/'bringup.yaml'
    assert path.is_file(), 'packaged conservative config missing'
    cfg = load_config(path)
    assert cfg == load_config()
    assert not cfg['enable_tx'] and not cfg['sensor_protocol_confirmed']
    assert cfg['thrust_limits_n'] == [None]*8


def test_supplied_contract_recommended_config_explicitly_enables_receive_sensors_only():
    from hornet_can.runtime import load_config, validate_config
    import pytest
    cfg = load_config(ROOT/'config'/'receive-v09.yaml')
    assert cfg['sensor_ids'] == [0x21, 0x22, 0x25]
    assert cfg['sensor_protocol_confirmed'] and cfg['publish_can_scalars']
    assert cfg['imu_frame_id'] == 'imu_link'
    assert not cfg['enable_tx'] and not cfg['protocol_confirmed']
    for changes in ({'publish_can_scalars': 'false'}, {'imu_frame_id': ''}, {'imu_frame_id': 0}):
        with pytest.raises(ValueError):
            validate_config(changes)


def test_ament_package_and_launch_install_contract():
    manifest = ROOT/'package.xml'
    assert manifest.is_file(), 'ROS package manifest missing'
    root = ET.parse(manifest).getroot()
    assert root.findtext('name') == 'hornet_can'
    assert root.findtext('export/build_type') == 'ament_python'
    dependencies = {e.text for e in root.findall('exec_depend')}
    assert {'rclpy', 'sensor_msgs', 'std_msgs', 'std_srvs', 'python3-can', 'python3-yaml', 'launch_ros'} <= dependencies
    assert (ROOT/'resource'/'hornet_can').is_file()
    assert (ROOT/'setup.py').is_file() and (ROOT/'setup.cfg').is_file()
    assert (ROOT/'launch'/'bringup.launch.py').is_file()


def test_sensor_only_entrypoint_and_launch_are_packaged():
    assert 'can_sensor_bridge = hornet_can.sensor_ros:main' in (ROOT/'setup.py').read_text()
    assert (ROOT/'launch'/'sensors.launch.py').is_file()


def test_vehicle_entrypoint_and_default_profile_cannot_enable_motion():
    import yaml
    assert 'can_vehicle_bridge = hornet_can.vehicle_ros:main' in (ROOT/'setup.py').read_text()
    assert (ROOT/'launch'/'vehicle.launch.py').is_file()
    parameters = yaml.safe_load((ROOT/'config'/'vehicle.yaml').read_text())['can_vehicle_bridge']['ros__parameters']
    for key in ('enable_tx', 'enable_hardware', 'protocol_confirmed', 'mapping_confirmed'):
        assert parameters[key] is False
    assert parameters['thruster_voltage_v'] == 0.0
