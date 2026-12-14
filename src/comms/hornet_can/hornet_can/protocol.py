"""Software notes v0.9 plus user-confirmed pressure layouts; firmware unverified.

Pure decoding only. No bus, setup, sender, command retry, or firmware detection.
"""
import struct
from typing import Any
from .registry import FRAME_FLAGS

PROVENANCE = 'HORNET_CAN_Software_Notes_v0.9.pdf; SHA256 8a20854f58d93ddab37282cf94a0c916ab365cba62cf9cd199c58651fd5644df; SNS_DEPTH user-confirmed absolute/baseline uint16 centi-kPa + uint32 tick; SNS_LEAK user-supplied photo uint16 centi-kPa + uint32 tick at 50 Hz, FFFF withheld as unavailable (sentinel semantics unconfirmed); running firmware unverified'
ACO_STATUS = {0: 'NO_PING', 1: 'OK', 2: 'UNSTABLE'}
ACO_GEOMETRY = {0: 'OK', 1: 'VERTICAL', 2: 'CHANNELS', 3: 'ALIASED_GEOMETRY',
                4: 'PHASE_CLOSURE', 5: 'OUTSIDE_UNIT_DISK', 254: 'DETECTION_ONLY', 255: 'UNKNOWN'}
ACO_COMMANDS = {'g': 'calibrate', 'r': 'run', 'p': 'pause', 'B': 'reboot'}


STATES = {0: 'BOOTING', 1: 'OK', 2: 'WARNING', 3: 'FAULT'}
HB_BOARDS = {0x70: 'Jetson', 0x71: 'Thrusters', 0x72: 'Sensors', 0x73: 'Acoustics'}
THR_ERRORS = {1: 'Jetson heartbeat lost', 2: 'thrust commands stale',
              4: 'stopped (TSTOP on, TSTOP frames missing, or Jetson FAULT)',
              8: 'version mismatch', 16: 'no Power frames', 32: 'disarmed', 64: 'servo frames stale'}
ACO_CODES = {0: 'none', 3: 'ADC fault', 4: 'capture fault', 5: 'CAN TX fail',
             6: 'idle, waiting for g', 7: 'calibrated, waiting for r'}
ACO_RESULTS = {0: 'accepted', 1: 'rejected: not calibrated (send g first)',
               2: 'rejected: busy', 3: 'rejected: ADC fault (send g to retry)',
               4: 'rejected: unknown opcode', 5: 'no change (already in that state)'}


EXPECTED_HZ = {0x00: 10, 0x01: 50, 0x10: 50, 0x11: 50, 0x12: 50, 0x13: 50,
               0x18: 0, 0x20: 50, 0x21: 200, 0x22: 200, 0x23: 50, 0x24: 10,
               0x25: 200, 0x40: 0, 0x41: 0, 0x42: 0, 0x43: 0, 0x50: 20,
               0x51: 20, 0x70: 10, 0x71: 10, 0x72: 10, 0x73: 10, 0x74: 20}

# Exact classic-CAN lengths. Only ACO heartbeat permits one trailing padding byte.
LENGTHS = {0x00: (1,), 0x01: (6,), 0x10: (8,), 0x11: (8,), 0x12: (8,),
           0x13: (8,), 0x18: (2, 6), 0x20: (8,), 0x21: (8,), 0x22: (8,),
           0x23: (8,), 0x24: (6,), 0x25: (6,), 0x40: (8,), 0x41: (5,),
           0x42: (6,), 0x43: (8,), 0x50: (8,), 0x51: (4,), 0x70: (4,),
           0x71: (4, 8), 0x72: (4,), 0x73: (4, 7, 8), 0x74: (1,)}


