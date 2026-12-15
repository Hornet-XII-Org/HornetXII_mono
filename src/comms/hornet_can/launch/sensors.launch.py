"""Launch the C++ CAN bridge in receive-only sensor mode (TX disabled)."""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('led_enabled', default_value='false'),
        Node(
            package='hornet_can',
            executable='can_vehicle_bridge',
            name='can_vehicle_bridge',
            output='screen',
            parameters=[{
                'channel': ParameterValue(LaunchConfiguration('channel'), value_type=str),
                'enable_tx': False,
                'use_sim_time': False,
            }],
        ),
        Node(
            package='hornet_can',
            executable='can_led_node',
            name='can_led_node',
            output='screen',
            condition=IfCondition(LaunchConfiguration('led_enabled')),
            parameters=[{'use_sim_time': False}],
        ),
    ])
