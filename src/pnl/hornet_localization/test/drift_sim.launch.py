"""Open the original 50 m drift pool paused and hold Hornet at its start."""

import atexit
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from ament_index_python.packages import get_package_share_directory as share
from launch import LaunchDescription
from launch.actions import AppendEnvironmentVariable, ExecuteProcess, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch_ros.actions import Node


def _drift_world():
    # Reproduce the survey's open DAVE pool, without the qualification gate.
    scene = ET.parse(Path(share('dave_worlds')) / 'worlds/dave_ocean_waves.world')
    ocean = scene.getroot().find('world')
    for model in ocean.findall('include'):
        if model.findtext('uri').strip().endswith(
                ('Coast Water', 'Sand Heightmap', 'North East Down frame')):
            ocean.remove(model)
    graphics = ocean.find('scene')
    graphics.remove(graphics.find('sky'))
    graphics.find('shadows').text = 'false'
    ocean.find('physics/real_time_factor').text = '2.0'
    folder = TemporaryDirectory(prefix='hornet-drift-')
    atexit.register(folder.cleanup)
    world = Path(folder.name) / 'drift.sdf'
    scene.write(world, encoding='utf-8', xml_declaration=True)
    return world


def generate_launch_description():
    sys.path.insert(0, str(Path(share('hornet_sim')) / 'launch'))
    try:
        import hornet_description
    finally:
        sys.path.pop(0)

    pool = Path(share('sauvc_world')) / 'models'
    gazebo = Path(share('ros_gz_sim')) / 'launch/gz_sim.launch.py'
    control = Path(share('auv_navigation')) / 'config/qualification.yaml'
    course = Path(__file__).with_name('drift_course.py')
    return LaunchDescription([
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', str(pool)),
        *hornet_description.resource_paths(),
        # Use only the survey's low-level PID gains, not a waypoint executor.
        Node(package='auv_controls', executable='PIDController', output='screen',
             parameters=[str(control), {'use_sim_time': True}],
             remappings=[('/reference', '/drift/reference')]),
        ExecuteProcess(cmd=[sys.executable, '-B', str(course), 'hold'], output='screen'),
        # No -r: start paused so ESKF and optical flow can subscribe before motion.
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(str(gazebo)),
            launch_arguments={'gz_args': str(_drift_world()), 'on_exit_shutdown': 'true'}.items()),
        Node(package='ros_gz_sim', executable='create', name='spawn_pool_walls',
             arguments=['-world', 'oceans_waves', '-name', 'pool_walls', '-file',
                        str(pool / 'pool/poolWalls.sdf')], output='screen'),
        *hornet_description.robot_nodes(x=0., y=-5.2, z=-.81, yaw=0.),
    ])
