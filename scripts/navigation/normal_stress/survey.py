"""Drive only the isolated Gazebo survey and record independent, stamped streams."""
import csv
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import numpy as np
import rclpy
from geometry_msgs.msg import Pose, TwistStamped
from nav_msgs.msg import Odometry
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from std_msgs.msg import Bool, Float64

from course import XY, Z, YAW, CURVATURE, SPEED, DISTANCE, LENGTH, phase, smooth

HERE = Path(__file__).resolve().parent
FIELDS = 't,x,y,z,vx,vy,vz,qx,qy,qz,qw'


def stamp(m):
    return m.header.stamp.sec + 1.e-9*m.header.stamp.nanosec


def xyz(v):
    return v.x, v.y, v.z


def row(m):
    p = m.pose.pose
    return (stamp(m), *xyz(p.position), *xyz(m.twist.twist.linear),
            *xyz(p.orientation), p.orientation.w)


def target(i, ramp, remaining=LENGTH):
    # Match qualification.yaml's position and velocity gains and the sim drag.
    v = SPEED[i]*ramp
    lead = min(remaining, LENGTH-DISTANCE[i], (10*v + 33.732*v*v)/12)
    rate = v*CURVATURE[i]
    heading = YAW[i] + rate + 3.992*rate*abs(rate)/1.5
    x, y = XY[i] + lead*np.array([math.cos(YAW[i]), math.sin(YAW[i])])
    msg = Pose()
    msg.position.x, msg.position.y, msg.position.z = float(x), float(y), float(Z[i])
    msg.orientation.z, msg.orientation.w = math.sin(.5*heading), math.cos(.5*heading)
    return msg


