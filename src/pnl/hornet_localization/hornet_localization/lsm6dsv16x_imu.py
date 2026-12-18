"""LSM6DSV16X IMU on a Jetson I2C bus, published as sensor_msgs/Imu.

Replaces the sensors-board IMU (CAN 0x021/0x022/0x025 via hornet_can) when
the chip is wired straight to the Jetson. Defaults: bus 7 (/dev/i2c-7),
address 0x6B (SA0 pulled to 3.3 V), +/-4 g, +/-500 dps, 240 Hz, published on
/sensors/imu_i2c in the chip's own axes; bad_localization maps them to
base_link with its imu_axes parameter.

Messages are stamped with the system clock when the sample is read, like the
CAN bridge stamps /sensors/imu, so bad_localization can compare them with the
bridge's magnetometer and depth stamps. Orientation is not estimated
(orientation_covariance[0] = -1).

Register values are from ST's lsm6dsv16x-pid driver (lsm6dsv16x_reg.h/.c).
Needs read/write access to /dev/i2c-N (the i2c group) and python3-smbus2.
"""
import math
import struct
import threading
import time

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Imu

WHO_AM_I = 0x0F
WHO_AM_I_VALUE = 0x70
CTRL1 = 0x10          # accel: op mode bits 6:4 (0 = high performance), ODR 3:0
CTRL2 = 0x11          # gyro: same layout
CTRL3 = 0x12          # BOOT 7, BDU 6, IF_INC 2, SW_RESET 0
CTRL6 = 0x15          # gyro full scale bits 3:0
CTRL8 = 0x17          # accel full scale bits 1:0
STATUS_REG = 0x1E     # XLDA 0, GDA 1
OUTX_L_G = 0x22       # gyro X/Y/Z then accel X/Y/Z, int16 little-endian

SW_RESET = 0x01
BDU_IF_INC = 0x44
DATA_READY = 0x03     # XLDA | GDA

ODR_CODES = {15: 0x3, 30: 0x4, 60: 0x5, 120: 0x6, 240: 0x7, 480: 0x8, 960: 0x9}
GYRO_RANGES = {250: (0x1, 8.75e-3), 500: (0x2, 17.5e-3),      # dps: code, dps/LSB
               1000: (0x3, 35.0e-3), 2000: (0x4, 70.0e-3)}
ACCEL_RANGES = {2: (0x0, 0.061e-3), 4: (0x1, 0.122e-3),       # g: code, g/LSB
                8: (0x2, 0.244e-3), 16: (0x3, 0.488e-3)}
STANDARD_GRAVITY = 9.80665


class Lsm6dsv16x:
    """Register access for one LSM6DSV16X; `bus` is an smbus2.SMBus."""

    def __init__(self, bus, address, odr_hz=240, accel_range_g=4, gyro_range_dps=500):
        if odr_hz not in ODR_CODES:
            raise ValueError(f'odr_hz must be one of {sorted(ODR_CODES)}')
        if accel_range_g not in ACCEL_RANGES:
            raise ValueError(f'accel_range_g must be one of {sorted(ACCEL_RANGES)}')
        if gyro_range_dps not in GYRO_RANGES:
            raise ValueError(f'gyro_range_dps must be one of {sorted(GYRO_RANGES)}')
        self.bus = bus
        self.address = address
        accel_code, g_per_lsb = ACCEL_RANGES[accel_range_g]
        gyro_code, dps_per_lsb = GYRO_RANGES[gyro_range_dps]
        odr = ODR_CODES[odr_hz]  # op mode 0 = high performance
        self.config = ((CTRL3, BDU_IF_INC), (CTRL6, gyro_code), (CTRL8, accel_code),
                       (CTRL1, odr), (CTRL2, odr))
        self.accel_scale = g_per_lsb * STANDARD_GRAVITY      # m/s^2 per LSB
        self.gyro_scale = math.radians(dps_per_lsb)           # rad/s per LSB

    def configure(self):
        """Reset and configure; raise RuntimeError if the chip is wrong or a write fails."""
        who = self.bus.read_byte_data(self.address, WHO_AM_I)
        if who != WHO_AM_I_VALUE:
            raise RuntimeError(f'WHO_AM_I is 0x{who:02x}, expected 0x{WHO_AM_I_VALUE:02x}: '
                               'wrong chip or address')
        self.bus.write_byte_data(self.address, CTRL3, SW_RESET)
        time.sleep(0.05)
        for register, value in self.config:
            self.bus.write_byte_data(self.address, register, value)
        for register, value in self.config:
            got = self.bus.read_byte_data(self.address, register)
            if got != value:
                raise RuntimeError(f'register 0x{register:02x} reads 0x{got:02x} after '
                                   f'writing 0x{value:02x}')

    def data_ready(self):
        return (self.bus.read_byte_data(self.address, STATUS_REG) & DATA_READY) == DATA_READY

    def read(self):
        """Return ((ax, ay, az) m/s^2, (gx, gy, gz) rad/s) from one burst read."""
        raw = bytes(self.bus.read_i2c_block_data(self.address, OUTX_L_G, 12))
        gx, gy, gz, ax, ay, az = struct.unpack('<6h', raw)
        a, g = self.accel_scale, self.gyro_scale
        return (ax * a, ay * a, az * a), (gx * g, gy * g, gz * g)


