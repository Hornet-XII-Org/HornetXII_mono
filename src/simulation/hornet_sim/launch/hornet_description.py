"""Build Hornet's robot_description: xacro, then patch mech's meshes.

Mech's thruster meshes are 7.4 MB each (kept out of git), so visuals use our 2 mm
reduced copies in hornet_sim/meshes/<name>_visual.STL. All mech mesh collisions are
dropped (the buoyancy box replaces them). Mech's files stay untouched, so re-exports
just drop in.
"""
import os
import re
import xml.etree.ElementTree as ET

import xacro
from ament_index_python.packages import get_package_share_directory

MECH_PREFIX = 'package://assembly_software_test/'
MECH_THRUSTER = re.compile(r'package://assembly_software_test/meshes/(thr_\w+)\.STL$')


def build(static=True):
    share = get_package_share_directory('hornet_sim')
    doc = xacro.process_file(os.path.join(share, 'urdf', 'hornet.urdf.xacro'),
                             mappings={'static': str(static).lower()})
    root = ET.fromstring(doc.toxml())
    for link in root.findall('link'):
        for tag in ('visual', 'collision'):
            for el in link.findall(tag):
                mesh = el.find('geometry/mesh')
                if mesh is None:
                    continue
                m = MECH_THRUSTER.match(mesh.get('filename', ''))
                if tag == 'visual' and m:
                    mesh.set('filename', f'package://hornet_sim/meshes/{m.group(1)}_visual.STL')
                elif tag == 'collision' and mesh.get('filename', '').startswith(MECH_PREFIX):
                    # Mech's mesh collisions would add stray buoyancy (and graded buoyancy
                    # only supports boxes/spheres). The buoyancy_volume box replaces them.
                    link.remove(el)
    return ET.tostring(root, encoding='unicode')


def resource_paths():
    """Tell Gazebo where Hornet's meshes are. Must come BEFORE Gazebo starts in the
    launch list: Gazebo reads GZ_SIM_RESOURCE_PATH only once, at startup."""
    from launch.actions import AppendEnvironmentVariable
    return [AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', os.path.dirname(
                get_package_share_directory(p))) for p in ('hornet_sim', 'assembly_software_test')]

def get_camera_bridges() -> list[str]:
    positions = ['left', 'right', 'bottom']
    info_bridges = [
        f'/model/hornet/camera/{position}/camera_info@sensor_msgs/msg/CameraInfo[gz.msgs.CameraInfo'
        for position in positions
    ]
    image_bridges = [
        f'/model/hornet/camera/{position}@sensor_msgs/msg/Image[gz.msgs.Image'
        for position in positions
    ]
    return info_bridges + image_bridges

def set_world_location(world='oceans_waves'):
    """Move Gazebo's world to the pool location in hornet_params.yaml.
    DAVE's world file says Busan; this overrides it at runtime without editing DAVE."""
    import yaml
    from launch.actions import ExecuteProcess
    share = get_package_share_directory('hornet_sim')
    with open(os.path.join(share, 'config', 'hornet_params.yaml')) as f:
        loc = yaml.safe_load(f)['world_location']
    call = (f"gz service -s /world/{world}/set_spherical_coordinates"
            " --reqtype gz.msgs.SphericalCoordinates --reptype gz.msgs.Boolean --timeout 2000"
            f" --req 'surface_model: EARTH_WGS84, latitude_deg: {loc['latitude_deg']},"
            f" longitude_deg: {loc['longitude_deg']}'")
    # Gazebo can take a while to load the world, so retry for up to ~2 min.
    script = (f"for i in $(seq 60); do {call} | grep -q 'data: true'"
              " && echo 'World location set' && exit 0; sleep 2; done;"
              " echo 'ERROR: could not set world location'; exit 1")
    return ExecuteProcess(cmd=['bash', '-c', script], output='screen')


def robot_nodes(x='0', y='0', z='-1.0', yaw='0'):
    """Spawn Hornet plus its robot_state_publisher and bridges (Gazebo may already run).
    Put resource_paths() before the Gazebo world in the same launch list.

    Used by hornet_pool.launch.py and by sauvc_world's sauvc.launch.py (robot:=hornet).
    Topics: thrust in N on /hornet/thruster1..8/cmd_thrust, ground truth on
    /model/hornet/odometry, IMU on /sensors/imu (frame imu_link), magnetometer on
    /sensors/magnetic_field (tesla, frame mag_link), depth pressure on
    /model/hornet/depth (Pa).
    """
    from launch_ros.actions import Node

    return [
        set_world_location(),
        Node(package='robot_state_publisher', executable='robot_state_publisher',
             parameters=[{'robot_description': build(static=False), 'use_sim_time': True}],
             output='screen'),
        Node(package='ros_gz_sim', executable='create', name='spawn_hornet',
             arguments=['-world', 'oceans_waves', '-name', 'hornet',
                        '-topic', 'robot_description',
                        '-x', str(x), '-y', str(y), '-z', str(z), '-Y', str(yaw)],
             output='screen'),
        Node(
            package='ros_gz_bridge',
            executable='parameter_bridge',
            name='hornet_bridge',
            arguments=[
                '/clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock',
                '/model/hornet/odometry@nav_msgs/msg/Odometry[gz.msgs.Odometry',
                '/model/hornet/imu@sensor_msgs/msg/Imu[gz.msgs.IMU',
                '/model/hornet/magnetometer@sensor_msgs/msg/MagneticField[gz.msgs.Magnetometer',
            ]
            # ROS -> Gazebo thrust commands (N): /hornet/thrusterN/cmd_thrust
            + [
                f'/model/hornet/joint/thruster{n}_joint/cmd_thrust@std_msgs/msg/Float64]gz.msgs.Double'
                for n in range(1, 9)
            ]
            # Camera bridges.
            # Depth sensor publishing is handled by plugin,
            # so no bridge for it defined here. See xacro
            + get_camera_bridges(),
            remappings=[
                (
                    f'/model/hornet/joint/thruster{n}_joint/cmd_thrust',
                    f'/hornet/thruster{n}/cmd_thrust'
                )
                for n in range(1, 9)
            ]
            + [
                # Same topic name as the real IMU driver, so PNL's pipeline runs unchanged.
                ('/model/hornet/imu', '/sensors/imu'),
            ],
            output='screen'
        ),
        # Gazebo's magnetometer is in gauss; this republishes it in tesla on
        # /sensors/magnetic_field, where PL's imu_localization_node subscribes.
        Node(package='hornet_sim', executable='mag_gauss_to_tesla.py',
             parameters=[{'use_sim_time': True}], output='screen'),
        # DAVE's pressure plugin adds no noise; this adds Bar30-like noise and publishes
        # /model/hornet/depth (Pa).
        Node(package='hornet_sim', executable='depth_noise.py',
             parameters=[{'use_sim_time': True}], output='screen'),
    ]
