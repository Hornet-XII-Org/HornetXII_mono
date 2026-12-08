#!/usr/bin/env python3
"""Gazebo's magnetometer reports gauss; sensor_msgs/MagneticField is tesla (REP-103).
Republish /model/hornet/magnetometer (gauss) as /sensors/magnetic_field (tesla)."""
import rclpy
from rclpy.node import Node
from sensor_msgs.msg import MagneticField

GAUSS_TO_TESLA = 1e-4


class MagGaussToTesla(Node):
    def __init__(self):
        super().__init__('mag_gauss_to_tesla')
        self.pub = self.create_publisher(MagneticField, '/sensors/magnetic_field', 10)
        self.create_subscription(MagneticField, '/model/hornet/magnetometer', self.cb, 10)

    def cb(self, msg):
        f = msg.magnetic_field
        f.x *= GAUSS_TO_TESLA
        f.y *= GAUSS_TO_TESLA
        f.z *= GAUSS_TO_TESLA
        msg.magnetic_field_covariance = [c * GAUSS_TO_TESLA ** 2
                                         for c in msg.magnetic_field_covariance]
        self.pub.publish(msg)


def main():
    rclpy.init()
    rclpy.spin(MagGaussToTesla())


if __name__ == '__main__':
    main()