class Lsm6dsv16xImuNode(Node):
    def __init__(self, open_bus=None):
        super().__init__('lsm6dsv16x_imu')
        self.cfg = {
            'i2c_bus': self.declare_parameter('i2c_bus', 7).value,
            'address': self.declare_parameter('address', 0x6B).value,
            'topic': self.declare_parameter('topic', '/sensors/imu_i2c').value,
            'frame_id': self.declare_parameter('frame_id', 'imu_i2c_link').value,
            'odr_hz': self.declare_parameter('odr_hz', 240).value,
            'accel_range_g': self.declare_parameter('accel_range_g', 4).value,
            'gyro_range_dps': self.declare_parameter('gyro_range_dps', 500).value,
            # No new sample for this long: reset and configure the chip again.
            'stall_timeout_sec': self.declare_parameter('stall_timeout_sec', 0.1).value,
        }
        self.open_bus = open_bus or self._open_smbus
        self.publisher = self.create_publisher(Imu, self.cfg['topic'], qos_profile_sensor_data)
        self.published = 0
        self.errors = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @staticmethod
    def _open_smbus(number):
        from smbus2 import SMBus  # imported here so tests run without smbus2
        return SMBus(number)

    def _start(self):
        """Open the bus and configure the chip; return the driver or None."""
        cfg = self.cfg
        try:
            bus = self.open_bus(cfg['i2c_bus'])
            imu = Lsm6dsv16x(bus, cfg['address'], cfg['odr_hz'],
                             cfg['accel_range_g'], cfg['gyro_range_dps'])
            imu.configure()
        except (OSError, RuntimeError) as exc:
            self.get_logger().error(
                f'LSM6DSV16X on /dev/i2c-{cfg["i2c_bus"]} address 0x{cfg["address"]:02x} '
                f'not ready: {exc}. Retrying in 1 s.', throttle_duration_sec=10.0)
            return None
        self.get_logger().info(
            f'LSM6DSV16X on /dev/i2c-{cfg["i2c_bus"]} address 0x{cfg["address"]:02x}: '
            f'{cfg["odr_hz"]} Hz, +/-{cfg["accel_range_g"]} g, +/-{cfg["gyro_range_dps"]} dps, '
            f'publishing {cfg["topic"]} (frame {cfg["frame_id"]}).')
        return imu

    def _run(self):
        imu = None
        last_sample = time.monotonic()
        poll_sec = 0.25 / self.cfg['odr_hz']
        while not self._stop.is_set() and rclpy.ok():
            if imu is None:
                imu = self._start()
                last_sample = time.monotonic()
                if imu is None:
                    self._stop.wait(1.0)
                continue
            try:
                if not imu.data_ready():
                    if time.monotonic() - last_sample > self.cfg['stall_timeout_sec']:
                        self.get_logger().warning(
                            'LSM6DSV16X stopped producing samples; configuring it again.')
                        imu = None
                    else:
                        self._stop.wait(poll_sec)
                    continue
                accel, gyro = imu.read()
            except OSError as exc:
                self.errors += 1
                self.get_logger().warning(f'I2C error reading the LSM6DSV16X: {exc}',
                                          throttle_duration_sec=2.0)
                if time.monotonic() - last_sample > self.cfg['stall_timeout_sec']:
                    imu = None
                self._stop.wait(poll_sec)
                continue
            last_sample = time.monotonic()
            try:
                self.publisher.publish(self.make_message(accel, gyro))
            except Exception:  # noqa: B902 - rclpy raises RCLError once shut down
                if self._stop.is_set() or not rclpy.ok():
                    return  # Ctrl+C: ROS shut down while this thread published
                raise
            self.published += 1

    def make_message(self, accel, gyro):
        msg = Imu()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.header.frame_id = self.cfg['frame_id']
        msg.orientation_covariance[0] = -1.0  # orientation not estimated
        msg.linear_acceleration.x, msg.linear_acceleration.y, msg.linear_acceleration.z = accel
        msg.angular_velocity.x, msg.angular_velocity.y, msg.angular_velocity.z = gyro
        return msg

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=1.0)


def main(args=None):
    rclpy.init(args=args)
    node = Lsm6dsv16xImuNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.stop()
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
