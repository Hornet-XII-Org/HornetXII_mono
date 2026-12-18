"""LSM6DSV16X driver against a fake I2C bus (no hardware, no smbus2)."""
import math
import struct
import time

import pytest
import rclpy

from hornet_localization.lsm6dsv16x_imu import (
    Lsm6dsv16x, Lsm6dsv16xImuNode, STANDARD_GRAVITY)

ADDRESS = 0x6B


class FakeBus:
    """Register file of one LSM6DSV16X; records every write."""

    def __init__(self, who=0x70, sticky=True):
        self.registers = {0x0F: who, 0x1E: 0x00}
        self.writes = []
        self.sticky = sticky       # False: writes do not stick (broken link)
        self.fail_reads = 0        # raise OSError on the next N reads
        self.sample = bytes(12)

    def _check(self, address):
        assert address == ADDRESS
        if self.fail_reads:
            self.fail_reads -= 1
            raise OSError(121, 'Remote I/O error')

    def read_byte_data(self, address, register):
        self._check(address)
        return self.registers.get(register, 0)

    def write_byte_data(self, address, register, value):
        assert address == ADDRESS
        self.writes.append((register, value))
        if (register, value) == (0x12, 0x01):
            return  # SW_RESET clears itself
        self.registers[register] = value if self.sticky else 0

    def read_i2c_block_data(self, address, register, length):
        self._check(address)
        assert (register, length) == (0x22, 12)
        self.registers[0x1E] = 0x00  # data consumed
        return list(self.sample)

    def set_sample(self, gyro_lsb, accel_lsb):
        self.sample = struct.pack('<6h', *gyro_lsb, *accel_lsb)
        self.registers[0x1E] = 0x07  # XLDA | GDA | TDA


def test_configure_resets_then_sets_ranges_and_rate():
    bus = FakeBus()
    Lsm6dsv16x(bus, ADDRESS).configure()
    assert bus.writes == [(0x12, 0x01), (0x12, 0x44), (0x15, 0x02), (0x17, 0x01),
                          (0x10, 0x07), (0x11, 0x07)]


def test_wrong_chip_is_rejected():
    with pytest.raises(RuntimeError, match='WHO_AM_I is 0x6c'):
        Lsm6dsv16x(FakeBus(who=0x6C), ADDRESS).configure()


def test_write_that_does_not_stick_is_rejected():
    with pytest.raises(RuntimeError, match='register 0x12'):
        Lsm6dsv16x(FakeBus(sticky=False), ADDRESS).configure()


@pytest.mark.parametrize('kwargs', [{'odr_hz': 200}, {'accel_range_g': 3},
                                    {'gyro_range_dps': 125}])
def test_unsupported_settings_are_rejected(kwargs):
    with pytest.raises(ValueError):
        Lsm6dsv16x(FakeBus(), ADDRESS, **kwargs)


def test_read_scales_little_endian_counts_to_si_units():
    bus = FakeBus()
    imu = Lsm6dsv16x(bus, ADDRESS)
    # +/-500 dps: 17.5 mdps/LSB; +/-4 g: 0.122 mg/LSB.
    bus.set_sample((5714, -5714, 0), (0, -100, 8197))
    accel, gyro = imu.read()
    assert gyro[0] == pytest.approx(math.radians(99.995), rel=1e-6)
    assert gyro[1] == pytest.approx(-math.radians(99.995), rel=1e-6)
    assert accel[1] == pytest.approx(-100 * 0.122e-3 * STANDARD_GRAVITY)
    assert accel[2] == pytest.approx(1.000034 * STANDARD_GRAVITY, rel=1e-6)


@pytest.mark.parametrize('rng,lsb', [(2, 0.061), (8, 0.244), (16, 0.488)])
def test_other_accel_ranges(rng, lsb):
    bus = FakeBus()
    imu = Lsm6dsv16x(bus, ADDRESS, accel_range_g=rng)
    bus.set_sample((0, 0, 0), (1000, 0, 0))
    assert imu.read()[0][0] == pytest.approx(1000 * lsb * 1e-3 * STANDARD_GRAVITY)


@pytest.fixture
def ros():
    rclpy.init()
    yield
    rclpy.shutdown()


def wait_for(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.005)
    return condition()


def test_node_publishes_samples_and_recovers_from_i2c_errors(ros):
    bus = FakeBus()
    node = Lsm6dsv16xImuNode(open_bus=lambda number: bus)
    messages = []
    probe = rclpy.create_node('probe')
    from sensor_msgs.msg import Imu
    from rclpy.qos import qos_profile_sensor_data
    probe.create_subscription(Imu, '/sensors/imu_i2c', messages.append, qos_profile_sensor_data)
    try:
        assert wait_for(lambda: bus.registers.get(0x11) == 0x07)
        bus.set_sample((0, 0, 1000), (0, 0, 8197))
        assert wait_for(lambda: node.published == 1)
        bus.fail_reads = 2                      # a short I2C glitch
        bus.set_sample((0, 0, 1000), (0, 0, 8197))
        assert wait_for(lambda: node.published == 2)
        assert node.errors >= 1
        executor = rclpy.executors.SingleThreadedExecutor()
        executor.add_node(probe)
        assert wait_for(lambda: executor.spin_once(timeout_sec=0.05) or len(messages) == 2)
        msg = messages[-1]
        assert msg.header.frame_id == 'imu_i2c_link'
        assert msg.orientation_covariance[0] == -1.0
        assert msg.linear_acceleration.z == pytest.approx(STANDARD_GRAVITY, rel=1e-3)
        assert msg.angular_velocity.z == pytest.approx(math.radians(17.5), rel=1e-6)
        assert msg.header.stamp.sec > 1_000_000_000  # system clock, like the CAN bridge
    finally:
        node.stop()
        node.destroy_node()
        probe.destroy_node()


def test_node_reconfigures_a_chip_that_stops_producing_data(ros):
    bus = FakeBus()
    node = Lsm6dsv16xImuNode(open_bus=lambda number: bus)
    try:
        assert wait_for(lambda: bus.writes.count((0x12, 0x01)) == 1)
        # STATUS never shows new data: after stall_timeout_sec it is reset again.
        assert wait_for(lambda: bus.writes.count((0x12, 0x01)) >= 2, timeout=1.0)
    finally:
        node.stop()
        node.destroy_node()


def test_node_keeps_retrying_when_the_chip_is_missing(ros):
    attempts = []

    def no_device(number):
        attempts.append(number)
        raise OSError(2, f'No such file or directory: /dev/i2c-{number}')

    node = Lsm6dsv16xImuNode(open_bus=no_device)
    try:
        assert wait_for(lambda: len(attempts) >= 1)
        assert attempts[0] == 7
        assert node.published == 0
    finally:
        node.stop()
        node.destroy_node()
