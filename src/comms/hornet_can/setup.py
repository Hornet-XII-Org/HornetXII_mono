from glob import glob
from setuptools import find_packages, setup

setup(
    name='hornet_can', version='0.1.0',
    packages=find_packages(exclude=('tests',)),
    package_data={'hornet_can': ['data/t200/*.csv', 'data/t200/*.json']},
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/hornet_can']),
        ('share/hornet_can', ['package.xml', 'README.md', 'BENCH.md', 'SENSORS.md', 'VEHICLE.md']),
        ('share/hornet_can/config', glob('config/*.yaml')),
        ('share/hornet_can/launch', glob('launch/*.launch.py')),
    ],
    install_requires=['setuptools', 'python-can>=4.3,<5', 'PyYAML>=6'],
    extras_require={'led': ['Adafruit-Blinka', 'adafruit-circuitpython-neopixel-spi']},
    python_requires='>=3.10',
    maintainer='HornetXII maintainers', maintainer_email='maintainers@example.invalid',
    description='Receive-first CAN bringup plus isolated startup-selected single-thruster bench sender',
    license='UNLICENSED',
    entry_points={'console_scripts': [
        'can_receive = hornet_can.cli:main',
        'can_virtual_smoke = hornet_can.virtual_smoke:main',
        'can_bridge = hornet_can.ros_node:main',
        'can_sensor_bridge = hornet_can.sensor_ros:main',
        'can_vehicle_bridge = hornet_can.vehicle_ros:main',
        'can_bench = hornet_can.bench_ros:main',
    ]},
)