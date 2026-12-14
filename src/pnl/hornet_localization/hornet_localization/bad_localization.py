#!/usr/bin/env python3
"""Publish partial ENU odometry from pressure and a calibrated magnetometer.

Test version: ignore input frame IDs and use the readings directly.
Assume a level AUV, magnetic axes forward/left/up, and pressure at the body origin.
Only z and yaw are measured. Configure parameters at startup.
"""

import math
from types import SimpleNamespace

import message_filters
import rclpy
from nav_msgs.msg import Odometry
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import FluidPressure, MagneticField


UNOBSERVED_VARIANCE = 1.0e6


def pressure_to_z(pressure_pa, surface_pressure_pa, density, gravity,
                  surface_z):
    """ENU height from hydrostatic pressure at the body origin."""
    depth = (pressure_pa - surface_pressure_pa) / (density * gravity)
    return surface_z - depth


def magnetic_yaw(bx, by, declination, world_yaw_offset):
    """ENU yaw from a magnetic field in level FLU body coordinates.

    Declination is positive east of true North. The optional world offset
    rotates ENU headings into a differently aligned output world frame.
    """
    yaw = math.pi / 2 - math.atan2(by, bx) - declination + world_yaw_offset
    return math.atan2(math.sin(yaw), math.cos(yaw))


class DepthYawOdometry(Node):
    def __init__(self, **node_kwargs):
        super().__init__('depth_yaw_odom', **node_kwargs)
        defaults = {
            'mag_topic': '/model/hornet/magnetometer',
            'pressure_topic': '/model/hornet/depth',
            'odom_topic': '/localization/odometry',
            'odom_frame': 'odom',
            'base_frame': 'base_link',
            'surface_pressure_pa': 101325.0,
            'surface_pressure_topic': '',
            'water_density': 1000.0,
            'gravity': 9.80665,
            'surface_z_m': 0.0,
            'magnetic_declination_rad': 0.0,
            'world_yaw_offset_rad': 0.0,
            'z_variance_floor': 0.0004,  # (0.02 m)^2
            'yaw_variance_floor': math.radians(5.0)**2,
            'sync_slop_sec': 0.05,
            'sync_queue_size': 30,
        }
        self.cfg = {
            name: self.declare_parameter(name, value).value
            for name, value in defaults.items()
        }
        cfg = self.cfg
        self.publisher = self.create_publisher(Odometry, cfg['odom_topic'], 10)
        self.mag_sub = message_filters.Subscriber(
            self, MagneticField, cfg['mag_topic'],
            qos_profile=qos_profile_sensor_data)
        self.pressure_sub = message_filters.Subscriber(
            self, FluidPressure, cfg['pressure_topic'],
            qos_profile=qos_profile_sensor_data)
        subscribers = [self.mag_sub, self.pressure_sub]
        callback = self.sensor_callback
        if cfg['surface_pressure_topic']:
            self.surface_pressure_sub = message_filters.Subscriber(
                self, FluidPressure, cfg['surface_pressure_topic'],
                qos_profile=qos_profile_sensor_data)
            # Match the two halves of a pressure packet exactly before allowing
            # approximate magnetic matching to consume either half. Otherwise a
            # dropped half can leave the three-way approximate join out of phase.
            self.pressure_pair_filter = message_filters.SimpleFilter()
            self.pressure_synchronizer = message_filters.TimeSynchronizer(
                [self.pressure_sub, self.surface_pressure_sub],
                queue_size=cfg['sync_queue_size'])
            self.pressure_synchronizer.registerCallback(
                self.pressure_pair_callback)
            subscribers = [self.mag_sub, self.pressure_pair_filter]
            callback = self.paired_sensor_callback
        self.synchronizer = message_filters.ApproximateTimeSynchronizer(
            subscribers,
            queue_size=cfg['sync_queue_size'], slop=cfg['sync_slop_sec'])
        self.synchronizer.registerCallback(callback)
        self.get_logger().info(
            f"Publishing z/yaw on {cfg['odom_topic']}; ignoring input frame IDs.")

    def pressure_pair_callback(self, pressure, surface_pressure):
        self.pressure_pair_filter.signalMessage(SimpleNamespace(
            header=pressure.header, measurement=pressure,
            reference=surface_pressure))

    def paired_sensor_callback(self, mag, pair):
        self.sensor_callback(mag, pair.measurement, pair.reference)

    def sensor_callback(self, mag, pressure, surface_pressure=None):
        cfg = self.cfg
        field = mag.magnetic_field
        if cfg['surface_pressure_topic'] and (
                surface_pressure is None or
                pressure.header.stamp != surface_pressure.header.stamp):
            return
        surface_pressure_pa = (
            surface_pressure.fluid_pressure if surface_pressure is not None
            else cfg['surface_pressure_pa'])
        if not all(math.isfinite(value) and value > 0.0 for value in (
                pressure.fluid_pressure, surface_pressure_pa)):
            return
        if not all(math.isfinite(value) for value in (field.x, field.y, field.z)):
            return
        z = pressure_to_z(
            pressure.fluid_pressure, surface_pressure_pa,
            cfg['water_density'], cfg['gravity'], cfg['surface_z_m'])
        yaw = magnetic_yaw(
            field.x, field.y, cfg['magnetic_declination_rad'],
            cfg['world_yaw_offset_rad'])

        print(f"z: {z}, yaw: {yaw}")

        odom = Odometry()
        # Depth is measured at this stamp; magnetic data is within sync_slop_sec.
        odom.header.stamp = pressure.header.stamp
        odom.header.frame_id = cfg['odom_frame']
        odom.child_frame_id = cfg['base_frame']
        odom.pose.pose.position.z = z
        odom.pose.pose.orientation.z = math.sin(yaw / 2.0)
        odom.pose.pose.orientation.w = math.cos(yaw / 2.0)

        # Odometry cannot omit fields. Zeros elsewhere are unknown placeholders.
        for i in range(6):
            odom.pose.covariance[7*i] = UNOBSERVED_VARIANCE
            odom.twist.covariance[7*i] = UNOBSERVED_VARIANCE
        odom.pose.covariance[14] = cfg['z_variance_floor']
        odom.pose.covariance[35] = cfg['yaw_variance_floor']
        self.publisher.publish(odom)


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = DepthYawOdometry()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()