"""Simulation-only position hold and the original 50 m open-pool reference."""

import math
import sys

import numpy as np
import rclpy
from geometry_msgs.msg import Pose, TwistStamped
from nav_msgs.msg import Odometry
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from scipy.integrate import cumulative_trapezoid
from std_msgs.msg import Bool

# Geometry, speed law and feedforward from the completed 50 m survey.
EDGES = np.cumsum([0., 7., 7., 7., 7., 8., 7., 7.])
LENGTH = EDGES[-1]
STEP = 0.01
DISTANCE = np.linspace(0., LENGTH, int(LENGTH / STEP) + 1)


def smooth(u):
    u = np.clip(u, 0., 1.)
    return u**3 * (10 - 15*u + 6*u*u)


def path():
    yaw = np.zeros_like(DISTANCE)
    for i, turn in [(1, 1), (3, -1), (5, 1)]:
        u = (DISTANCE - EDGES[i]) / (EDGES[i+1] - EDGES[i])
        # Raised cosine curvature with a near-constant middle section.
        u = np.clip(u, 0., 1.)
        yaw += turn * np.pi * (u - np.sin(2*np.pi*u) / (2*np.pi))
    for i, amplitude, cycles in [(0, 19, 1), (2, -17, 1), (4, 15, 2), (6, -17, 1)]:
        u = np.clip((DISTANCE - EDGES[i]) / (EDGES[i+1] - EDGES[i]), 0., 1.)
        yaw += np.radians(amplitude) * np.sin(cycles * 2*np.pi*u) * smooth(u*6) * smooth((1-u)*6)
    xy = cumulative_trapezoid(np.column_stack((np.cos(yaw), np.sin(yaw))),
                              DISTANCE, initial=0., axis=0) + [0., -5.2]
    z = -0.81 + .105*np.sin(DISTANCE*.37) + .045*np.sin(DISTANCE*.85)
    curvature = np.gradient(yaw, DISTANCE)
    speed = (.345 + .038*np.sin(DISTANCE*.55)) / (1 + .75*abs(curvature))
    speed *= np.clip((LENGTH-DISTANCE) / .75, .12, 1.)
    return xy, z, yaw, curvature, speed


XY, Z, YAW, CURVATURE, SPEED = path()


def stamp(m):
    return m.header.stamp.sec + 1.e-9*m.header.stamp.nanosec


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


class SpawnHold(Node):
    """Keep buoyant Hornet submerged until an actual drift command arrives."""

    def __init__(self):
        super().__init__('drift_spawn_hold')
        self.pub = self.create_publisher(Pose, '/drift/reference', 10)
        origin = target(0, 0.)
        self.hold = self.create_timer(.1, lambda: self.pub.publish(origin))
        self.create_subscription(Pose, '/drift/target', self.forward, 10)

    def forward(self, msg):
        # Only one publisher feeds the PID. Never replay a stale navigation
        # command or return to the origin when the navigation terminal closes.
        self.hold.cancel()
        self.pub.publish(msg)


class DriftNavigation(Node):
    """Drive the existing route on Gazebo truth; the ESKF is not PID feedback."""

    def __init__(self):
        super().__init__('drift_navigation')
        self.pub = self.create_publisher(Pose, '/drift/target', 10)
        self.latest = {}
        self.last_truth = self.ready_at = self.start = self.previous = self.hold = None
        self.i = 0
        self.distance = 0.
        self.create_subscription(Bool, '/localization/ready', self.readiness, 1)
        for topic, kind in [('/bottom/flow/odometry', Odometry),
                            ('/localization/odometry', Odometry),
                            ('/localization/imu_bias', TwistStamped)]:
            self.create_subscription(kind, topic, self.sensor_callback(topic), 10)
        self.create_subscription(Odometry, '/model/hornet/odometry', self.truth, 50)
        self.get_logger().info('Waiting for drift simulator, ready ESKF and fresh flow.')

    def sensor_callback(self, topic):
        def update(msg):
            self.latest[topic] = stamp(msg)
        return update

    def readiness(self, msg):
        self.ready_at = self.last_truth if msg.data else None

    def truth(self, msg):
        t = stamp(msg)
        if self.last_truth is not None:
            if t < self.last_truth:
                raise RuntimeError('Simulation clock rewound. Restart the drift session.')
            if t == self.last_truth:
                return
        self.last_truth = t
        if self.start is None:
            # Same startup checks as the survey. Wait for the operator to launch
            # both sensor terminals; no sleep or assumed startup duration.
            if (self.pub.get_subscription_count() == 0 or self.ready_at is None
                    or not 0 <= t-self.ready_at < .4 or len(self.latest) != 3
                    or any(abs(t-s) >= .5 for s in self.latest.values())):
                return
            self.start = t
            self.get_logger().info('Starting the 50 m drift course.')
        if self.hold is not None:
            self.pub.publish(self.hold)
            return
        p = msg.pose.pose.position
        pos = np.array([p.x, p.y])
        if self.previous is not None:
            self.distance += np.linalg.norm(pos-self.previous)
        self.previous = pos
        local = XY[self.i:self.i+26] - pos
        self.i += int(np.argmin(np.sum(local**2, axis=1)))
        remaining = LENGTH-self.distance
        if remaining <= .10:
            self.hold = target(len(XY)-1, 0.)
            self.hold.position.x = float(p.x-remaining-.02)
            self.hold.position.y = float(p.y)
            self.get_logger().info('Holding the final drift reference.')
            self.pub.publish(self.hold)
        else:
            self.pub.publish(target(self.i, smooth((t-self.start)/3.), remaining))


if __name__ == '__main__':
    mode = {'hold': SpawnHold, 'navigate': DriftNavigation}[sys.argv[1]]
    rclpy.init(args=[])
    node = mode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
