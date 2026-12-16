"""Repository-level vehicle stack. Always starts DISARMED; never auto-arms."""
import math
from pathlib import Path

import yaml
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, EmitEvent, LogInfo, OpaqueFunction, RegisterEventHandler
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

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
    def value(name):
        return LaunchConfiguration(name).perform(context)

    def boolean(name):
        text = value(name).lower()
        if text not in ('true', 'false'):
            raise ValueError(f'{name} must be true or false')
        return text == 'true'

    params_file = str(Path(value('params_file')).expanduser().resolve())
    limit = controller_limit(params_file)
    include_bridge = boolean('include_bridge')
    tx = boolean('enable_tx')
    led = boolean('led_enabled')

    nodes = []
    names = []
    if include_bridge:
        nodes.append(Node(
            package='hornet_can', executable='can_vehicle_bridge', name='can_vehicle_bridge',
            output='screen',
            parameters=[params_file, {
                'channel': value('channel'),
                'enable_tx': tx,
                'ignore_servo_stale': boolean('ignore_servo_stale'),
                'use_sim_time': False}]))
        names.append('vehicle bridge')
        if led:
            nodes.append(Node(
                package='hornet_can', executable='can_led_node', name='can_led_node',
                output='screen',
                parameters=[params_file, {'use_sim_time': False}]))
            names.append('LED monitor')

    localizer = Node(
        package='hornet_localization', executable='bad_localization', output='screen',
        parameters=[{
            'mag_topic': '/sensors/magnetic_field',
            'pressure_topic': '/sensors/depth',
            'surface_pressure_topic': '/sensors/depth/surface_pressure',
            'use_sim_time': False}])
    controller = Node(
        package='auv_controls', executable='PIDController', output='screen',
        parameters=[str(ROOT / 'src/control/auv_controls/config/PIDController_params.yaml'),
                    {'max_thruster_force': limit, 'use_sim_time': False}],
        arguments=['--ros-args', '--log-level', 'warn'])

    nodes.extend([localizer, controller])
    names.extend(['localizer', 'controller'])

    handlers = [RegisterEventHandler(OnProcessExit(
        target_action=node,
        on_exit=[EmitEvent(event=Shutdown(reason=f'{name} exited; stopping vehicle stack'))]))
        for node, name in zip(nodes, names)]

    mode = 'control-only (using systemd hornet-bridge.service)' if not include_bridge else f'TX={tx}'
    return [*handlers, LogInfo(msg=(
        f'Vehicle stack: {mode}; controller clamp={limit:g} N; NEVER auto-armed. '
        'Keep teleop in a separate foreground terminal. Ctrl+C stops the stack.')),
        *nodes]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument('params_file', default_value=str(ROOT / 'src/comms/hornet_can/config/vehicle.yaml')),
        DeclareLaunchArgument('channel', default_value='can0'),
        DeclareLaunchArgument('include_bridge', default_value='true'),
        DeclareLaunchArgument('enable_tx', default_value='false'),
        DeclareLaunchArgument('led_enabled', default_value='false'),
        DeclareLaunchArgument('ignore_servo_stale', default_value='true'),
        OpaqueFunction(function=build_stack),
    ])
