"""Start the fake object detector next to an already-running SAUVC sim.

  ros2 launch sim_object_detection fake_detection.launch.py
  ros2 launch sim_object_detection fake_detection.launch.py mode:=qualification realistic:=true
  ros2 launch sim_object_detection fake_detection.launch.py stereo:=true   # + depth_estimation
"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    config = os.path.join(
        get_package_share_directory('sim_object_detection'), 'config', 'fake_detector.yaml')
    args = [
        DeclareLaunchArgument('mode', default_value='finals',
                              description="Course layout: 'finals', 'qualification' or 'arena'"),
        DeclareLaunchArgument('odom_topic', default_value='/model/hornet/odometry',
                              description='Ground-truth odometry of the robot'),
        DeclareLaunchArgument('realistic', default_value='false',
                              description='true: camera FOV/range, noise and dropouts'),
        DeclareLaunchArgument('stereo', default_value='false',
                              description='true: front stereo pixels triangulated by '
                                          'hornet_depth (implies realistic)'),
    ]
    node = Node(
        package='sim_object_detection',
        executable='fake_detector_node',
        name='fake_object_detector',
        parameters=[config, {
            'mode': LaunchConfiguration('mode'),
            'odom_topic': LaunchConfiguration('odom_topic'),
            'realistic': ParameterValue(LaunchConfiguration('realistic'), value_type=bool),
            'stereo': ParameterValue(LaunchConfiguration('stereo'), value_type=bool),
            'use_sim_time': True,
        }],
        output='screen',
    )
    # PL's real depth node, fed by the fake stereo pixels, with the sim calibration
    # (the same YAMLs the fake detector projects with).
    calib = os.path.join(get_package_share_directory('hornet_front_camera'), 'config', 'sim')
    depth = Node(
        package='hornet_depth',
        executable='depth_estimation_node',
        parameters=[
            os.path.join(get_package_share_directory('hornet_depth'), 'config', 'depth.yaml'),
            {'left_yaml': os.path.join(calib, 'left.yaml'),
             'right_yaml': os.path.join(calib, 'right.yaml'),
             'use_sim_time': True}],
        condition=IfCondition(LaunchConfiguration('stereo')),
        output='screen',
    )
    return LaunchDescription([*args, node, depth])
