"""Use the installed Hornet simulator and DAVE world with an open pool."""
from pathlib import Path
import sys
import os
import xml.etree.ElementTree as ET

from ament_index_python.packages import get_package_share_directory as share
from launch import LaunchDescription
from launch.actions import AppendEnvironmentVariable, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch_ros.actions import Node

sys.path.insert(0, str(Path(share('hornet_sim')) / 'launch'))
import hornet_description


def generate_launch_description():
    # Gazebo's bridge offers reliable images. Do not silently downgrade on typos.
    reliable = os.environ.get('SURVEY_RELIABLE', 'true').strip().lower()
    if reliable not in ('true', 'false'):
        raise ValueError('SURVEY_RELIABLE must be true or false')
    pool = Path(share('sauvc_world')) / 'models'
    world = Path(share('ros_gz_sim')) / 'launch/gz_sim.launch.py'
    scene = ET.parse(Path(share('dave_worlds')) / 'worlds/dave_ocean_waves.world')
    ocean = scene.getroot().find('world')
    # Keep the pool and physics. Omit cosmetic ocean assets outside the pool.
    for model in ocean.findall('include'):
        if model.findtext('uri').strip().endswith(('Coast Water', 'Sand Heightmap', 'North East Down frame')):
            ocean.remove(model)
    graphics = ocean.find('scene')
    graphics.remove(graphics.find('sky'))
    graphics.find('shadows').text = 'false'
    ocean.find('physics/real_time_factor').text = '2.0'
    scene_path = Path(os.environ['ROS_LOG_DIR']).resolve().parent / 'survey.sdf'
    scene.write(scene_path, encoding='utf-8', xml_declaration=True)
    flow = Path(share('optical_flow')) / 'config'
    localization = Path(share('hornet_localization')) / 'launch/ekf_localization.launch.py'
    control = Path(share('auv_navigation')) / 'config/qualification.yaml'
    return LaunchDescription([
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', str(pool)),
        *hornet_description.resource_paths(),
        Node(package='auv_controls', executable='PIDController', output='screen',
             parameters=[str(control), {'use_sim_time': True}]),
        IncludeLaunchDescription(PythonLaunchDescriptionSource(str(localization)),
                                 launch_arguments={'use_sim': 'true', 'robot': 'hornet'}.items()),
        Node(package='optical_flow', executable='optical_flow_node', output='screen',
             parameters=[str(flow/'optical_flow.yaml'), {'use_sim_time': True,
                         'calibration_file': str(flow/'hornet_sim_bottom_camera.yaml'),
                         'input_reliable': reliable == 'true',
                         'opencv_threads': 1}],
             remappings=[('/bottom/image_rect', '/model/hornet/camera/bottom')]),
        IncludeLaunchDescription(PythonLaunchDescriptionSource(str(world)),
                                 launch_arguments={'gz_args': f'-r {scene_path}'}.items()),
        Node(package='ros_gz_sim', executable='create', name='spawn_pool_walls',
             arguments=['-world', 'oceans_waves', '-name', 'pool_walls', '-file',
                        str(pool / 'pool/poolWalls.sdf')], output='screen'),
        *hornet_description.robot_nodes(x=0., y=-5.2, z=-.81, yaw=0.),
    ])
