import importlib.util
import importlib
import json
from types import SimpleNamespace


def test_ros_field_mapping_without_claiming_ros_runtime():
    assert importlib.util.find_spec('hornet_can.ros_node'), 'adapter implementation missing'
    m = importlib.import_module('hornet_can.ros_node')
    msg = SimpleNamespace(header=SimpleNamespace(), orientation=SimpleNamespace(),
                          linear_acceleration=SimpleNamespace(), angular_velocity=SimpleNamespace())
    sample = dict(acceleration=(1., 2., 3.), angular_velocity=(4., 5., 6.),
                  sequence=7, tick_us=123, status=0, gap=1,
                  tick_delta_us=5000, receive_monotonic=4.2, receive_wall_ns=1234567890)
    m.populate_imu(msg, sample, 'stamp')
    assert msg.header.stamp == 'stamp' and msg.header.frame_id == 'imu_link'
    assert (msg.linear_acceleration.x, msg.linear_acceleration.y, msg.linear_acceleration.z) == (1., 2., 3.)
    assert (msg.angular_velocity.x, msg.angular_velocity.y, msg.angular_velocity.z) == (4., 5., 6.)
    assert msg.orientation_covariance[0] == -1
    assert msg.linear_acceleration_covariance == [0.]*9
    assert msg.angular_velocity_covariance == [0.]*9
    metadata = json.loads(m.sample_metadata(sample))
    assert metadata['header_time_source'] == 'host_system_receive_approximate'
    assert metadata['sequence'] == 7 and metadata['tick_us'] == 123
    assert metadata['receive_wall_ns'] == 1234567890


def test_runtime_samples_have_actual_receive_wall_stamp(tmp_path):
    import time
    import struct
    from uuid import uuid4
    import can
    from hornet_can.runtime import Bridge, load_config
    cfg = load_config()
    cfg.update(interface='virtual', channel='hornet-stamp-'+uuid4().hex,
               sensor_protocol_confirmed=True, sensor_ids=[0x301, 0x302, 0x303], log_directory=str(tmp_path))
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    before = time.time_ns()
    try:
        for aid in cfg['sensor_ids']:
            peer.send(can.Message(arbitration_id=aid, data=struct.pack('<Hhhh', 0, 0, 0, 0), is_extended_id=False))
        samples = bridge.poll()
        assert len(samples) == 1
        assert 'receive_wall_ns' in samples[0], 'runtime must carry approximate receive timestamp'
        assert before <= samples[0]['receive_wall_ns'] <= time.time_ns()
    finally:
        bridge.close()
        peer.shutdown()
