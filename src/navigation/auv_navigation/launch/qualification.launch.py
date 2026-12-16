"""Start navigation against an already-running simulation, never another Gazebo."""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from auv_navigation.scenario import load_gate_parameters


def launch_setup(context):
    sim_time = {'use_sim_time': ParameterValue(LaunchConfiguration('use_sim_time'), value_type=bool)}
    course = get_package_share_directory('sauvc_world')
    lane = LaunchConfiguration('lane').perform(context).strip()
    if lane and lane not in ('1', '2', '3'):
        raise ValueError(f"lane must be 1, 2, 3 or empty, got '{lane}'")
    geometry = load_gate_parameters(LaunchConfiguration('field_objects_file').perform(context),
                                    os.path.join(course, 'models'),
                                    int(lane) if lane else None)
    return [
        Node(package='auv_controls', executable='PIDController', output='screen',
             condition=IfCondition(LaunchConfiguration('start_controller')),
             parameters=[LaunchConfiguration('config'), sim_time, {
                 'state_topic': LaunchConfiguration('state_topic'),
             }]),
        Node(package='auv_navigation', executable='waypoint_executor', output='screen',
             parameters=[LaunchConfiguration('config'), sim_time, geometry, {
                 'state_topic': LaunchConfiguration('state_topic'),
                 'autostart': ParameterValue(LaunchConfiguration('autostart'), value_type=bool),
             }]),
    ]


def generate_launch_description():
    config = os.path.join(get_package_share_directory('auv_navigation'), 'config', 'qualification.yaml')
    course = os.path.join(get_package_share_directory('sauvc_world'), 'config', 'field_objects.yaml')
    return LaunchDescription([
        DeclareLaunchArgument('use_sim_time', default_value='true'),
        DeclareLaunchArgument('start_controller', default_value='true'),
        DeclareLaunchArgument('autostart', default_value='false'),
        DeclareLaunchArgument('config', default_value=config),
        DeclareLaunchArgument('state_topic', default_value='/model/hornet/odometry'),
        DeclareLaunchArgument('field_objects_file', default_value=course),
        # Empty: the single gate of mode:=qualification. 1-3: that lane's gate in
        # mode:=arena; start the sim with the matching start:=qualification_<lane>.
        DeclareLaunchArgument('lane', default_value='',
                              description="Arena qualification lane 1-3, or empty for "
                                          "mode:=qualification's single gate"),
        OpaqueFunction(function=launch_setup),
    ])
