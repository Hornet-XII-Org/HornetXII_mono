"""Run inside a sourced ROS environment; never opens a CAN interface."""
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

try:
    import yaml
    from launch import LaunchContext
    from launch_ros.actions import Node
except ModuleNotFoundError:
    LaunchContext = Node = None

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipIf(LaunchContext is None, 'requires a sourced ROS environment and PyYAML')
class StackLaunchTests(unittest.TestCase):
    def test_stack_launches_only_localizer_and_controller(self):
        path = ROOT / 'src/bringup/vehicle_stack.launch.py'
        self.assertTrue(path.is_file(), 'combined launch does not exist')
        spec = importlib.util.spec_from_file_location('stack', path)
        assert spec is not None and spec.loader is not None
        stack = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stack)

        context = LaunchContext()
        context.launch_configurations.update({
            'params_file': str(ROOT / 'src/comms/hornet_can/config/vehicle.yaml'),
        })
        nodes = [a for a in stack.build_stack(context) if isinstance(a, Node)]
        self.assertEqual([n.node_executable for n in nodes],
                         ['lsm6dsv16x_imu', 'bad_localization', 'PIDController'])
        context.launch_configurations['imu_source'] = 'can'
        can_nodes = [a for a in stack.build_stack(context) if isinstance(a, Node)]
        self.assertEqual([n.node_executable for n in can_nodes],
                         ['bad_localization', 'PIDController'])
        self.assertEqual(stack.controller_limit(context.launch_configurations['params_file']), 16.25)

    def test_real_launch_process_cleanup_and_parameter_wiring(self):
        stub = '''#!/usr/bin/env python3
import json, os, pathlib, signal, sys, time, yaml
root = pathlib.Path(os.environ['STACK_TEST_OUTPUT'])
name = pathlib.Path(sys.argv[0]).name
params = {}
for index, arg in enumerate(sys.argv[:-1]):
    if arg == '--params-file':
        for entry in yaml.safe_load(pathlib.Path(sys.argv[index+1]).read_text()).values():
            params.update(entry.get('ros__parameters', {}))
(root / (name + '.json')).write_text(json.dumps(params))
def stop(*args):
    (root / (name + '.stopped')).touch()
    sys.exit(0)
signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)
while True:
    if os.environ.get('STACK_TEST_FAIL') == name and len(list(root.glob('*.json'))) == 3:
        sys.exit(9)
    time.sleep(.02)
'''
        for fail in ('', 'PIDController'):
            with self.subTest(failing_node=fail), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                output = base / 'output'
                output.mkdir()
                packages = (('hornet_localization', 'lsm6dsv16x_imu'),
                            ('hornet_localization', 'bad_localization'),
                            ('auv_controls', 'PIDController'))
                for package, executable in packages:
                    resource = base / 'share/ament_index/resource_index/packages' / package
                    resource.parent.mkdir(parents=True, exist_ok=True)
                    resource.touch()
                    path = base / 'lib' / package / executable
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(stub)
                    path.chmod(0o755)
                env = dict(os.environ, STACK_TEST_OUTPUT=str(output), STACK_TEST_FAIL=fail,
                           AMENT_PREFIX_PATH=str(base) + ':' + os.environ.get('AMENT_PREFIX_PATH', ''))
                config = yaml.safe_load((ROOT / 'src/comms/hornet_can/config/vehicle.yaml').read_text())
                config['can_vehicle_bridge']['ros__parameters'].update(thrust_limits_n=[16.25] * 8)
                config_path = base / 'vehicle.yaml'
                config_path.write_text(yaml.safe_dump(config))
                log = base / 'launch.log'
                with log.open('w') as stream:
                    process = subprocess.Popen(
                        ['ros2', 'launch', str(ROOT / 'src/bringup/vehicle_stack.launch.py'),
                         'params_file:=' + str(config_path)],
                        stdout=stream, stderr=subprocess.STDOUT, env=env, start_new_session=True)
                    try:
                        deadline = time.monotonic() + 15
                        while len(list(output.glob('*.json'))) != 3 and time.monotonic() < deadline:
                            if process.poll() is not None:
                                break
                            time.sleep(.05)
                        self.assertEqual(len(list(output.glob('*.json'))), 3, log.read_text())
                        if not fail:
                            process.send_signal(signal.SIGINT)
                        process.wait(timeout=15)
                        for _, executable in packages:
                            if executable != fail:
                                self.assertTrue((output / (executable + '.stopped')).exists(), log.read_text())
                        localizer = json.loads((output / 'bad_localization.json').read_text())
                        self.assertEqual(localizer['mag_topic'], '/sensors/magnetic_field')
                        self.assertEqual(localizer['pressure_topic'], '/sensors/depth')
                        self.assertEqual(localizer['surface_pressure_topic'], '/sensors/depth/surface_pressure')
                        self.assertIs(localizer['use_imu'], True)
                        self.assertIs(localizer['use_mag_yaw'], False)
                        self.assertIs(localizer['use_mag'], False)
                        self.assertEqual(localizer['imu_topic'], '/sensors/imu_i2c')
                        self.assertEqual(localizer['imu_axes'], '-x,-y,z')
                        imu = json.loads((output / 'lsm6dsv16x_imu.json').read_text())
                        self.assertEqual((imu['i2c_bus'], imu['address'], imu['topic']),
                                         (7, 0x6B, '/sensors/imu_i2c'))
                        controller = json.loads((output / 'PIDController.json').read_text())
                        self.assertEqual(controller['max_thruster_force'], 16.25)
                    finally:
                        if process.poll() is None:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait()


if __name__ == '__main__':
    unittest.main()
