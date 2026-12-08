"""Launch the horizontal EKF localization pipeline (no Madgwick)."""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def generate_launch_description() -> LaunchDescription:
    use_sim = LaunchConfiguration('use_sim')
    sim_time = {'use_sim_time': ParameterValue(use_sim, value_type=bool)}
    ekf_config = PathJoinSubstitution([
        FindPackageShare('hornet_localization'),
        'config',
        'ekf.yaml',
    ])

    return LaunchDescription([
        DeclareLaunchArgument(
            'use_sim',
            default_value='false',
            description='Start sim_imu_adapter_node and use /clock.',
        ),
        Node(
            package='hornet_localization',
            executable='sim_imu_adapter_node',
            name='sim_imu_adapter_node',
            output='screen',
            parameters=[sim_time],
            condition=IfCondition(use_sim),
        ),
        Node(
            package='hornet_localization',
            executable='ekf_localization_node',
            name='ekf_localization_node',
            output='screen',
            parameters=[ekf_config, sim_time],
        ),
        Node(
            package='tf2_ros',
            executable='static_transform_publisher',
            name='map_to_odom_static_transform',
            output='screen',
            arguments=['--frame-id', 'map', '--child-frame-id', 'odom'],
            parameters=[sim_time],
        ),
    ])