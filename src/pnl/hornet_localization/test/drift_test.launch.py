"""Start only drift navigation in the existing open-pool simulation."""

from pathlib import Path
import sys

from launch import LaunchDescription
from launch.actions import ExecuteProcess


def generate_launch_description():
    course = Path(__file__).with_name('drift_course.py')
    return LaunchDescription([
        ExecuteProcess(cmd=[sys.executable, '-B', str(course), 'navigate'], output='screen'),
    ])
