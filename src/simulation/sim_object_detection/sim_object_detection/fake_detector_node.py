"""ROS node: publish fake detections of the SAUVC props from ground-truth odometry.

Output matches the real perception contract (Hornet-XII-PL docs/interfaces.md):
hornet_interfaces/ObjectPosition on <prefix>/<object_type>/position, map frame,
one message per detected instance, stamped with the odometry (measurement) time.
Nothing is published for an object that is not detected.
"""
import math
import os

from ament_index_python.packages import get_package_share_directory
from hornet_interfaces.msg import ObjectPosition
from nav_msgs.msg import Odometry
import numpy as np
import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from rclpy.time import Time

from sim_object_detection.detector import (
    Camera, DetectorConfig, FakeDetector, load_field_objects, quaternion_to_matrix)


class FakeDetectorNode(Node):
    def __init__(self):
        super().__init__('fake_object_detector')
        default_objects = os.path.join(
            get_package_share_directory('sauvc_world'), 'config', 'field_objects.yaml')
        p = {name: self.declare_parameter(name, default).value for name, default in [
            ('mode', 'finals'),
            ('field_objects_file', default_objects),
            ('odom_topic', '/model/hornet/odometry'),
            ('frame_id', 'map'),
            ('rate_hz', 10.0),
            ('source', 'sim_ground_truth'),
            ('realistic', False),
            ('stddev_base_m', 0.01),
            ('stddev_per_m', 0.0),
            ('dropout_prob', 0.0),
            ('seed', -1),
            ('camera_names', ['front', 'bottom']),
        ]}
        self.frame_id, self.source = p['frame_id'], p['source']
        self.period_ns = int(1e9 / p['rate_hz']) if p['rate_hz'] > 0 else 0

        cameras = tuple(self._camera(name) for name in p['camera_names'])
        config = DetectorConfig(
            realistic=p['realistic'], cameras=cameras,
            stddev_base_m=p['stddev_base_m'], stddev_per_m=p['stddev_per_m'],
            dropout_prob=p['dropout_prob'])
        objects = load_field_objects(p['field_objects_file'], p['mode'])
        rng = np.random.default_rng(None if p['seed'] < 0 else p['seed'])
        self.detector = FakeDetector(objects, config, rng)

        qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE)
        prefixes = ({c.topic_prefix for c in cameras} if config.realistic
                    else {config.perfect_topic_prefix})
        self.pubs = {(prefix, o.object_type): self.create_publisher(
                         ObjectPosition, f'{prefix}/{o.object_type}/position', qos)
                     for prefix in prefixes for o in objects}
        self.last_stamp_ns = None
        self.create_subscription(Odometry, p['odom_topic'], self._on_odom, 10)

        self.get_logger().info(
            f"{p['mode']}: {len(objects)} props from {p['field_objects_file']}, "
            f"{'realistic (' + ', '.join(c.name for c in cameras) + ')' if config.realistic else 'perfect'}"
            f" mode, odometry {p['odom_topic']}")

    def _camera(self, name):
        get = lambda key, default: self.declare_parameter(f'cameras.{name}.{key}', default).value  # noqa: E731
        return Camera(
            name=name,
            topic_prefix=get('topic_prefix', '/objects'),
            xyz=tuple(get('xyz', [0.0, 0.0, 0.0])),
            rpy=tuple(get('rpy', [0.0, 0.0, 0.0])),
            hfov=math.radians(get('hfov_deg', 90.0)),
            vfov=math.radians(get('vfov_deg', 70.0)),
            max_range=get('max_range_m', 8.0),
            min_range=get('min_range_m', 0.1))

    def _on_odom(self, msg):
        stamp_ns = Time.from_msg(msg.header.stamp).nanoseconds
        # One publication per increasing measurement time, at most rate_hz.
        # A backwards jump (sim reset) restarts the throttle instead of stalling it.
        if (self.last_stamp_ns is not None
                and 0 <= stamp_ns - self.last_stamp_ns < max(self.period_ns, 1)):
            return
        self.last_stamp_ns = stamp_ns

        pos, q = msg.pose.pose.position, msg.pose.pose.orientation
        try:
            rotation = quaternion_to_matrix(q.x, q.y, q.z, q.w)
        except ValueError:
            self.get_logger().warn('odometry has a zero quaternion; skipping', throttle_duration_sec=5.0)
            return

        for det in self.detector.detect((pos.x, pos.y, pos.z), rotation):
            out = ObjectPosition()
            out.header.stamp = msg.header.stamp
            out.header.frame_id = self.frame_id
            out.calibration_id = 'sim'
            out.object_type = det.obj.object_type
            out.instance_id = det.obj.instance_id
            out.source = self.source
            out.position.x, out.position.y, out.position.z = (float(v) for v in det.position)
            var = det.stddev ** 2
            out.position_covariance = [var, 0.0, 0.0, 0.0, var, 0.0, 0.0, 0.0, var]
            out.includes_localization_uncertainty = False
            out.camera_range_m = det.range_m
            out.reprojection_rms_px = math.nan
            self.pubs[(det.topic_prefix, det.obj.object_type)].publish(out)


def main(args=None):
    rclpy.init(args=args)
    node = FakeDetectorNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
