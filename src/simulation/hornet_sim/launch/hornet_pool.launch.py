"""Hornet alone in the SAUVC pool, with 8 thrusters commanded on /hornet/thrusterN/cmd_thrust (N).

Expected: it floats up slowly, stays level, and settles at the surface.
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
    share = get_package_share_directory('hornet_sim')
    world_pkg = get_package_share_directory('sauvc_world')
    dave = get_package_share_directory('dave_demos')

    def spawn(name, args):
        return Node(package='ros_gz_sim', executable='create', name=f'spawn_{name}',
                    arguments=['-world', 'oceans_waves', '-name', name] + args,
                    output='screen')

    return LaunchDescription([
        # Let Gazebo resolve package:// meshes from both packages.
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', os.path.dirname(share)),
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', os.path.dirname(
            get_package_share_directory('assembly_software_test'))),
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', os.path.join(world_pkg, 'models')),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(dave, 'launch', 'dave_world.launch.py')),
            launch_arguments={'world_name': 'dave_ocean_waves'}.items()),
        Node(package='robot_state_publisher', executable='robot_state_publisher',
             parameters=[{'robot_description': hornet_description.build(static=False),
                          'use_sim_time': True}],
             output='screen'),
        spawn('pool_walls', ['-file', os.path.join(world_pkg, 'models', 'pool', 'poolWalls.sdf')]),
        # Qualification start spot, 1 m deep, so we can watch it rise.
        spawn('hornet', ['-topic', 'robot_description',
                         '-x', '-24.0', '-y', '0', '-z', '-1.0']),
        Node(package='ros_gz_bridge', executable='parameter_bridge',
             arguments=['/clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock',
                        '/model/hornet/odometry@nav_msgs/msg/Odometry[gz.msgs.Odometry']
                       # ROS -> Gazebo thrust commands (N): /hornet/thrusterN/cmd_thrust
                       + [f'/model/hornet/joint/thruster{n}_joint/cmd_thrust@std_msgs/msg/Float64]gz.msgs.Double'
                          for n in range(1, 9)],
             remappings=[(f'/model/hornet/joint/thruster{n}_joint/cmd_thrust',
                          f'/hornet/thruster{n}/cmd_thrust') for n in range(1, 9)],
             output='screen'),
    ])
