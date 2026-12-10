"""Pure supplied-v0.8 force packing; actual running firmware remains unverified."""
from dataclasses import dataclass
import math
import struct

from .registry import RESERVED


def valid_ids(ids):
    return (len(ids) == 3 and all(type(i) is int and 0 <= i <= 0x7ff and i not in RESERVED for i in ids)
            and len(set(ids)) == 3)


@dataclass(frozen=True)
class Frame:
    arbitration_id: int
    data: bytes


def encode_forces(sequence, forces, ids, limits, armed=True):
    if not valid_ids(ids) or type(sequence) is not int or not 0 <= sequence <= 65535:
        raise ValueError('invalid sequence or unconfirmed/invalid IDs')
    if len(forces) != 8 or len(limits) != 8:
        raise ValueError('eight channels required')
    counts = []
    for value, limit in zip(forces, limits):
        if not math.isfinite(value) or not math.isfinite(limit) or limit <= 0 or abs(value) > limit:
            raise ValueError('nonfinite or outside configured thrust limit')
        if not -327.68 <= value <= 327.67:
            raise ValueError('int16 range exceeded before quantization')
        # Vendor protocol cap is independent of actual per-channel safety limits.
        count = max(-10000, min(10000, round(value / 0.01)))
        if not -32768 <= count <= 32767:
            raise ValueError('int16 overflow')
        if abs(count / 100) > limit:
            raise ValueError('quantized force exceeds configured limit')
        counts.append(count)
    return [Frame(ids[0], struct.pack('<Hhhh', sequence, *counts[:3])),
            Frame(ids[1], struct.pack('<Hhhh', sequence, *counts[3:6])),
            Frame(ids[2], struct.pack('<HhhBB', sequence, *counts[6:], int(armed), 8))]