class Survey(Node):
    def __init__(self, out):
        super().__init__('gazebo_survey')
        self.out = out
        self.files, self.log, self.latest = {}, {}, {}
        for name, fields in [('truth', FIELDS+',s,phase'), ('eskf', FIELDS),
                             ('flow', FIELDS+',height'), ('bias', 't,gx,gy,gz,ax,ay,az')]:
            f = self.files[name] = (out/(name+'.csv')).open('x')
            self.log[name] = csv.writer(f)
            self.log[name].writerow(fields.split(','))
        self.ready_at = None
        self.create_subscription(Bool, '/localization/ready', self.readiness, 1)
        self.pub = self.create_publisher(Pose, '/reference', 10)
        self.i, self.reference = 0, target(0, 0.)
        self.first = self.start = self.arrival = self.previous = None
        self.next_status = self.distance = 0.
        self.height = math.nan
        self.closed = False
        self.follow = self.plot = None
        self.attempts = 0
        self.last_truth = time.monotonic()
        self.create_timer(.1, self.publish)
        self.create_subscription(Odometry, '/model/hornet/odometry', self.truth, 50)
        self.create_subscription(Odometry, '/localization/odometry',
                                 lambda m: self.write('eskf', row(m)), 500)
        self.create_subscription(TwistStamped, '/localization/imu_bias', self.bias, 500)
        self.create_subscription(Float64, '/bottom/flow/height_m',
                                 lambda m: setattr(self, 'height', m.data), qos_profile_sensor_data)
        self.create_subscription(Odometry, '/bottom/flow/odometry',
                                 lambda m: self.write('flow', (*row(m), self.height)), 100)

    def readiness(self, msg):
        self.ready_at = self.latest.get('truth') if msg.data else None

    def publish(self):
        self.pub.publish(self.reference)

    def write(self, name, values):
        if not self.closed:
            self.log[name].writerow(values)
            self.latest[name] = values[0]

    def bias(self, m):
        self.write('bias', (stamp(m), *xyz(m.twist.angular), *xyz(m.twist.linear)))

    def close_logs(self):
        self.closed = True
        for f in self.files.values():
            f.close()

    def camera(self, t):
        if self.follow is not None:
            if self.follow.poll() is None:
                return
            response = self.follow.communicate()[0]
            print('GUI follow:', response.strip())
            self.follow = None
            if 'true' in response.lower():
                self.attempts = 3
            elif self.attempts == 3:
                print('For a tracking view, right-click hornet in Gazebo and select Follow.')
        if self.attempts < 3 and t-self.first >= .5+2*self.attempts:
            self.attempts += 1
            self.follow = subprocess.Popen(
                ['gz', 'service', '-s', '/gui/follow', '--reqtype', 'gz.msgs.StringMsg',
                 '--reptype', 'gz.msgs.Boolean', '--timeout', '3000', '--req', 'data: "hornet"'],
                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def truth(self, m):
        self.last_truth = time.monotonic()
        if self.closed:
            return
        t, x, y, *_ = values = row(m)
        if self.first is None:
            self.first = t
        if t <= self.latest.get('truth', -1):
            return
        self.camera(t)
        pos = np.array([x, y])
        ready = all(abs(t-self.latest.get(n, -100)) < .5 for n in ('flow', 'eskf', 'bias'))
        ready = ready and self.ready_at is not None and 0 <= t-self.ready_at < .4
        if self.start is None and ready:
            self.start = t
        if self.start is None:
            state = 'HOLD'
            if t-self.first > 45:
                raise RuntimeError(f'Sensor startup timed out at {t}. Latest stamps {self.latest}')
        else:
            if self.previous is not None:
                self.distance += np.linalg.norm(pos-self.previous)
            self.previous = pos
            local = XY[self.i:self.i+26] - pos
            self.i += int(np.argmin(np.sum(local**2, axis=1)))
            remaining = LENGTH-self.distance
            self.reference = target(self.i, smooth((t-self.start)/3.), max(0., remaining))
            if remaining <= .10:
                if self.arrival is None:
                    self.arrival = t
                    self.hold = target(len(XY)-1, 0.)
                    self.hold.position.x = float(x-remaining-.02)
                    self.hold.position.y = float(y)
                self.reference = self.hold
            state = 'SETTLE' if self.arrival is not None else phase(DISTANCE[self.i])
            if t-self.start > 550:
                raise RuntimeError('Course timeout. Check run.log and launch.log.')
        self.publish()
        self.write('truth', (*values, DISTANCE[self.i], state))
        if t >= self.next_status:
            status = (f't={t:.1f} s  {state:8}  course={DISTANCE[self.i]:.2f}/{LENGTH:g} m  '
                      f'travel={self.distance:.2f} m  xy=({x:.2f},{y:.2f})  sensors={ready}')
            print(status)
            with (self.out/'run.log').open('a') as f:
                print(status, file=f)
            self.next_status = t+3.
            for f in self.files.values():
                f.flush()
        if self.arrival is not None and self.distance >= LENGTH+.003 and self.latest.get('eskf', 0.) >= t-.04:
            self.close_logs()
            (self.out/'finished').write_text(f'{t}\n')
            print('Course finished. Generating plots. Gazebo will hold position.')
            self.plot = subprocess.Popen([sys.executable, str(HERE/'plot.py'), str(self.out)])


def main(out, require_bag=False):
    if not os.environ.get('GZ_PARTITION', '').startswith('hornet_survey_'):
        raise RuntimeError('Use run.sh with its isolated simulator.')
    if require_bag:
        deadline = time.monotonic()+25
        while not any(out.glob('raw-*/*.mcap')):
            if time.monotonic() > deadline:
                raise RuntimeError('MCAP recorder did not start. See recorder.log.')
            time.sleep(.25)
    rclpy.init(args=[])
    node = Survey(out)
    print('Starting Gazebo GUI. Waiting for Hornet ground truth...')
    with (out/'launch.log').open('w') as log:
        launch = subprocess.Popen(['ros2', 'launch', str(HERE/'pool.launch.py')],
                                  stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while rclpy.ok() and launch.poll() is None:
                rclpy.spin_once(node, timeout_sec=.2)
                if time.monotonic()-node.last_truth > 150 and not node.closed:
                    raise RuntimeError('No Gazebo truth for 150 s. See launch.log.')
                if node.plot is not None and node.plot.poll() is not None:
                    print('Plot exit code', node.plot.returncode, ' | Ctrl+C to close Gazebo.')
                    node.plot = None
            if not node.closed and rclpy.ok():
                raise RuntimeError('Gazebo launch exited early. See launch.log.')
        except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
            pass
        finally:
            node.close_logs()
            node.destroy_node()
            rclpy.try_shutdown()
            if launch.poll() is None:
                os.killpg(launch.pid, signal.SIGINT)
                try:
                    launch.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(launch.pid, signal.SIGTERM)


if __name__ == '__main__':
    main(Path(sys.argv[1]), '--require-bag' in sys.argv)
