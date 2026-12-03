"""Show Hornet (static) in an empty Gazebo world, with TF from robot_state_publisher."""
import os
import sys

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import IncludeLaunchDescription, SetEnvironmentVariable
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch_ros.actions import Node

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hornet_description  # noqa: E402


def generate_launch_description():
    share = get_package_share_directory('hornet_sim')
    return LaunchDescription([
        # Let Gazebo resolve package:// meshes from both packages.
        SetEnvironmentVariable('GZ_SIM_RESOURCE_PATH', os.path.dirname(share)),
        Node(package='robot_state_publisher', executable='robot_state_publisher',
             parameters=[{'robot_description': hornet_description.build(static=True),
                          'use_sim_time': True}],
             output='screen'),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('ros_gz_sim'), 'launch', 'gz_sim.launch.py')),
            launch_arguments={'gz_args': '-r empty.sdf'}.items()),
        Node(package='ros_gz_sim', executable='create',
             arguments=['-topic', 'robot_description', '-name', 'hornet', '-z', '0.5'],
             output='screen'),
        Node(package='ros_gz_bridge', executable='parameter_bridge',
             arguments=['/clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock'],
             output='screen'),
    ])
