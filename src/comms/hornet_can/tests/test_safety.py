import importlib.util
import importlib
import pytest


def module():
    assert importlib.util.find_spec('hornet_can.safety'), 'safety implementation missing'
    return importlib.import_module('hornet_can.safety')


def config(**changes):
    cfg = dict(enable_tx=True, protocol_confirmed=True, interface='virtual',
               thrust_ids=[0x210, 0x211, 0x212], thrust_limits_n=[10.]*8,
               command_timeout_s=.1, max_skew_s=.02, heartbeat_layout_confirmed=True)
    cfg.update(changes)
    return cfg


def test_default_and_physical_tx_cannot_arm_or_send():
    m = module()
    for cfg in ({}, config(enable_tx=False), config(protocol_confirmed=False),
                config(interface='socketcan'), config(thrust_ids=[None]*3),
                config(thrust_ids=[1, 2, 3]), config(thrust_limits_n=[0]*8)):
        sent = []
        s = m.Safety(cfg, sent.append)
        assert s.state == 'DISARMED'
        assert not s.arm(0)
        s.tick(1)
        s.disarm()
        assert sent == []


def test_all_channels_after_arm_fresh_and_coherent():
    m = module()
    sent = []
    s = m.Safety(config(), sent.append)
    for i in range(8):
        s.update(i, 2, 0)
    assert s.arm(1)
    s.tick(1.01)
    assert not any(f.arbitration_id == 0x210 for f in sent)
    for i in range(8):
        s.update(i, i, 1.02)
    s.tick(1.03)
    assert [f.arbitration_id for f in sent[-3:]] == [0x210, 0x211, 0x212]
    s.tick(1.2)
    assert s.state == 'FAULT' and not s.arm(1.21)
    count = len(sent)
    s.tick(1.3)
    assert len(sent) == count
    s.disarm()
    assert s.state == 'FAULT'
    assert sent[-1].data[-2:] == bytes([0, 1])


@pytest.mark.parametrize('kind', ['nan', 'limit', 'skew', 'send'])
def test_bad_command_or_send_latches_fault_no_retry(kind):
    m = module()
    sent = []
    def send(frame):
        sent.append(frame)
        if kind == 'send':
            raise OSError('bus unavailable')
    s = m.Safety(config(heartbeat_layout_confirmed=False), send)
    assert s.arm(0)
    for i in range(8):
        value = float('nan') if kind == 'nan' else (11 if kind == 'limit' else 1)
        s.update(i, value, .01 if i == 0 else (.05 if kind == 'skew' else .01))
    s.tick(.06)
    assert s.state == 'FAULT'
    count = len(sent)
    s.tick(.07)
    assert len(sent) == count


def test_heartbeat_ten_hz_proposed_alive_and_armed_flags():
    m = module()
    sent = []
    s = m.Safety(config(), sent.append)
    s.tick(0)
    s.tick(.05)
    s.tick(.101)
    assert len(sent) == 2
    assert sent[0].arbitration_id == 0x501 and sent[0].data[2:] == bytes([1, 1])
    assert s.arm(.11)
    s.tick(.202)
    assert sent[-1].data[2:] == bytes([3, 1])
    s = m.Safety(config(heartbeat_layout_confirmed=False), sent.append)
    count = len(sent)
    s.tick(1)
    assert len(sent) == count


def test_command_frames_are_rate_bounded_separately_from_heartbeat():
    m = module()
    sent = []
    s = m.Safety(config(command_period_s=.02, heartbeat_layout_confirmed=False), sent.append)
    assert s.arm(0)
    for i in range(8):
        s.update(i, 1, .001)
    s.tick(.002)
    s.tick(.003)
    assert len(sent) == 3, 'do not resend full command vector at polling frequency'
    s.tick(.023)
    assert len(sent) == 6


@pytest.mark.parametrize('early_channels', [0, 7])
def test_late_first_vector_faults_without_an_intervening_tick(early_channels):
    sent = []
    s = module().Safety(config(), sent.append)
    assert s.arm(0)
    for i in range(early_channels):
        s.update(i, 1, .09)
    for i in range(8):
        s.update(i, 1, 1)
    s.tick(1)
    assert s.state == 'FAULT'
    assert sent == []
    s.disarm()
    count = len(sent)
    assert not s.arm(1.01)
    s.tick(1.01)
    assert s.state == 'FAULT' and len(sent) == count


def test_on_time_first_vector_allows_later_refresh_before_first_tick():
    sent = []
    s = module().Safety(config(heartbeat_layout_confirmed=False), sent.append)
    assert s.arm(0)
    for i in range(8):
        s.update(i, 1, .1)  # Deadline is inclusive.
    for i in range(8):
        s.update(i, 2, 1)
    s.tick(1)
    assert s.state == 'ARMED'
    assert len(sent) == 3


def test_command_huge_finite_overflow_is_rejected_cleanly():
    from hornet_can.core import encode_forces
    with pytest.raises(ValueError):
        encode_forces(0, [1e308]*8, [0x210, 0x211, 0x212], [1e308]*8)
