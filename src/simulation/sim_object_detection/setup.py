from glob import glob
import os

from setuptools import find_packages, setup


package_name = 'sim_object_detection'


setup(
    name=package_name,
    version='0.0.1',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
         ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'launch'), glob('launch/*.launch.py')),
        (os.path.join('share', package_name, 'config'), glob('config/*.yaml')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='Hornet XII software',
    maintainer_email='maintainers@example.invalid',
    description='Simulator-only fake object detection from known SAUVC prop positions.',
    license='LicenseRef-Proprietary',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'fake_detector_node = sim_object_detection.fake_detector_node:main',
        ],
    },
)
