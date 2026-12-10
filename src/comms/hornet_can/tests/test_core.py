import importlib
import importlib.util
import math
import struct
import pytest


def core():
    assert importlib.util.find_spec('hornet_can.core'), 'core implementation missing'
    return importlib.import_module('hornet_can.core')


def test_v09_pwm_codec_and_invalid_ids():
    c = core()
    values = [1100,1500,1900,1400,1600,1500,1550,1450]
    frames = c.encode_pwm(65535, values, [0x10,0x11,0x12])
    assert [f.arbitration_id for f in frames] == [0x10,0x11,0x12]
    assert [f.data for f in frames] == [struct.pack('<H3H',65535,*values[:3]),struct.pack('<H3H',65535,*values[3:6]),struct.pack('<H2HBB',65535,*values[6:],1,9)]
    for values in ([math.nan]*8, [math.inf]*8, [1099]*8, [1901]*8, [1500]*7):
        with pytest.raises(ValueError):
            c.encode_pwm(0, values)
    for ids in ([0, 2, 3], [0x70, 2, 3], [2, 2, 3], [None, 2, 3], [2048, 2, 3], [True, 2, 3]):
        with pytest.raises(ValueError):
            c.encode_pwm(0, [1500]*8, ids)
