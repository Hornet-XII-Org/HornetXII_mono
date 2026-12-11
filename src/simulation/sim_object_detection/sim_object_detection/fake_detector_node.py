"""ROS node: publish fake detections of the SAUVC props from ground-truth odometry.

Output matches the real perception contract (Hornet-XII-PL docs/interfaces.md):
hornet_interfaces/ObjectPosition on <prefix>/<object_type>/position, map frame,
one message per detected instance, stamped with the odometry (measurement) time.
Nothing is published for an object that is not detected.

With stereo:=true the front camera instead plays the front stereo detector:
hornet_interfaces/StereoObservation on /front/detections/<type> (and/or
/front/color/<type>), plus the TF map -> left rectified optical frame at the same
stamp. pnl/depth_estimation turns those into /objects/<type>/position.
"""
import math
import os

from ament_index_python.packages import get_package_share_directory
from geometry_msgs.msg import TransformStamped
from hornet_front_camera.models import CameraModel, validate_pair
from hornet_interfaces.msg import ObjectPosition, StereoObservation
from nav_msgs.msg import Odometry
import numpy as np
import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from rclpy.time import Time
from tf2_ros import TransformBroadcaster

from sim_object_detection.detector import (
    Camera, DetectorConfig, FakeDetector, StereoDetection, StereoRig, load_field_objects,
    matrix_to_quaternion, quaternion_to_matrix)

# Depth node input topic for each source (Hornet-XII-PL interfaces contract).
STEREO_BRANCH = {'object_detection': 'detections', 'color_threshold': 'color'}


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
            ('stereo', False),
            ('stereo_replaces_camera', 'front'),
        ]}
        self.frame_id, self.source = p['frame_id'], p['source']
        self.period_ns = int(1e9 / p['rate_hz']) if p['rate_hz'] > 0 else 0

        names = p['camera_names']
        if p['stereo']:
            names = [n for n in names if n != p['stereo_replaces_camera']]
        cameras = tuple(self._camera(name) for name in names)
        self.stereo = self._stereo_rig() if p['stereo'] else None
        config = DetectorConfig(
            realistic=p['realistic'] or p['stereo'], cameras=cameras, stereo=self.stereo,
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
        if self.stereo is not None:
            self.stereo_pubs = {(source, o.object_type): self.create_publisher(
                                    StereoObservation,
                                    f'/front/{STEREO_BRANCH[source]}/{o.object_type}', qos)
                                for source in self.stereo.sources for o in objects}
            self.tf_broadcaster = TransformBroadcaster(self)
        self.last_stamp_ns = None
        self.create_subscription(Odometry, p['odom_topic'], self._on_odom, 10)

        used = [c.name for c in cameras] + (['front stereo'] if self.stereo else [])
        self.get_logger().info(
            f"{p['mode']}: {len(objects)} props from {p['field_objects_file']}, "
            f"{'realistic (' + ', '.join(used) + ')' if config.realistic else 'perfect'}"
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

    def _stereo_rig(self):
        calib = os.path.join(get_package_share_directory('hornet_front_camera'), 'config', 'sim')
        get = lambda key, default: self.declare_parameter(f'stereo_rig.{key}', default).value  # noqa: E731
        left = CameraModel.load(get('left_yaml', os.path.join(calib, 'left.yaml')))
        right = CameraModel.load(get('right_yaml', os.path.join(calib, 'right.yaml')))
        validate_pair(left, right)
        sources = tuple(get('sources', ['object_detection']))
        unknown = set(sources) - set(STEREO_BRANCH)
        if not sources or unknown:
            raise ValueError(f'stereo_rig.sources must be from {sorted(STEREO_BRANCH)}, got {list(sources)}')
        self.stereo_frame, self.calibration_id = left.frame_id, left.calibration_id
        self.publish_camera_tf = get('publish_tf', True)
        return StereoRig(
            xyz=tuple(get('xyz', [0.0, 0.0, 0.0])),
            rpy=tuple(get('rpy', [0.0, 0.0, 0.0])),
            left_p=left.p, right_p=right.p, width=left.width, height=left.height,
            max_range=get('max_range_m', 8.0), min_range=get('min_range_m', 0.2),
            pixel_stddev=get('pixel_stddev_px', 1.0), sources=sources,
            confidence=get('confidence', 0.9))

    def _publish_camera_tf(self, stamp, position, rotation):
        """map -> left rectified optical frame from the same ground truth that made
        the pixels, so the depth node maps them back consistently. A separate
        branch of the TF tree: it never fights the localization's odom -> base_link."""
        r, t = self.stereo.optical_pose_in_map(position, rotation)
        tf = TransformStamped()
        tf.header.stamp = stamp
        tf.header.frame_id = self.frame_id
        tf.child_frame_id = self.stereo_frame
        tf.transform.translation.x, tf.transform.translation.y, tf.transform.translation.z = (
            float(v) for v in t)
        q = tf.transform.rotation
        q.x, q.y, q.z, q.w = matrix_to_quaternion(r)
        self.tf_broadcaster.sendTransform(tf)

    def _publish_stereo(self, stamp, det):
        out = StereoObservation()
        out.header.stamp = stamp
        out.header.frame_id = self.stereo_frame
        out.calibration_id = self.calibration_id
        out.object_type = det.obj.object_type
        out.instance_id = det.obj.instance_id
        out.source = det.source
        out.u_left, out.v_left, out.u_right, out.v_right = (float(v) for v in det.pixels)
        out.pixel_stddev_px = float(det.pixel_stddev)
        out.confidence = float(det.confidence)
        self.stereo_pubs[(det.source, det.obj.object_type)].publish(out)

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

        position = (pos.x, pos.y, pos.z)
        if self.stereo is not None and self.publish_camera_tf:
            self._publish_camera_tf(msg.header.stamp, position, rotation)
        for det in self.detector.detect(position, rotation):
            if isinstance(det, StereoDetection):
                self._publish_stereo(msg.header.stamp, det)
                continue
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
