"""Optional real ROS integration. No SocketCAN or physical actuation."""
import importlib.util
import pytest


@pytest.mark.skipif(importlib.util.find_spec('rclpy') is None, reason='requires ROS Jazzy rclpy')
@pytest.mark.parametrize('mode', ['newtons', 'pwm'])
def test_actual_ros_virtual_pipeline(tmp_path, mode):
    from hornet_can.bench_ros_smoke import run
    result = run(str(tmp_path), input_mode=mode)
    assert result['state'] == 'FAULT'
    assert result['nonneutral_t3_frames'] > 0
    assert result['other_thrusters_neutral']
