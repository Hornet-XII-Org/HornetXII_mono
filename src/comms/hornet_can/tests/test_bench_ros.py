"""CLI validation does not import ROS or open CAN."""
import sys
import pytest


@pytest.mark.parametrize('thruster', range(1, 9))
def test_cli_selects_single_startup_thruster(thruster):
    from hornet_can.bench_ros import parse_config
    assert parse_config(['--voltage', '16']).thruster == 3
    assert parse_config(['--voltage', '16', '--thruster', str(thruster)]).thruster == thruster


@pytest.mark.parametrize('value', ['0', '9', '-1', '3.0', 'true'])
def test_cli_rejects_invalid_selector(value):
    from hornet_can.bench_ros import parse_config
    with pytest.raises(SystemExit):
        parse_config(['--voltage', '16', '--thruster', value])


def test_bench_cli_is_explicit_and_rejects_hardware_before_ros_import():
    from hornet_can.bench_ros import parse_config, create_node
    assert callable(create_node)
    assert parse_config(['--voltage', '16']).interface == 'virtual'
    assert parse_config(['--voltage', '16']).input_mode == 'newtons'
    for args in ([], ['--voltage', '16', '--interface', 'socketcan'],
                 ['--voltage', '16', '--enable-hardware']):
        with pytest.raises(SystemExit):
            parse_config(args)
    cfg = parse_config(['--voltage', '16', '--interface', 'socketcan', '--enable-hardware', '--channel', 'can0'])
    assert cfg.enable_hardware
    assert 'rclpy' not in sys.modules
