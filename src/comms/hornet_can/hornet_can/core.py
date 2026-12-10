"""Pure v0.9 PWM encoding; no bus access. Running firmware unverified."""
from dataclasses import dataclass
import struct

from .registry import RESERVED


def valid_ids(ids):
    return (len(ids) == 3 and all(type(i) is int and 0 <= i <= 0x7ff and i not in RESERVED for i in ids)
            and len(set(ids)) == 3)


@dataclass(frozen=True)
class Frame:
    arbitration_id: int
    data: bytes


def encode_pwm(sequence, pwm_us, ids=(0x10, 0x11, 0x12), armed=True):
    """Pack v0.9 widths; alternate IDs are pure-fixture only, never Safety-enabled."""
    if not valid_ids(ids) or type(sequence) is not int or not 0 <= sequence <= 65535:
        raise ValueError('invalid sequence or invalid IDs')
    if len(pwm_us) != 8 or any(type(v) is not int or not 1100 <= v <= 1900 for v in pwm_us):
        raise ValueError('eight integer PWM microseconds in 1100..1900 required')
    if type(armed) is not bool:
        raise ValueError('armed must be boolean')
    values = list(pwm_us) if armed else [1500]*8
    return [Frame(ids[0], struct.pack('<H3H', sequence, *values[:3])),
            Frame(ids[1], struct.pack('<H3H', sequence, *values[3:6])),
            Frame(ids[2], struct.pack('<H2HBB', sequence, *values[6:], int(armed), 9))]


def encode_servo(sequence, trigger=False, hinge=0):
    if (type(sequence) is not int or not 0 <= sequence <= 65535 or type(trigger) is not bool
            or type(hinge) is not int or hinge not in (0, 1, 2)):
        raise ValueError('invalid servo sequence/trigger/hinge')
    return Frame(0x13, struct.pack('<HHHBB', sequence, 0, 0, int(trigger) | (hinge << 1), 9))


def encode_forces(*args, **kwargs):
    raise ValueError('v0.9 requires explicit thrust mapping; use T200ThrustMap then encode_pwm')
