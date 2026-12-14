"""Sensor-only bridge mappings. Synthetic fixtures, not hardware verification."""
import importlib
import importlib.util
from types import SimpleNamespace

import pytest


def module():
    assert importlib.util.find_spec('hornet_can.sensor_ros'), 'sensor-only ROS bridge missing'
    return importlib.import_module('hornet_can.sensor_ros')


def test_magnetic_field_mapping_uses_tesla_and_preserves_sensor_frame():
    m = module()
    msg = SimpleNamespace(header=SimpleNamespace(), magnetic_field=SimpleNamespace())
    result = m.populate_magnetic_field(
        msg, {'mx_mG': 100.25, 'my_mG': -200.0, 'mz_mG': 300.0, 'seq': 17},
        'stamp', 'electrical_mag')
    assert result is msg
    assert msg.header.stamp == 'stamp'
    assert msg.header.frame_id == 'electrical_mag'
    assert (msg.magnetic_field.x, msg.magnetic_field.y, msg.magnetic_field.z) == pytest.approx(
        (1.0025e-5, -2.0e-5, 3.0e-5))
    assert msg.magnetic_field_covariance == [0.0] * 9


def test_pressure_mapping_is_absolute_pa_and_does_not_invent_variance():
    m = module()
    msg = SimpleNamespace(header=SimpleNamespace())
    assert m.populate_pressure(msg, 111130, 'stamp', 'pressure_sensor') is msg
    assert msg.header.stamp == 'stamp'
    assert msg.header.frame_id == 'pressure_sensor'
    assert msg.fluid_pressure == 111130.0
    assert msg.variance == 0.0


def test_receive_config_forces_all_tx_gates_off_without_mutating_caller():
    m = module()
    from hornet_can.runtime import load_config
    cfg = load_config()
    cfg.update(enable_tx=True, protocol_confirmed=True, heartbeat_layout_confirmed=True)
    result = m.receive_config(cfg)
    assert not any(result[k] for k in ('enable_tx', 'protocol_confirmed', 'heartbeat_layout_confirmed'))
    assert result['sensor_protocol_confirmed'] is True
    assert cfg['enable_tx'] is True and cfg['sensor_protocol_confirmed'] is False


def test_sensor_factory_exposes_controlled_runtime_and_led_injection():
    import inspect
    parameters = inspect.signature(module().create_node).parameters
    assert {'runtime_factory', 'configure_node', 'led_factory'} <= set(parameters)
