"""Inspect boot units and exercise wrapper dry-run; never run CAN setup."""
import configparser
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

DIRECTORY = Path(__file__).parent / 'systemd'


class BootServiceTests(unittest.TestCase):
    def test_can_setup_is_root_oneshot_without_restart_or_stop_reset(self):
        unit = configparser.ConfigParser(interpolation=None)
        self.assertTrue(unit.read(DIRECTORY / 'hornet-can-setup.service'))
        service = unit['Service']
        self.assertEqual(service['Type'], 'oneshot')
        self.assertEqual(service['RemainAfterExit'], 'yes')
        self.assertNotIn('Restart', service)
        self.assertNotIn('ExecStop', service)
        self.assertEqual(service['ExecStart'], '/usr/bin/bash /usr/local/libexec/hornet-can-setup normal')

    def test_bridge_is_ordered_unprivileged_and_gracefully_stopped(self):
        unit = configparser.ConfigParser(interpolation=None, strict=False)
        self.assertTrue(unit.read(DIRECTORY / 'hornet-bridge.service'))
        self.assertEqual(unit['Unit']['Requires'], 'hornet-can-setup.service')
        self.assertIn('hornet-can-setup.service', unit['Unit']['After'])
        self.assertEqual(unit['Service']['User'], 'hornetxii')
        self.assertEqual(unit['Service']['KillSignal'], 'SIGINT')
        self.assertEqual(unit['Service']['Restart'], 'on-failure')

    def test_wrapper_enables_hardware_tx_and_led_without_controller_or_arm(self):
        template = DIRECTORY.parents[1] / 'comms/hornet_can/config/vehicle.yaml'
        result = subprocess.run(['bash', str(DIRECTORY / 'start-bridge.sh'), '--dry-run'],
                                text=True, capture_output=True, cwd='/',
                                env=dict(os.environ, HORNET_PARAMS_FILE=str(template)))
        self.assertEqual(result.returncode, 0, result.stderr)
        args = shlex.split(result.stdout)
        self.assertEqual(args[:4], ['ros2', 'launch', 'hornet_can', 'vehicle.launch.py'])
        self.assertIn('enable_tx:=true', args)
        self.assertIn('led_enabled:=true', args)
        self.assertIn('ignore_servo_stale:=true', args)
        self.assertNotIn('PIDController', args)
        self.assertNotIn('arm', args)

    def test_hardware_service_does_not_fall_back_to_unreviewed_template(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home)
            env.pop('HORNET_PARAMS_FILE', None)
            result = subprocess.run(['bash', str(DIRECTORY / 'start-bridge.sh'), '--dry-run'],
                                    text=True, capture_output=True, env=env)
        self.assertEqual(result.returncode, 2)
        self.assertIn('Vehicle YAML not readable', result.stderr)


if __name__ == '__main__':
    unittest.main()
