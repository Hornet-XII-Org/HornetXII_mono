"""Launch the 3D ESKF localization pipeline (no Madgwick)."""

from pathlib import Path

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ('true', '1', 'yes', 'on')


def _launch_setup(context):
    use_sim_str = LaunchConfiguration('use_sim').perform(context).strip()
    use_sim = _parse_bool(use_sim_str)
    robot = LaunchConfiguration('robot').perform(context).strip().lower()
    if robot not in ('hornet', 'bluerov2'):
        raise ValueError(f"Unsupported robot argument {robot!r}; expected 'hornet' or 'bluerov2'.")

    sim_time = {'use_sim_time': ParameterValue(LaunchConfiguration('use_sim'), value_type=bool)}
    ekf_config = PathJoinSubstitution([
        FindPackageShare('hornet_localization'),
        'config',
        'ekf.yaml',
    ])

    adapter_arg = LaunchConfiguration('use_bluerov_adapter').perform(context).strip()
    start_adapter = _parse_bool(adapter_arg) if adapter_arg else (use_sim and robot == 'bluerov2')

    ekf_overrides = {}
    if use_sim and robot == 'hornet':
        import yaml
        from ament_index_python.packages import get_package_share_directory
        from hornet_localization.noise_covariance import hornet_launch_overrides
        config = Path(get_package_share_directory('hornet_sim')) / 'config' / 'hornet_params.yaml'
        params = yaml.safe_load(config.read_text())
        ekf_overrides.update(hornet_launch_overrides(params))
    gravity = LaunchConfiguration('gravity_mps2').perform(context).strip()
    if gravity:
        ekf_overrides['gravity_mps2'] = float(gravity)

    if use_sim:
        ekf_overrides['depth_topic'] = (
            '/model/bluerov2/depth' if robot == 'bluerov2' else '/model/hornet/depth'
        )
        if robot == 'bluerov2':
            # BlueROV2 sim has no magnetometer plugin.
            ekf_overrides['use_mag'] = False

    use_mag = LaunchConfiguration('use_mag').perform(context).strip()
    if use_mag:
        ekf_overrides['use_mag'] = _parse_bool(use_mag)
    use_depth = LaunchConfiguration('use_depth').perform(context).strip()
    if use_depth:
        depth_enabled = _parse_bool(use_depth)
        ekf_overrides['use_depth'] = depth_enabled
        ekf_overrides['hold_vertical_zero'] = not depth_enabled
    depth_topic = LaunchConfiguration('depth_topic').perform(context).strip()
    if depth_topic:
        ekf_overrides['depth_topic'] = depth_topic

    nodes = []
    if start_adapter:
        nodes.append(
            Node(
                package='hornet_localization',
                executable='sim_imu_adapter_node',
                name='sim_imu_adapter_node',
                output='screen',
                parameters=[sim_time],
            )
        )

    nodes.extend([
        Node(
            package='hornet_localization',
            executable='ekf_localization_node',
            name='ekf_localization_node',
            output='screen',
            parameters=[ekf_config, ekf_overrides, sim_time],
        ),
        Node(
            package='tf2_ros',
            executable='static_transform_publisher',
            name='map_to_odom_static_transform',
            output='screen',
            arguments=['--frame-id', 'map', '--child-frame-id', 'odom'],
            parameters=[sim_time],
        ),
    ])
    return nodes


def generate_launch_description() -> LaunchDescription:
    return LaunchDescription([
        DeclareLaunchArgument(
            'use_sim',
            default_value='false',
            description='Use /clock and simulation sensor topics (/model/<robot>/depth).',
        ),
        DeclareLaunchArgument(
            'robot',
            default_value='hornet',
            description="Sim robot when use_sim:=true: 'hornet' or 'bluerov2'.",
        ),
        DeclareLaunchArgument(
            'use_bluerov_adapter',
            default_value='',
            description='Override BlueROV IMU axis adapter (auto-true for robot:=bluerov2 in sim).',
        ),
        DeclareLaunchArgument(
            'gravity_mps2',
            default_value='',
            description='Override gravity (Hornet sim 9.8, otherwise ekf.yaml).',
        ),
        DeclareLaunchArgument(
            'use_mag',
            default_value='',
            description='Optional override for use_mag (true/false).',
        ),
        DeclareLaunchArgument(
            'use_depth',
            default_value='',
            description='Optional override for use_depth (true/false).',
        ),
        DeclareLaunchArgument(
            'depth_topic',
            default_value='',
            description='Optional override for depth_topic (default /sensors/depth, or /model/<robot>/depth in sim).',
        ),
        OpaqueFunction(function=_launch_setup),
    ])
