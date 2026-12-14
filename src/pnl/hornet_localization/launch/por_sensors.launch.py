"""Receive physical CAN sensors and publish depth/yaw only; no actuation.

This intentionally does not launch the POR demo/controller or arm anything.
"""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('interface', default_value='socketcan'),
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('log_directory', default_value='~/.ros/hornet_can/sensors'),
        Node(
            package='hornet_can', executable='can_sensor_bridge',
            output='screen',
            parameters=[{
                'interface': ParameterValue(LaunchConfiguration('interface'), value_type=str),
                'channel': ParameterValue(LaunchConfiguration('channel'), value_type=str),
                'log_directory': ParameterValue(LaunchConfiguration('log_directory'), value_type=str),
                'use_sim_time': False,
            }]),
        Node(
            package='hornet_localization', executable='bad_localization',
            output='screen',
            parameters=[{
                'mag_topic': '/sensors/magnetic_field',
                'pressure_topic': '/sensors/depth',
                'surface_pressure_topic': '/sensors/depth/surface_pressure',
                'use_sim_time': False,
            }]),
    ])