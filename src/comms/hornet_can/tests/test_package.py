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
