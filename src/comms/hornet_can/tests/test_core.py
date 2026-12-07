import importlib
import importlib.util
import math
import struct
import pytest


def core():
    assert importlib.util.find_spec('hornet_can.core'), 'core implementation missing'
    return importlib.import_module('hornet_can.core')


def test_proposed_force_codec():
    c = core()
    frames = c.encode_forces(65535, [1, -1, 0, 2, 3, 4, 5, 6], [0x210, 0x211, 0x212], [10]*8)
    assert [f.arbitration_id for f in frames] == [0x210, 0x211, 0x212]
    assert [f.data for f in frames] == [struct.pack('<Hhhh', 65535, 100, -100, 0), struct.pack('<Hhhh', 65535, 200, 300, 400), struct.pack('<HhhBB', 65535, 500, 600, 1, 1)]
    for values in ([math.nan]*8, [math.inf]*8, [11]*8, [400]*8, [0]*7):
        with pytest.raises(ValueError):
            c.encode_forces(0, values, [0x210, 0x211, 0x212], [500 if values == [400]*8 else 10]*8)
    for ids in ([1, 2, 3], [0x501, 2, 3], [2, 2, 3], [None, 2, 3], [2048, 2, 3], [True, 2, 3]):
        with pytest.raises(ValueError):
            c.encode_forces(0, [0]*8, ids, [10]*8)
