"""Hornet alone in the empty SAUVC pool (no props), for float and thruster tests.

For the real courses use: ros2 launch sauvc_world sauvc.launch.py robot:=hornet
"""
import os
import sys

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import AppendEnvironmentVariable, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch_ros.actions import Node

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hornet_description  # noqa: E402


def generate_launch_description():
    world_pkg = get_package_share_directory('sauvc_world')
    return LaunchDescription([
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', os.path.join(world_pkg, 'models')),
        *hornet_description.resource_paths(),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('ros_gz_sim'), 'launch', 'gz_sim.launch.py')),
            launch_arguments={'gz_args': '-r ' + os.path.join(
                world_pkg, 'worlds', 'sauvc_pool.world')}.items()),
        Node(package='ros_gz_sim', executable='create', name='spawn_pool_walls',
             arguments=['-world', 'oceans_waves', '-name', 'pool_walls', '-file',
                        os.path.join(world_pkg, 'models', 'pool', 'poolWalls.sdf')],
             output='screen'),
        # Qualification start spot, 1 m deep, so we can watch it rise.
        *hornet_description.robot_nodes(x=-24.0, y=0, z=-1.0),
    ])
