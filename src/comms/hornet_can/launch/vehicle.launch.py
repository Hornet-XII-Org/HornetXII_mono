"""Launch the C++ CAN vehicle bridge and optional Python SPI LED monitor."""
import os
import yaml

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def _led_fallback_params(params_file):
    """Also read LED keys placed under can_vehicle_bridge for single-block YAMLs."""
    try:
        with open(os.path.expanduser(params_file), encoding='utf-8') as f:
            doc = yaml.safe_load(f) or {}
    except Exception:
        return {}
    bridge = (doc.get('can_vehicle_bridge') or {}).get('ros__parameters') or {}
    return {
        k: bridge[k]
        for k in ('led_pixel_count', 'leak_threshold_kpa', 'battery_threshold_v')
        if k in bridge
    }


def _launch_nodes(context):
    params_file = LaunchConfiguration('params_file').perform(context)
    led_fallback = _led_fallback_params(params_file)
    return [
        Node(
            package='hornet_can',
            executable='can_vehicle_bridge',
            name='can_vehicle_bridge',
            output='screen',
            parameters=[
                params_file,
                {
                    'channel': LaunchConfiguration('channel').perform(context),
                    'enable_tx': LaunchConfiguration('enable_tx').perform(context).lower() == 'true',
                    'ignore_servo_stale': LaunchConfiguration('ignore_servo_stale').perform(context).lower() == 'true',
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
            parameters=[led_fallback, params_file, {'use_sim_time': False}],
        ),
    ]


def generate_launch_description():
    default_params = os.path.join(
        get_package_share_directory('hornet_can'), 'config', 'vehicle.yaml')
    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=default_params),
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('enable_tx', default_value='false'),
        DeclareLaunchArgument('led_enabled', default_value='false'),
        DeclareLaunchArgument('ignore_servo_stale', default_value='true'),
        OpaqueFunction(function=_launch_nodes),
    ])
