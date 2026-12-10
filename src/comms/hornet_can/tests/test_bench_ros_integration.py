"""Optional real ROS integration. No SocketCAN or physical actuation."""
import importlib.util
import pytest


@pytest.mark.skipif(importlib.util.find_spec('rclpy') is None, reason='requires ROS Jazzy rclpy')
@pytest.mark.parametrize('mode', ['newtons', 'pwm'])
def test_actual_ros_group_pipeline(tmp_path, mode):
    from hornet_can.bench_ros_smoke import run
    result = run(str(tmp_path), input_mode=mode, thrusters=(1, 2, 3, 4))
    assert result['state'] == 'FAULT'
    assert result['selected_thrusters'] == [1, 2, 3, 4]
    assert result['selected_thruster'] is None
    assert result['nonneutral_t3_frames'] > 0
    assert result['only_selected_non_neutral']
    assert result['other_thrusters_neutral']


@pytest.mark.skipif(importlib.util.find_spec('rclpy') is None, reason='requires ROS Jazzy rclpy')
@pytest.mark.parametrize('thruster', range(1, 9))
@pytest.mark.parametrize('mode', ['newtons', 'pwm'])
def test_ros_subscribes_only_selected_channel_and_mode(tmp_path, thruster, mode):
    import rclpy
    import uuid
    from hornet_can.bench import BenchConfig
    from hornet_can.bench_ros import create_node
    rclpy.init(args=[])
    node = None
    try:
        node = create_node(BenchConfig(voltage=16, thruster=thruster, input_mode=mode,
                           channel=uuid.uuid4().hex, log_directory=str(tmp_path)))
        expected = (f'/hornet/thruster{thruster}/cmd_thrust' if mode == 'newtons'
                    else f'/comms/bench/thruster{thruster}/pwm_us')
        topics = [s.topic_name for s in node.subscriptions if 'thruster' in s.topic_name]
        assert topics == [expected]
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.shutdown()


@pytest.mark.skipif(importlib.util.find_spec('rclpy') is None, reason='requires ROS Jazzy rclpy')
@pytest.mark.parametrize('mode', ['newtons', 'pwm'])
@pytest.mark.parametrize('thruster', [1, 3, 4, 8])
def test_actual_ros_virtual_pipeline(tmp_path, mode, thruster):
    from hornet_can.bench_ros_smoke import run
    result = run(str(tmp_path), input_mode=mode, thruster=thruster)
    assert result['state'] == 'FAULT'
    assert result['selected_thruster'] == thruster
    assert result['nonneutral_selected_frames'] > 0
    assert result['only_selected_non_neutral']
    assert (result['nonneutral_t3_frames'] > 0) == (thruster == 3)
    assert result['other_thrusters_neutral']
