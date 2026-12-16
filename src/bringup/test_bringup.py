"""Hardware-free tests for the control-only bringup entry point."""
from pathlib import Path
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class BringupScriptTests(unittest.TestCase):
    def run_script(self, *args, home=None):
        env = dict(os.environ)
        if home is not None:
            env['HOME'] = str(home)
        return subprocess.run(['bash', str(ROOT / 'bringup.sh'), *args],
                              cwd='/', env=env, text=True, capture_output=True)

    def test_default_dry_run_launches_control_stack_only(self):
        with tempfile.TemporaryDirectory() as home:
            result = self.run_script('--dry-run', home=home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('vehicle_stack.launch.py', result.stdout)
        self.assertNotIn('enable_tx', result.stdout)
        self.assertNotIn('service call', result.stdout)

    def test_explicit_params_path_with_spaces_is_preserved(self):
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / 'vehicle settings.yaml'
            config.write_text('can_vehicle_bridge: {}\n')
            result = self.run_script('--params', str(config), '--dry-run', home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = shlex.split(result.stdout)
            self.assertIn('params_file:=' + str(config), args)

    def test_bad_arguments_fail_without_launching(self):
        for args in (('--params',), ('--unknown',), ('--hardware',), ('--params', '/nonexistent.yaml')):
            with self.subTest(args=args):
                self.assertEqual(self.run_script(*args).returncode, 2)

    def test_help_needs_no_ros(self):
        result = self.run_script('--help')
        self.assertEqual(result.returncode, 0)
        self.assertIn('Never launches a second CAN bridge', result.stdout)

    def test_normal_entry_sources_overlay_and_execs_ros2(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / 'checkout with spaces'
            (checkout / 'install').mkdir(parents=True)
            (checkout / 'bin').mkdir()
            shutil.copy2(ROOT / 'bringup.sh', checkout / 'bringup.sh')
            config = checkout / 'vehicle.yaml'
            config.write_text('can_vehicle_bridge: {}\n')
            (checkout / 'install/setup.bash').write_text(
                'export BRINGUP_TEST_SOURCED=yes\nexport PATH="$ROOT/bin:$PATH"\n')
            ros2 = checkout / 'bin/ros2'
            ros2.write_text('#!/usr/bin/env bash\nprintf "overlay=%s\\n" "$BRINGUP_TEST_SOURCED"\n'
                            'printf "%s\\n" "$@"\nexit 7\n')
            ros2.chmod(0o755)
            result = subprocess.run(['bash', str(checkout / 'bringup.sh'), '--params', str(config)],
                                    cwd='/', text=True, capture_output=True)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertIn('overlay=yes', result.stdout)
            self.assertIn(str(checkout / 'src/bringup/vehicle_stack.launch.py'), result.stdout)


if __name__ == '__main__':
    unittest.main()
