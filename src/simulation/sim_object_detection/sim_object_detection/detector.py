"""Fake object detection from known prop positions. No ROS imports, so it unit-tests.

The simulator knows where every prop is (sauvc_world/config/field_objects.yaml) and
where the robot is (Gazebo ground-truth odometry). From those two, this module makes
the detections a real camera pipeline would produce.

Three modes:
- perfect (default): every detectable prop, every time, exact position.
- realistic: only props inside a camera's field of view and range, with
  distance-scaled Gaussian position noise and random dropouts.
- realistic + stereo: the front camera is replaced by the front stereo pair.
  Instead of a position, a visible prop yields matched left/right pixel centres
  (with pixel noise) for PL's depth_estimation node to triangulate, so position
  error grows with range the way real stereo does.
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


def matrix_to_quaternion(r):
    """Rotation matrix -> ROS (x, y, z, w), w >= 0."""
    w = math.sqrt(max(0.0, 1.0 + r[0, 0] + r[1, 1] + r[2, 2])) / 2
    x = math.sqrt(max(0.0, 1.0 + r[0, 0] - r[1, 1] - r[2, 2])) / 2
    y = math.sqrt(max(0.0, 1.0 - r[0, 0] + r[1, 1] - r[2, 2])) / 2
    z = math.sqrt(max(0.0, 1.0 - r[0, 0] - r[1, 1] + r[2, 2])) / 2
    x = math.copysign(x, r[2, 1] - r[1, 2])
    y = math.copysign(y, r[0, 2] - r[2, 0])
    z = math.copysign(z, r[1, 0] - r[0, 1])
    return x, y, z, w


# Camera link (x forward, y left, z up) -> ROS optical frame (x right, y down,
# z forward): p_link = LINK_FROM_OPTICAL @ p_optical.
LINK_FROM_OPTICAL = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]])


@dataclass(frozen=True)
class FieldObject:
    name: str
    object_type: str
    instance_id: str
    position: np.ndarray  # reported point (object centre) in the map frame


def load_field_objects(path, mode):
    """Detectable props for one course layout ('finals', 'qualification' or 'arena').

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
class StereoRig:
    """The front stereo pair as PL's depth node models it: a jointly rectified,
    ideal pinhole pair. left_p/right_p are the 3x4 rectified projection matrices
    from the same calibration YAML the depth node loads, so both sides agree.

    xyz/rpy mount the LEFT camera link in base_link (URDF convention, +x forward).
    Pixels are produced in the left camera's ROS optical frame.
    """

    xyz: tuple
    rpy: tuple
    left_p: np.ndarray
    right_p: np.ndarray
    width: int
    height: int
    max_range: float = 8.0
    min_range: float = 0.2
    pixel_stddev: float = 1.0                # one-sigma noise per pixel coordinate
    sources: tuple = ('object_detection',)   # one independent observation per source
    confidence: float = 0.9

    def optical_from_base(self):
        """(R, t): p_optical = R @ p_base + t."""
        r_base_optical = rpy_to_matrix(*self.rpy) @ LINK_FROM_OPTICAL
        return r_base_optical.T, -r_base_optical.T @ np.asarray(self.xyz, dtype=float)

    def optical_pose_in_map(self, robot_position, robot_rotation):
        """(R, t) of the left optical frame in map: p_map = R @ p_optical + t."""
        r_base_optical = rpy_to_matrix(*self.rpy) @ LINK_FROM_OPTICAL
        t = np.asarray(robot_position, dtype=float) + robot_rotation @ np.asarray(self.xyz, dtype=float)
        return robot_rotation @ r_base_optical, t

    def _inside(self, u, v):
        return 0.0 <= u < self.width and 0.0 <= v < self.height

    def project(self, point_base):
        """Noise-free (u_left, v_left, u_right, v_right) of a base_link point, or
        None if it is out of range or not inside BOTH images."""
        r, t = self.optical_from_base()
        p = r @ np.asarray(point_base, dtype=float) + t
        if p[2] < self.min_range or np.linalg.norm(p) > self.max_range:
            return None
        pixels = []
        for proj in (self.left_p, self.right_p):
            h = proj @ np.append(p, 1.0)
            if h[2] <= 0.0:
                return None
            u, v = h[0] / h[2], h[1] / h[2]
            if not self._inside(u, v):
                return None
            pixels.extend((u, v))
        return np.array(pixels)


@dataclass(frozen=True)
class Detection:
    obj: FieldObject
    topic_prefix: str
    position: np.ndarray    # map frame (m), noise included
    stddev: float           # one-sigma position noise per axis (m)
    range_m: float          # distance from base_link to the object


@dataclass(frozen=True)
class StereoDetection:
    obj: FieldObject
    source: str             # 'object_detection' or 'color_threshold'
    pixels: np.ndarray      # u_left, v_left, u_right, v_right (rectified, noise included)
    pixel_stddev: float
    confidence: float
    range_m: float          # distance from base_link to the object


@dataclass
class DetectorConfig:
    realistic: bool = False
    cameras: tuple = ()          # realistic mode only; first camera that sees a prop wins
    stereo: StereoRig = None     # realistic mode only; checked before `cameras`
    perfect_topic_prefix: str = '/objects'
    stddev_base_m: float = 0.01  # noise sigma at zero range (also the perfect-mode covariance)
    stddev_per_m: float = 0.0    # extra sigma per metre of range (realistic mode)
    dropout_prob: float = 0.0    # chance a visible prop is missed (realistic mode)


class FakeDetector:
    def __init__(self, objects, config=None, rng=None):
        self.objects = list(objects)
        self.config = config or DetectorConfig()
        self.rng = rng if rng is not None else np.random.default_rng()
        if self.config.realistic and not (self.config.cameras or self.config.stereo):
            raise ValueError('realistic mode needs at least one camera')
        if self.config.stereo is not None and not self.config.realistic:
            raise ValueError('stereo needs realistic mode')

    def detect(self, robot_position, robot_rotation):
        """Detections for a robot at robot_position (map, m) with orientation
        robot_rotation (3x3 matrix, base_link -> map).

        Returns Detection (a position) and, with a stereo rig, StereoDetection
        (pixels) items."""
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
            if cfg.stereo is not None:
                pixels = cfg.stereo.project(point_base)
                if pixels is not None:
                    detections.extend(self._stereo(obj, pixels, range_m))
                    continue
            camera = next((c for c in cfg.cameras if c.sees(point_base)), None)
            if camera is None or self.rng.random() < cfg.dropout_prob:
                continue
            stddev = cfg.stddev_base_m + cfg.stddev_per_m * range_m
            noisy = obj.position + self.rng.normal(0.0, stddev, 3)
            detections.append(Detection(obj, camera.topic_prefix, noisy, stddev, range_m))
        return detections

    def _stereo(self, obj, pixels, range_m):
        """One noisy observation per source. Each source drops out independently,
        and an observation whose noise pushes it off either image is lost."""
        rig = self.config.stereo
        out = []
        for source in rig.sources:
            if self.rng.random() < self.config.dropout_prob:
                continue
            noisy = pixels + self.rng.normal(0.0, rig.pixel_stddev, 4)
            if not (rig._inside(noisy[0], noisy[1]) and rig._inside(noisy[2], noisy[3])):
                continue
            out.append(StereoDetection(obj, source, noisy, rig.pixel_stddev, rig.confidence, range_m))
        return out
