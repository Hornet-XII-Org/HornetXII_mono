"""Start only the receive-only sensor bridge; never controls, arming or CAN setup."""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    arguments = {
        'interface': ('socketcan', 'socketcan for hardware, virtual for in-process tests'),
        'channel': ('can0', 'Already configured CAN interface'),
        'config_file': ('', 'Optional hornet_can application YAML, not ROS parameter YAML'),
        'log_directory': ('~/.ros/hornet_can/sensors', 'Raw receive JSONL directory'),
        'imu_frame_id': ('imu_link', 'IMU sensor axes; no automatic TF rotation'),
        'mag_frame_id': ('mag_link', 'Magnetometer sensor axes'),
        'pressure_frame_id': ('pressure_sensor', 'Pressure sensor frame'),
    }
    return LaunchDescription([
        DeclareLaunchArgument('led_enabled', default_value='false',
                              description='Explicit SPI LED hardware opt-in; no CAN TX'),
        *[DeclareLaunchArgument(name, default_value=default, description=description)
          for name, (default, description) in arguments.items()],
        Node(package='hornet_can', executable='can_sensor_bridge', output='screen',
             parameters=[{name: ParameterValue(LaunchConfiguration(name), value_type=str)
                          for name in arguments}, {'use_sim_time': False,
                          'led_enabled': ParameterValue(LaunchConfiguration('led_enabled'), value_type=bool)}]),
    ])