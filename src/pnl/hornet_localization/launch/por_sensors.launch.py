"""Receive physical CAN sensors and publish depth/yaw only; no actuation."""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('use_imu', default_value='true',
                              description='Fuse /sensors/imu into yaw (false = magnetometer only)'),
        DeclareLaunchArgument('use_mag', default_value='false',
                              description='Use the magnetometer at all (false: it is broken; yaw is gyro-only, '
                                          'relative to the heading at startup)'),
        DeclareLaunchArgument('use_mag_yaw', default_value='false',
                              description='Let the magnetometer correct IMU yaw (false = gyro only; it is disturbed by the thrusters)'),
        Node(
            package='hornet_can',
            executable='can_vehicle_bridge',
            name='can_vehicle_bridge',
            output='screen',
            parameters=[{
                'channel': ParameterValue(LaunchConfiguration('channel'), value_type=str),
                'enable_tx': False,
                'use_sim_time': False,
            }]),
        Node(
            package='hornet_localization',
            executable='bad_localization',
            output='screen',
            parameters=[{
                'mag_topic': '/sensors/magnetic_field',
                'pressure_topic': '/sensors/depth',
                'surface_pressure_topic': '/sensors/depth/surface_pressure',
                'use_imu': ParameterValue(LaunchConfiguration('use_imu'), value_type=bool),
                'use_mag_yaw': ParameterValue(LaunchConfiguration('use_mag_yaw'), value_type=bool),
                'use_mag': ParameterValue(LaunchConfiguration('use_mag'), value_type=bool),
                # IMU board is upside down: chip faces down, its Y points forward, X left.
                'imu_axes': 'y,x,-z',
                'use_sim_time': False,
            }]),
    ])
