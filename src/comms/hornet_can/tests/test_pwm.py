import struct
import pytest
from hornet_can import core, protocol


def test_v09_pwm_vertical_wire_fixture():
    frames = core.encode_pwm(0x1234, [1100, 1500, 1900, 1100, 1500, 1900, 1100, 1900])
    assert [f.arbitration_id for f in frames] == [0x10, 0x11, 0x12]
    assert frames[0].data == bytes.fromhex('34124c04dc056c07')
    assert frames[1].data == frames[0].data
    assert frames[2].data == bytes.fromhex('34124c046c070109')
    assert protocol.decode(0x10, frames[0].data) == dict(seq=0x1234, T1_pwm_us=1100, T2_pwm_us=1500, T3_pwm_us=1900)
    assert protocol.decode(0x12, frames[2].data)['version'] == 9


@pytest.mark.parametrize('value', [True, 1500., 0, -1, 1099, 1901, 65536, float('nan'), float('inf')])
def test_pwm_rejects_non_uint16_or_outside_contract(value):
    with pytest.raises(ValueError):
        core.encode_pwm(0, [value]*8)


@pytest.mark.parametrize('hinge', [0, 1, 2])
def test_servo_v09_zero_reserved_trigger_and_hinge(hinge):
    frame = core.encode_servo(0x1234, trigger=True, hinge=hinge)
    assert frame.arbitration_id == 0x13
    assert frame.data == struct.pack('<HHHBB', 0x1234, 0, 0, 1 | (hinge << 1), 9)
    assert protocol.decode(0x13, frame.data) == dict(seq=0x1234, servo1_trigger=True, hinge=hinge, version=9)


@pytest.mark.parametrize('reserved1,reserved2,flags,version', [(1,0,0,9), (0,1,0,9), (0,0,6,9), (0,0,8,9), (0,0,0,8)])
def test_servo_invalid_wire_rejected(reserved1, reserved2, flags, version):
    with pytest.raises(ValueError):
        protocol.decode(0x13, struct.pack('<HHHBB', 0, reserved1, reserved2, flags, version))


def test_servo_reserved_hinge_not_encodable():
    with pytest.raises(ValueError):
        core.encode_servo(0, hinge=3)


def test_legacy_forces_cannot_silently_encode_pwm():
    with pytest.raises(ValueError, match='explicit thrust mapping'):
        core.encode_forces(0, [1]*8, [0x10,0x11,0x12], [10]*8)


def test_disarmed_wire_is_neutral_not_zero():
    for frame in core.encode_pwm(0, [1600]*8, armed=False):
        d = protocol.decode(frame.arbitration_id, frame.data)
        assert all(v == 1500 for k,v in d.items() if k.endswith('_pwm_us'))


@pytest.mark.parametrize('aid,payload', [
    (0x10,struct.pack('<H3H',0,0,1500,1500)),
    (0x11,struct.pack('<H3H',0,1500,1500,1901)),
    (0x12,struct.pack('<H2HBB',0,1500,1500,1,8)),
    (0x12,struct.pack('<H2HBB',0,1500,1500,2,9)),
])
def test_old_or_invalid_thruster_wire_not_autodetected(aid,payload):
    with pytest.raises(ValueError):
        protocol.decode(aid,payload)
