"""Canonical supplied-v0.9 identifiers; layouts/rates live in protocol.py."""
from types import MappingProxyType

ID_JETSON_THR_TSTOP = 0x00
ID_SNS_LEAK = 0x01
ID_JETSON_THR_A = 0x10
ID_JETSON_THR_B = 0x11
ID_JETSON_THR_C = 0x12
ID_JETSON_THR_SERVO = 0x13
ID_JETSON_ACO_CMD = 0x18
ID_SNS_DEPTH = 0x20
ID_SNS_IMU_ACC = 0x21
ID_SNS_IMU_GYR = 0x22
ID_SNS_MAG = 0x23
ID_SNS_HALL = 0x24
ID_SNS_IMU_TIME = 0x25
ID_ACO_AZIMUTH = 0x40
ID_ACO_MAGNITUDE = 0x41
ID_ACO_COMM = 0x42  # original map reserved; supplied v0.8 layout in protocol.py
ID_ACO_BEARING = 0x43
ID_POWER_VI1 = 0x50
ID_POWER_VI2 = 0x51
ID_JETSON_HEARTBEAT = 0x70
ID_THR_HEARTBEAT = 0x71
ID_SNS_HEARTBEAT = 0x72
ID_ACO_HEARTBEAT = 0x73
ID_POWER_HEARTBEAT = 0x74

ID_REGISTRY = MappingProxyType({name: value for name, value in list(globals().items())
                                if name.startswith('ID_')})
# Deprecated API aliases; never canonical registry/log names. TSTOP is thrusters ONLY.
ID_JETSON_THR_ESTOP = ID_JETSON_THR_TSTOP
ID_ACO_PINGER = ID_ACO_AZIMUTH
ID_ACO_SNR = ID_ACO_MAGNITUDE
_NAMES = {value: name for name, value in ID_REGISTRY.items()}
OTHER_BOARDS = MappingProxyType({ID_THR_HEARTBEAT: 'Thruster', ID_SNS_HEARTBEAT: 'Sensor',
                                ID_ACO_HEARTBEAT: 'Acoustics', ID_POWER_HEARTBEAT: 'Power'})
# Protect control/heartbeat/reserved IDs from multipart codec configuration.
RESERVED = frozenset({ID_JETSON_THR_TSTOP, ID_ACO_COMM, ID_JETSON_HEARTBEAT, *OTHER_BOARDS})
FRAME_FLAGS = ('is_extended_id', 'is_remote_frame', 'is_fd', 'is_error_frame')


def identify(arbitration_id, **flags):
    name = (_NAMES.get(arbitration_id, 'UNKNOWN')
            if type(arbitration_id) is int and not any(flags.get(k, False) for k in FRAME_FLAGS)
            else 'UNKNOWN')
    team = 'UNKNOWN' if name == 'UNKNOWN' else name.split('_')[1]
    return {'message_name': name, 'team': team, 'reserved': name == 'ID_ACO_COMM'}
