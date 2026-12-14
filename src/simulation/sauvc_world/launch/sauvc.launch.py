import os
import sys
import xml.etree.ElementTree as ET

import yaml

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (AppendEnvironmentVariable, DeclareLaunchArgument, IncludeLaunchDescription, OpaqueFunction)
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def launch_setup(context):
    mode = LaunchConfiguration('mode').perform(context)
    robot = LaunchConfiguration('robot').perform(context)
    pkg = get_package_share_directory("sauvc_world")
    sim_share = get_package_share_directory("auv_sims")

    # Pool-only world: DAVE's ocean world without its sea surface and seabed.
    world = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(
            get_package_share_directory('ros_gz_sim'), 'launch', 'gz_sim.launch.py')),
        launch_arguments={'gz_args': '-r ' + os.path.join(
            pkg, 'worlds', 'sauvc_pool.world')}.items(),
    )

    thruster_bridge = Node(
        package='ros_gz_bridge', executable='parameter_bridge',
        name='bluerov_thruster_bridge',
        parameters=[{'config_file': os.path.join(
            sim_share, 'config', 'gz_bridge.yaml')}],
        output='screen',
    )

    state_bridge = Node(
        package='ros_gz_bridge', executable='parameter_bridge',
        name='bluerov_state_bridge',
        arguments=[
            '/model/bluerov2/odometry@nav_msgs/msg/Odometry[gz.msgs.Odometry',
            '/model/bluerov2/imu@sensor_msgs/msg/Imu[gz.msgs.IMU',
            '/world/oceans_waves/model/bluerov2/joint_state@sensor_msgs/msg/JointState[gz.msgs.Model',
            '/model/bluerov2/camera/left@sensor_msgs/msg/Image[gz.msgs.Image',
            '/model/bluerov2/camera/right@sensor_msgs/msg/Image[gz.msgs.Image',
            '/model/bluerov2/camera/down@sensor_msgs/msg/Image[gz.msgs.Image',
            '/model/bluerov2/camera/left/camera_info@sensor_msgs/msg/CameraInfo[gz.msgs.CameraInfo',
            '/model/bluerov2/camera/right/camera_info@sensor_msgs/msg/CameraInfo[gz.msgs.CameraInfo',
            '/model/bluerov2/camera/down/camera_info@sensor_msgs/msg/CameraInfo[gz.msgs.CameraInfo',
        ],
        output='screen',
    )

    # Where the robot starts. Qualification start line: 1 m wide section of the
    # shallow short wall, AUV faces +x along the 50 m axis toward the gate. Finals
    # start zone (140 x 140 cm) on the south long wall of the deep section; AUV
    # faces +y (across the swimming lanes). The three qualification arenas of the
    # `arena` layout are lanes 1 (south) to 3 (north); lane 2 is the single
    # qualification layout's start.
    starts = {
        'finals': ("10.5", "-11.8", "-0.65", "1.5707963"),
        'qualification': ("-24.4", "0", "-0.65", "0"),
        'qualification_1': ("-24.4", "-10", "-0.65", "0"),
        'qualification_2': ("-24.4", "0", "-0.65", "0"),
        'qualification_3': ("-24.4", "10", "-0.65", "0"),
    }
    start = LaunchConfiguration('start').perform(context)
    if not start:
        start = 'qualification' if mode == 'qualification' else 'finals'
    if start not in starts:
        raise ValueError(f"start must be one of {sorted(starts)}, got '{start}'")
    robot_pose = starts[start]

    spawn_robot = Node(
        package="ros_gz_sim",
        executable="create",
        arguments=[
            "-world", "oceans_waves",
            "-file", os.path.join(pkg, "models", "robot", "model.sdf"),
            "-name", "bluerov2",
            "-x", robot_pose[0],
            "-y", robot_pose[1],
            "-z", robot_pose[2],
            "-Y", robot_pose[3],
        ],
        output='screen',
    )

    # Props (positions, sizes, sources) live in config/field_objects.yaml, shared
    # with sim_object_detection's fake detector so both agree on where things are.
    with open(os.path.join(pkg, 'config', 'field_objects.yaml')) as f:
        layouts = yaml.safe_load(f)
    if mode not in layouts:
        raise ValueError(f"mode must be one of {sorted(layouts)}, got '{mode}'")
    field_objects = [(o['model'], o['name'], o['x'], o['y'], o['z'], o['yaw'])
                     for o in layouts[mode]]
    spawn_field = [
        Node(
            package="ros_gz_sim",
            executable="create",
            arguments=[
                "-world", "oceans_waves",
                "-file", os.path.join(pkg, "models", model, "model.sdf"),
                "-name", name,
                "-x", str(x), "-y", str(y), "-z", str(z), "-Y", str(yaw),
            ],
            output="screen",
        )
        for model, name, x, y, z, yaw in field_objects
    ]

    spawn_pool = Node(
        package="ros_gz_sim",
        executable="create",
        arguments=[
            "-world", "oceans_waves",
            "-file", os.path.join(
                pkg, "models", "pool", "poolWalls.sdf"
            ),
            "-name", "pool_walls",
            "-x", "0",
            "-y", "0",
            "-z", "0",
        ],
        output="screen",
    )

    if robot == 'hornet':
        # Hornet's spawn, robot_state_publisher and bridges live in hornet_sim.
        sys.path.insert(0, os.path.join(
            get_package_share_directory('hornet_sim'), 'launch'))
        import hornet_description
        robot_paths = hornet_description.resource_paths()
        robot_nodes = hornet_description.robot_nodes(*robot_pose)
    else:
        robot_paths = []
        robot_nodes = [thruster_bridge, state_bridge, spawn_robot]

    fake_detection = []
    if LaunchConfiguration('fake_detection').perform(context).lower() == 'true':
        fake_detection = [IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('sim_object_detection'),
                'launch', 'fake_detection.launch.py')),
            launch_arguments={
                'mode': mode,
                'odom_topic': f'/model/{robot}/odometry',
                'stereo': LaunchConfiguration('stereo'),
            }.items(),
        )]

    return [
        AppendEnvironmentVariable(
            'GZ_SIM_RESOURCE_PATH', os.path.join(pkg, 'models')),
        *robot_paths,  # before `world`: Gazebo reads the path once at startup
        world,
        *robot_nodes,
        *spawn_field,
        spawn_pool,
        *fake_detection,
    ]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument(
            'mode', default_value='finals',
            description="Course layout: 'finals', 'qualification', or 'arena' "
                        "(both at once, as in the 2027 arena)"),
        DeclareLaunchArgument(
            'start', default_value='',
            description="Robot start: 'finals', 'qualification', 'qualification_1', "
                        "'qualification_2' or 'qualification_3'. Empty = the mode's own "
                        "start ('qualification' for mode:=qualification, else 'finals')"),
        DeclareLaunchArgument(
            'robot', default_value='bluerov2',
            description="Robot to spawn: 'bluerov2' or 'hornet'"),
        DeclareLaunchArgument(
            'fake_detection', default_value='false',
            description="'true' also starts sim_object_detection's fake detector, "
                        "which publishes prop positions on /objects/<type>/position"),
        DeclareLaunchArgument(
            'stereo', default_value='false',
            description="With fake_detection:=true, 'true' fakes front stereo pixels and "
                        "starts pnl's depth_estimation node to triangulate them"),
        OpaqueFunction(function=launch_setup),
    ])