import pytest
from hornet_can.safety import Safety
from hornet_can.protocol import decode


def config(**changes):
    cfg = dict(enable_tx=True, protocol_confirmed=True, interface='virtual',
               thrust_ids=[0x10,0x11,0x12], thrust_limits_n=[2.]*8,
               thruster_voltage_v=16., thrust_signs=[1]*8, pwm_min_us=1400, pwm_max_us=1600)
    cfg.update(changes)
    return cfg


def pwm(frames):
    return [v for f in frames for k,v in decode(f.arbitration_id, f.data).items() if k.endswith('_pwm_us')]


def test_newtons_map_after_complete_safety_vector_and_fault_neutralizes():
    sent = []
    s = Safety(config(thrust_signs=[-1]+[1]*7), sent.append)
    assert s.arm(0)
    for i in range(7):
        s.update(i, 1., .01)
    s.tick(.015)
    assert sent == []
    s.update(7, 0., .01)
    s.tick(.02)
    assert len(sent) == 3
    assert 1400 < pwm(sent)[0] < 1500 < pwm(sent)[1] < 1600
    assert pwm(sent)[-1] == 1500
    s.tick(.2)
    assert s.state == 'FAULT' and not s.arm(.21)
    assert pwm(sent[-3:]) == [1500]*8
    assert sent[-1].data[-2:] == bytes([0,9])
    assert s.mapping_status['pwm_us'] == [1500]*8
    assert s.mapping_status['valid'] is False


@pytest.mark.parametrize('changes', [dict(thruster_voltage_v=None), dict(thrust_limits_n=[None]*8), dict(thrust_signs=[0]*8)])
def test_mapping_configuration_required_for_arm(changes):
    assert not Safety(config(**changes), lambda f: pytest.fail('unexpected send')).arm(0)


def test_pwm_envelope_rejection_latches_not_clips():
    sent = []
    s = Safety(config(thrust_limits_n=[30]*8), sent.append)
    assert s.arm(0)
    for i in range(8):
        s.update(i, 25., .01)
    s.tick(.02)
    assert s.state == 'FAULT'
    assert pwm(sent) == [1500]*8
    assert 'envelope' in s.reason
    s.disarm()
    assert len(sent) == 3

@pytest.mark.parametrize('value', [True,None,'1'])
def test_force_input_type_faults_closed(value):
    sent = []
    s = Safety(config(), sent.append)
    assert s.arm(0)
    s.update(0,value,.01)
    assert s.state == 'FAULT'
    assert pwm(sent) == [1500]*8


def test_rearm_clears_preview_until_new_complete_vector():
    sent = []
    s = Safety(config(), sent.append)
    assert s.arm(0)
    for i in range(8):
        s.update(i,1.,.01)
    s.tick(.02)
    assert s.mapping_status['valid']
    s.disarm()
    assert not s.mapping_status['valid']
    assert s.arm(1)
    assert not s.mapping_status['valid']
    assert s.mapping_status['pwm_us'] == [1500]*8


def test_wrong_command_ids_are_not_v09():
    assert not Safety(config(thrust_ids=[0x210,0x211,0x212]), lambda f: None).arm(0)
