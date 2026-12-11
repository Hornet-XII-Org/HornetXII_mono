#!/usr/bin/env python3
"""DAVE's pressure plugin publishes noise-free pressure. Add Gaussian noise like the real
Bar30 (MS5837-30BA) and republish /model/hornet/depth_raw as /model/hornet/depth (Pa).
Settings: hornet_params.yaml depth: (noise_enabled, noise_std_kpa)."""
import os
import random

import yaml
import rclpy
from ament_index_python.packages import get_package_share_directory
from rclpy.node import Node
from sensor_msgs.msg import FluidPressure


class DepthNoise(Node):
    def __init__(self):
        super().__init__('depth_noise')
        with open(os.path.join(get_package_share_directory('hornet_sim'),
                               'config', 'hornet_params.yaml')) as f:
            d = yaml.safe_load(f)['depth']
        self.std_pa = d['noise_std_kpa'] * 1000.0 if d['noise_enabled'] else 0.0
        self.pub = self.create_publisher(FluidPressure, '/model/hornet/depth', 10)
        self.create_subscription(FluidPressure, '/model/hornet/depth_raw', self.cb, 10)

    def cb(self, msg):
        msg.fluid_pressure += random.gauss(0.0, self.std_pa)
        msg.variance = self.std_pa ** 2
        self.pub.publish(msg)


def main():
    rclpy.init()
    rclpy.spin(DepthNoise())


if __name__ == '__main__':
    main()
