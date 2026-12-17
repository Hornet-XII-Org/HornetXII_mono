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


def build_stack(context):
    params_file = str(Path(LaunchConfiguration('params_file').perform(context)).expanduser().resolve())
    limit = controller_limit(params_file)

    localizer = Node(
        package='hornet_localization', executable='bad_localization', output='screen',
        parameters=[{
            'mag_topic': '/sensors/magnetic_field',
            'pressure_topic': '/sensors/depth',
            'surface_pressure_topic': '/sensors/depth/surface_pressure',
            'use_imu': ParameterValue(LaunchConfiguration('use_imu'), value_type=bool),
            'use_mag_yaw': ParameterValue(LaunchConfiguration('use_mag_yaw'), value_type=bool),
            # IMU board is upside down: chip faces down, its Y points forward, X left.
            'imu_axes': 'y,x,-z',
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
        f'Control stack: localizer + PIDController (clamp={limit:g} N); '
        'expects hornet-bridge.service running. Ctrl+C stops both.')),
        *nodes]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=str(ROOT / 'src/comms/hornet_can/config/vehicle.yaml')),
        DeclareLaunchArgument('use_imu', default_value='true',
                              description='Fuse /sensors/imu into localizer yaw (false = magnetometer only)'),
        DeclareLaunchArgument('use_mag_yaw', default_value='false',
                              description='Let the magnetometer correct IMU yaw (false = gyro only; it is disturbed by the thrusters)'),
        OpaqueFunction(function=build_stack),
    ])