def decode(aid, data, dlc=None, **flags) -> dict[str, Any]:
    if (type(aid) is not int or not 0 <= aid <= 0x7ff
            or any(flags.get(k, False) for k in FRAME_FLAGS)
            or not isinstance(data, (bytes, bytearray, memoryview))):
        raise ValueError('requires standard classic CAN data frame')
    d = bytes(data)
    if len(d) > 8 or (dlc is not None and (type(dlc) is not int or dlc != len(d))):
        raise ValueError('invalid classic CAN DLC')
    if aid in LENGTHS and len(d) not in LENGTHS[aid]:
        raise ValueError(f'0x{aid:03X}: expected DLC {LENGTHS[aid]}, got {len(d)}')
    if aid == 0x18 and len(d) == 6 and d[0] != ord('B'):
        raise ValueError('only reboot accepts a request ID extension')
    if aid == 0x74:
        return dict(board='Power', alive=d[0] == 255)
    if aid in HB_BOARDS:
        state, err, uptime = struct.unpack_from('<BBH', d)
        out: dict[str, Any] = dict(board=HB_BOARDS[aid], state=STATES.get(state, state), error=err, uptime_s=uptime)
        if aid == 0x71:
            out['problems'] = [text for bit, text in THR_ERRORS.items() if err & bit] or ['none']
            if len(d) == 8:
                out.update(applied_seq=struct.unpack_from('<H', d, 4)[0], running=bool(d[6] & 1),
                           servo1=bool(d[6] & 2), servo2=bool(d[6] & 4), incomplete_sets=d[7])
        if aid == 0x73:
            out['status'] = ACO_CODES.get(err, err)
            if len(d) >= 7:
                out.update(last_cmd=chr(d[4]) if d[4] else None, last_cmd_seq=d[5],
                           last_cmd_result=ACO_RESULTS.get(d[6], d[6]) if d[4] else None)
        return out
    if aid == 0x00:
        return {'stop': d[0] != 0}
    if aid == 0x01:
        pressure, tick = struct.unpack('<HI', d)
        # Photo confirms raw 0..65534. Withhold reserved FFFF conservatively;
        # its firmware invalid/error meaning has not been established.
        return {'pressure_pa': None if pressure == 65535 else pressure * 10, 't_us': tick}
    if aid in (0x10, 0x11, 0x12):
        n = 2 if aid == 0x12 else 3
        first = {0x10: 1, 0x11: 4, 0x12: 7}[aid]
        values = struct.unpack_from('<' + 'H'*n, d, 2)
        if any(not 1100 <= v <= 1900 for v in values):
            raise ValueError('v0.9 PWM outside 1100..1900 us')
        if aid == 0x12 and (d[6] & ~1 or d[7] != 9):
            raise ValueError('invalid v0.9 thruster flags/version')
        out = {'seq': struct.unpack_from('<H', d)[0]}
        out.update({f'T{first+i}_pwm_us': v for i,v in enumerate(values)})
        if aid == 0x12:
            out.update(arm=bool(d[6] & 1), version=d[7])
        return out
    if aid == 0x13:
        seq, p1, p2, flags, version = struct.unpack('<HHHBB', d)
        if p1 or p2 or flags & ~7 or ((flags >> 1) & 3) == 3 or version != 9:
            raise ValueError('invalid v0.9 servo reserved fields/flags/version')
        return dict(seq=seq, servo1_trigger=bool(flags & 1), hinge=(flags >> 1) & 3, version=version)
    if aid == 0x18:
        cmd = chr(d[0])
        out = dict(cmd=cmd, name=ACO_COMMANDS.get(cmd, '?'), seq=d[1])
        if cmd == 'B' and len(d) == 6:
            out['request_id'] = struct.unpack_from('<I', d, 2)[0]
        return out
    if aid == 0x20:
        measured, baseline, tick = struct.unpack('<HHI', d)
        # Unsigned centi-kPa (10 Pa/count); FFFF marks each unavailable field.
        pressure = None if measured == 65535 else measured * 10
        surface = None if baseline == 65535 else baseline * 10
        relative = None if pressure is None or surface is None else pressure - surface
        return dict(pressure_pa=pressure, surface_pressure_pa=surface,
                    relative_pressure_pa=relative, t_us=tick)
    if aid in (0x21, 0x22, 0x23):
        x, y, z, seq = struct.unpack('<3hH', d)
        prefix, unit, divisor = {0x21: ('a', 'g', 8192.),
                                 0x22: ('g', 'dps', 65.5), 0x23: ('m', 'mG', 4.)}[aid]
        return {**{f'{prefix}{axis}_{unit}': value / divisor
                   for axis, value in zip('xyz', (x, y, z))}, 'seq': seq}
    if aid == 0x24:
        value, tick = struct.unpack('<hI', d)
        return dict(field_mT=round(value * .0025, 4), t_us=tick)
    if aid == 0x25:
        tick, seq = struct.unpack('<IH', d)
        return dict(t_us=tick, seq=seq)
    if aid == 0x40:
        angle, status, seq, tick = struct.unpack('<HBBI', d)
        return dict(azimuth_deg=round(angle * .1, 1), status=ACO_STATUS.get(status, status),
                    ping_seq=seq, t_us=tick)
    if aid == 0x41:
        magnitude, seq = struct.unpack('<IB', d)
        return dict(magnitude=magnitude, ping_seq=seq)
    if aid == 0x42:
        bit, seq, tick = struct.unpack('<BBI', d)
        return dict(bit=bit, seq=seq, t_us=tick)
    if aid == 0x43:
        serial, psi, geometry, version = struct.unpack('<IhBB', d)
        return dict(ping_serial=serial, ping_seq=serial & 255,
                    psi_deg=None if psi == -32768 else round(psi * .01, 2),
                    geometry=ACO_GEOMETRY.get(geometry, geometry), version=version)
    if aid in (0x50, 0x51):
        values = struct.unpack('<HhHh' if aid == 0x50 else '<Hh', d)
        names = ('batt1_V', 'batt1_A', 'batt2_V', 'batt2_A') if aid == 0x50 else ('main_V', 'main_A')
        return {name: round(v * (.00125 if i % 2 == 0 else .002), 3)
                for i, (name, v) in enumerate(zip(names, values))}
    return {'raw': d.hex(' ')}
