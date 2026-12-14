"""Explicit thruster-only feedback policy; no physical CAN or servo hardware."""
import struct

import pytest

from hornet_can.vehicle_control import VehicleConfig, VehicleController


def cycle(controller, now, error):
    frames = controller.tick(now)
    controller.sent(frames, now)
    controller.feedback(struct.pack('<BBHHBB', 2 if error else 1, error, 10,
                                    controller.seq, int(controller.state == 'RUNNING'), 0),
                        now + .001)
    return dict(frames)


def ready(controller):
    frames = cycle(controller, 0, 0x64)
    assert frames[0] == b'\x01' and frames[0x12][6] == 0
    assert controller.state == 'STOPPED'
    assert controller.arm(.002)[0]
    assert cycle(controller, .02, 0x44)[0] == b'\x01'
    assert controller.state == 'RELEASING'
    assert cycle(controller, .04, 0x40)[0] == b'\x00'
    assert controller.state == 'READY'


def test_servo_stale_is_strict_by_default_after_clean_feedback():
    controller = VehicleController(VehicleConfig(voltage=16), 0)
    cycle(controller, 0, 0x24)
    cycle(controller, .02, 0x64)
    assert controller.state == 'FAULT'


def test_opt_in_allows_handshake_and_thrust_but_keeps_servo_packets_neutral():
    controller = VehicleController(VehicleConfig(voltage=16, ignore_servo_stale=True), 0)
    ready(controller)
    for channel in range(8):
        assert controller.command(channel, 1., .05)
    frames = cycle(controller, .06, 0x40)
    assert controller.state == 'RUNNING'
    assert frames[0x12][6:] == bytes([1, 9])
    assert frames[0x13] == struct.pack('<3HBB', controller.seq, 0, 0, 0, 9)


@pytest.mark.parametrize('error', [1, 2, 4, 8, 16, 32, 128])
def test_other_error_bits_still_latch_stop_with_servo_ignored(error):
    controller = VehicleController(VehicleConfig(voltage=16, ignore_servo_stale=True), 0)
    ready(controller)
    for channel in range(8):
        controller.command(channel, 1., .05)
    cycle(controller, .06, error | 0x40)
    assert controller.state == 'FAULT'
    stopped = dict(controller.tick(.062))
    assert stopped[0] == b'\x01'
    assert stopped[0x12][6:] == bytes([0, 9])
    assert not controller.arm(.063)[0]


def test_command_timeout_still_latches_when_servo_is_ignored():
    controller = VehicleController(VehicleConfig(voltage=16, ignore_servo_stale=True), 0)
    ready(controller)
    for channel in range(8):
        controller.command(channel, 1., .05)
    for tick in range(3, 17):
        cycle(controller, tick * .02, 0x40)
    assert controller.state == 'FAULT'
    assert 'timeout' in controller.reason


@pytest.mark.parametrize('bad', [0, 1, 'true', None])
def test_ignore_servo_stale_requires_an_actual_boolean(bad):
    with pytest.raises(ValueError):
        VehicleConfig(voltage=16, ignore_servo_stale=bad)
