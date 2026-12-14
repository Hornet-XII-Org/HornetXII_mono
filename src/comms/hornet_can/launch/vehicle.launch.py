"""Sensor/LED telemetry plus explicitly enabled vehicle TX; never auto-arms."""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    default = os.path.join(get_package_share_directory('hornet_can'), 'config', 'vehicle.yaml')
    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=default),
        DeclareLaunchArgument('interface', default_value='socketcan'),
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('enable_tx', default_value='false'),
        DeclareLaunchArgument('enable_hardware', default_value='false'),
        DeclareLaunchArgument('led_enabled', default_value='false'),
        DeclareLaunchArgument('ignore_servo_stale', default_value='false',
                              description='Thruster-only mode: only servo-stale bit 0x40 is advisory'),
        Node(package='hornet_can', executable='can_vehicle_bridge', output='screen',
             parameters=[LaunchConfiguration('params_file'), {
                 **{name: ParameterValue(LaunchConfiguration(name), value_type=str)
                    for name in ('interface', 'channel')},
                 **{name: ParameterValue(LaunchConfiguration(name), value_type=bool)
                    for name in ('enable_tx', 'enable_hardware', 'led_enabled', 'ignore_servo_stale')},
                 'use_sim_time': False,
             }]),
    ])
