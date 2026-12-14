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
                  sequence=7, tick_us=123, gap=1,
                  tick_delta_us=5000, receive_monotonic=4.2, receive_wall_ns=1234567890)
    m.populate_imu(msg, sample, 'stamp', frame_id='electrical_imu')
    assert msg.header.stamp == 'stamp' and msg.header.frame_id == 'electrical_imu'
    assert (msg.linear_acceleration.x, msg.linear_acceleration.y, msg.linear_acceleration.z) == (1., 2., 3.)
    assert (msg.angular_velocity.x, msg.angular_velocity.y, msg.angular_velocity.z) == (4., 5., 6.)
    assert msg.orientation_covariance[0] == -1
    assert msg.linear_acceleration_covariance == [0.]*9
    assert msg.angular_velocity_covariance == [0.]*9
    metadata = json.loads(m.sample_metadata(sample))
    assert metadata['header_time_source'] == 'host_system_receive_approximate'
    assert metadata['sequence'] == 7 and metadata['tick_us'] == 123
    assert metadata['receive_wall_ns'] == 1234567890


def test_scalar_metadata_keeps_units_invalid_pressure_raw_and_provenance():
    from hornet_can.ros_node import scalar_metadata
    event = {'id': 0x20, 'decoded': {'pressure_pa': None, 'surface_pressure_pa': 101320,
                                     'relative_pressure_pa': None, 't_us': 9},
             'data': 'ffff942709000000',
             'protocol_provenance': 'supplied v0.9; running firmware unverified',
             'host_wall_ns': 123, 'receive_monotonic': 4.}
    decoded = json.loads(scalar_metadata(event))
    assert decoded['decoded'] == event['decoded']
    assert decoded['decoded']['t_us'] == 9 and decoded['data'] == event['data']
    assert decoded['header_time_source'] == 'host_system_receive_approximate'
    assert 'unverified' in decoded['protocol_provenance']


def test_runtime_samples_have_actual_receive_wall_stamp(tmp_path):
    import time
    import struct
    from uuid import uuid4
    import can
    from hornet_can.runtime import Bridge, load_config
    cfg = load_config()
    cfg.update(interface='virtual', channel='hornet-stamp-'+uuid4().hex,
               sensor_protocol_confirmed=True, sensor_ids=[0x21, 0x22, 0x25], log_directory=str(tmp_path))
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    before = time.time_ns()
    try:
        for aid in cfg['sensor_ids']:
            peer.send(can.Message(arbitration_id=aid, data=bytes(6 if aid == cfg['sensor_ids'][2] else 8), is_extended_id=False))
        samples = bridge.poll()
        assert len(samples) == 1
        assert 'receive_wall_ns' in samples[0], 'runtime must carry approximate receive timestamp'
        assert before <= samples[0]['receive_wall_ns'] <= time.time_ns()
    finally:
        bridge.close()
        peer.shutdown()
