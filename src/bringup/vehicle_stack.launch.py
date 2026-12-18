"""Control-layer launch: bad_localization + PIDController (uses hornet-bridge.service)."""
import math
from pathlib import Path

import yaml
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, EmitEvent, LogInfo, OpaqueFunction, RegisterEventHandler
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue

ROOT = Path(__file__).resolve().parents[2]


def controller_limit(params_file):
    """Cap PIDController clamp to the smallest configured bridge thrust limit."""
    with open(params_file, encoding='utf-8') as stream:
        document = yaml.safe_load(stream)
    try:
        limits = document['can_vehicle_bridge']['ros__parameters']['thrust_limits_n']
    except (KeyError, TypeError) as exc:
        raise ValueError('Vehicle YAML needs can_vehicle_bridge.ros__parameters.thrust_limits_n') from exc
    if (not isinstance(limits, list) or len(limits) != 8 or
            any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in limits)):
        raise ValueError('thrust_limits_n must contain eight positive finite numbers')
    with open(ROOT / 'src/control/auv_controls/config/PIDController_params.yaml', encoding='utf-8') as stream:
        original = yaml.safe_load(stream)['PIDController']['ros__parameters']['max_thruster_force']
    return float(min(original, *limits))


# IMU sources: topic bad_localization reads, and how that IMU's axes map to
# base_link (forward, left, up).
IMU_SOURCES = {
    # LSM6DSV16X wired to the Jetson's I2C bus 7 (lsm6dsv16x_imu node). Flat,
    # chip up, turned 180 deg: its X points back, Y right (checked 2026-12-18:
    # nose-up gave +gyro y, CCW turn gave +gyro z).
    'i2c': ('/sensors/imu_i2c', '-x,-y,z'),
    # ICM-42688 on the sensors board, via CAN and hornet-bridge.service.
    # IMU board is upside down: chip faces down, its Y points forward, X left.
    'can': ('/sensors/imu', 'y,x,-z'),
}


def build_stack(context):
    params_file = str(Path(LaunchConfiguration('params_file').perform(context)).expanduser().resolve())
    limit = controller_limit(params_file)
    source = LaunchConfiguration('imu_source', default='i2c').perform(context)
    if source not in IMU_SOURCES:
        raise ValueError(f"imu_source must be one of {sorted(IMU_SOURCES)}, not '{source}'")
    imu_topic, imu_axes = IMU_SOURCES[source]
    imu_axes = LaunchConfiguration('imu_axes', default='').perform(context) or imu_axes

    imu_nodes = []
    if source == 'i2c':
        imu_nodes.append(Node(
            package='hornet_localization', executable='lsm6dsv16x_imu', output='screen',
            parameters=[{'i2c_bus': 7, 'address': 0x6B, 'topic': imu_topic, 'odr_hz': 240}]))

    localizer = Node(
        package='hornet_localization', executable='bad_localization', output='screen',
        parameters=[{
            'mag_topic': '/sensors/magnetic_field',
            'pressure_topic': '/sensors/depth',
            'surface_pressure_topic': '/sensors/depth/surface_pressure',
            'use_imu': ParameterValue(LaunchConfiguration('use_imu'), value_type=bool),
            'use_mag_yaw': ParameterValue(LaunchConfiguration('use_mag_yaw'), value_type=bool),
            'use_mag': ParameterValue(LaunchConfiguration('use_mag', default='false'), value_type=bool),
            'imu_topic': imu_topic,
            'imu_axes': imu_axes,
            'use_sim_time': False}])
    controller = Node(
        package='auv_controls', executable='PIDController', output='screen',
        parameters=[str(ROOT / 'src/control/auv_controls/config/PIDController_params.yaml'),
                    {'max_thruster_force': limit, 'use_sim_time': False}],
        arguments=['--ros-args', '--log-level', 'warn'])

    nodes = [localizer, controller]
    handlers = [RegisterEventHandler(OnProcessExit(
        target_action=node,
        on_exit=[EmitEvent(event=Shutdown(reason=f'{name} exited; stopping control stack'))]))
        for node, name in zip(nodes, ('localizer', 'controller'))]

    return [*handlers, LogInfo(msg=(
        f'Control stack: localizer + PIDController (clamp={limit:g} N), '
        f'IMU from {source} ({imu_topic}, axes {imu_axes}); '
        'expects hornet-bridge.service running. Ctrl+C stops both.')),
        *imu_nodes, *nodes]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=str(ROOT / 'src/comms/hornet_can/config/vehicle.yaml')),
        DeclareLaunchArgument('use_imu', default_value='true',
                              description='Fuse /sensors/imu into localizer yaw (false = magnetometer only)'),
        DeclareLaunchArgument('imu_source', default_value='i2c', choices=['i2c', 'can'],
                              description='i2c: LSM6DSV16X on the Jetson I2C bus 7; '
                                          'can: sensors-board IMU via hornet-bridge'),
        DeclareLaunchArgument('imu_axes', default_value='',
                              description="Override the IMU-to-base_link axis map, e.g. 'x,-y,-z'"),
        DeclareLaunchArgument('use_mag', default_value='false',
                              description='Use the magnetometer at all (false: it is broken; yaw is gyro-only, '
                                          'relative to the heading at startup)'),
        DeclareLaunchArgument('use_mag_yaw', default_value='false',
                              description='Let the magnetometer correct IMU yaw '
                                          '(false = gyro only; it is disturbed by the thrusters)'),
        OpaqueFunction(function=build_stack),
    ])
