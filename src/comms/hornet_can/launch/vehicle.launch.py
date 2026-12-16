"""Launch the C++ CAN vehicle bridge and optional Python SPI LED monitor."""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    default_params = os.path.join(
        get_package_share_directory('hornet_can'), 'config', 'vehicle.yaml')
    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=default_params),
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('enable_tx', default_value='false'),
        DeclareLaunchArgument('led_enabled', default_value='false'),
        DeclareLaunchArgument('ignore_servo_stale', default_value='true'),
        Node(
            package='hornet_can',
            executable='can_vehicle_bridge',
            name='can_vehicle_bridge',
            output='screen',
            parameters=[
                LaunchConfiguration('params_file'),
                {
                    'channel': ParameterValue(LaunchConfiguration('channel'), value_type=str),
                    'enable_tx': ParameterValue(LaunchConfiguration('enable_tx'), value_type=bool),
                    'ignore_servo_stale': ParameterValue(
                        LaunchConfiguration('ignore_servo_stale'), value_type=bool),
                    'use_sim_time': False,
                },
            ],
        ),
        Node(
            package='hornet_can',
            executable='can_led_node',
            name='can_led_node',
            output='screen',
            condition=IfCondition(LaunchConfiguration('led_enabled')),
            parameters=[LaunchConfiguration('params_file'), {'use_sim_time': False}],
        ),
    ])
