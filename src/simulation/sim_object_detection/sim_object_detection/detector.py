"""Fake object detection from known prop positions. No ROS imports, so it unit-tests.

The simulator knows where every prop is (sauvc_world/config/field_objects.yaml) and
where the robot is (Gazebo ground-truth odometry). From those two, this module makes
the detections a real camera pipeline would produce.

Two modes:
- perfect (default): every detectable prop, every time, exact position.
- realistic: only props inside a camera's field of view and range, with
  distance-scaled Gaussian position noise and random dropouts.
"""
from dataclasses import dataclass
import math

import numpy as np
import yaml


def rpy_to_matrix(roll, pitch, yaw):
    """URDF/SDF fixed-axis roll-pitch-yaw: R = Rz(yaw) @ Ry(pitch) @ Rx(roll)."""
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    return np.array([
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ])


def quaternion_to_matrix(x, y, z, w):
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n == 0.0:
        raise ValueError('zero-length quaternion')
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


@dataclass(frozen=True)
class FieldObject:
    name: str
    object_type: str
    instance_id: str
    position: np.ndarray  # reported point (object centre) in the map frame


def load_field_objects(path, mode):
    """Detectable props for one course layout ('finals' or 'qualification').

    Props without an object_type (e.g. the target mat) are skipped.
    """
    with open(path) as f:
        layouts = yaml.safe_load(f)
    if mode not in layouts:
        raise ValueError(f"mode must be one of {sorted(layouts)}, got '{mode}'")
    objects = []
    for o in layouts[mode]:
        if 'object_type' not in o:
            continue
        origin = np.array([o['x'], o['y'], o['z']], dtype=float)
        center = np.array(o.get('center', [0.0, 0.0, 0.0]), dtype=float)
        position = origin + rpy_to_matrix(0.0, 0.0, o['yaw']) @ center
        objects.append(FieldObject(o['name'], o['object_type'], o['instance_id'], position))
    ids = [o.instance_id for o in objects]
    if len(set(ids)) != len(ids):
        raise ValueError(f'duplicate instance_id in {mode}: {ids}')
    return objects


@dataclass(frozen=True)
class Camera:
    """A camera mounted on base_link. Its optical axis is the camera frame's +x
    (the URDF/Gazebo link convention, not the ROS optical-frame +z)."""

    name: str
    topic_prefix: str     # e.g. '/objects' (front) or '/bottom/objects'
    xyz: tuple            # mount position in base_link (m)
    rpy: tuple            # mount orientation in base_link (rad)
    hfov: float           # full horizontal field of view (rad)
    vfov: float           # full vertical field of view (rad)
    max_range: float      # furthest visible distance (m)
    min_range: float = 0.1

    def sees(self, point_base):
        """Is a point given in base_link inside this camera's view cone?"""
        p = rpy_to_matrix(*self.rpy).T @ (point_base - np.asarray(self.xyz, dtype=float))
        if p[0] < self.min_range or np.linalg.norm(p) > self.max_range:
            return False
        return (abs(math.atan2(p[1], p[0])) <= self.hfov / 2
                and abs(math.atan2(p[2], p[0])) <= self.vfov / 2)


@dataclass(frozen=True)
class Detection:
    obj: FieldObject
    topic_prefix: str
    position: np.ndarray    # map frame (m), noise included
    stddev: float           # one-sigma position noise per axis (m)
    range_m: float          # distance from base_link to the object


@dataclass
class DetectorConfig:
    realistic: bool = False
    cameras: tuple = ()          # realistic mode only; first camera that sees a prop wins
    perfect_topic_prefix: str = '/objects'
    stddev_base_m: float = 0.01  # noise sigma at zero range (also the perfect-mode covariance)
    stddev_per_m: float = 0.0    # extra sigma per metre of range (realistic mode)
    dropout_prob: float = 0.0    # chance a visible prop is missed (realistic mode)


class FakeDetector:
    def __init__(self, objects, config=None, rng=None):
        self.objects = list(objects)
        self.config = config or DetectorConfig()
        self.rng = rng if rng is not None else np.random.default_rng()
        if self.config.realistic and not self.config.cameras:
            raise ValueError('realistic mode needs at least one camera')

    def detect(self, robot_position, robot_rotation):
        """Detections for a robot at robot_position (map, m) with orientation
        robot_rotation (3x3 matrix, base_link -> map)."""
        robot_position = np.asarray(robot_position, dtype=float)
        cfg = self.config
        detections = []
        for obj in self.objects:
            offset = obj.position - robot_position
            range_m = float(np.linalg.norm(offset))
            if not cfg.realistic:
                detections.append(Detection(
                    obj, cfg.perfect_topic_prefix, obj.position.copy(),
                    cfg.stddev_base_m, range_m))
                continue
            point_base = robot_rotation.T @ offset
            camera = next((c for c in cfg.cameras if c.sees(point_base)), None)
            if camera is None or self.rng.random() < cfg.dropout_prob:
                continue
            stddev = cfg.stddev_base_m + cfg.stddev_per_m * range_m
            noisy = obj.position + self.rng.normal(0.0, stddev, 3)
            detections.append(Detection(obj, camera.topic_prefix, noisy, stddev, range_m))
        return detections
