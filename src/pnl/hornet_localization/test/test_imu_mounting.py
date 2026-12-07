"""Rigid mounting regression tests; runnable without ROS or pytest."""
import math
import unittest

from hornet_localization.imu_mounting import (
    ImuMountingCompensator, multiply, unit_quaternion,
)

IDENTITY = (0.0, 0.0, 0.0, 1.0)
ZERO = (0.0, 0.0, 0.0)
G = (0.0, 0.0, 9.8)
S = math.sqrt(0.5)


class MountingTests(unittest.TestCase):
    def assertVector(self, actual, expected):
        for a, b in zip(actual, expected):
            self.assertAlmostEqual(a, b, places=10)

    def sample(self, c, t=0.0, a=G, w=ZERO, orientation=IDENTITY,
               r=ZERO, mount=IDENTITY):
        return c.update(t, a, w, orientation, r, mount)

    def test_identity_preserves_reading_and_gravity(self):
        c = ImuMountingCompensator()
        a, w, q = self.sample(c, a=(1, 2, 9.8), w=(3, 4, 5))
        self.assertVector(a, (1, 2, 9.8))
        self.assertVector(w, (3, 4, 5))
        self.assertVector(q, IDENTITY)

    def test_roll_mount_rotates_gravity_and_orientation(self):
        c = ImuMountingCompensator()
        roll90 = (S, 0, 0, S)
        a, w, q = self.sample(c, a=(0, 9.8, 0),
                               orientation=roll90, mount=roll90)
        self.assertVector(a, G)
        self.assertVector(q, IDENTITY)

    def test_yaw_mount_rotates_gyro(self):
        c = ImuMountingCompensator()
        yaw90 = (0, 0, S, S)
        a, w, q = self.sample(c, w=(1, 0, 0),
                               orientation=yaw90, mount=yaw90)
        self.assertVector(w, (0, 1, 0))
        self.assertVector(q, IDENTITY)

    def test_orientation_composition_order(self):
        c = ImuMountingCompensator()
        base = (0, S, 0, S)
        mount = (S, 0, 0, S)
        result = self.sample(c, orientation=multiply(base, mount), mount=mount)
        self.assertVector(result[2], base)

    def test_offset_seeds_before_integrating(self):
        c = ImuMountingCompensator()
        self.assertIsNone(self.sample(c, r=(0.04, 0, 0.07)))
        self.assertVector(self.sample(c, t=0.01, r=(0.04, 0, 0.07))[0], G)

    def test_centripetal_acceleration_removed(self):
        c = ImuMountingCompensator()
        self.sample(c, a=(-4, 0, 9.8), w=(0, 0, 2), r=(1, 0, 0))
        result = self.sample(c, t=0.1, a=(-4, 0, 9.8),
                             w=(0, 0, 2), r=(1, 0, 0))
        self.assertVector(result[0], G)

    def test_tangential_acceleration_removed(self):
        c = ImuMountingCompensator()
        self.sample(c, r=(1, 0, 0))
        result = self.sample(c, t=0.1, a=(-4, 20, 9.8),
                             w=(0, 0, 2), r=(1, 0, 0))
        self.assertVector(result[0], G)

    def test_rotation_and_offset_together(self):
        c = ImuMountingCompensator()
        mount = (S, 0, 0, S)
        for t in (0, 0.1):
            result = self.sample(c, t=t, a=(-4, 9.8, 0), w=(0, 2, 0),
                                 r=(1, 0, 0), mount=mount, orientation=mount)
        self.assertVector(result[0], G)
        self.assertVector(result[1], (0, 0, 2))
        self.assertVector(result[2], IDENTITY)

    def test_translation_acceleration_not_removed(self):
        c = ImuMountingCompensator()
        for t in (0, 0.1):
            result = self.sample(c, t=t, a=(-2, -3, 13.8),
                                 w=(0, 0, 2), r=(1, 0, 0))
        self.assertVector(result[0], (2, -3, 13.8))

    def test_gap_reseeds_offset_history(self):
        c = ImuMountingCompensator()
        self.sample(c, r=(1, 0, 0))
        self.assertIsNone(self.sample(c, t=1, r=(1, 0, 0)))
        self.assertIsNotNone(self.sample(c, t=1.1, r=(1, 0, 0)))

    def test_backward_clock_jump_reseeds(self):
        c = ImuMountingCompensator()
        self.sample(c, t=10, r=(1, 0, 0))
        self.assertIsNone(self.sample(c, t=0, r=(1, 0, 0)))
        self.assertIsNotNone(self.sample(c, t=0.1, r=(1, 0, 0)))

    def test_duplicate_and_small_backward_samples_leave_history(self):
        c = ImuMountingCompensator()
        self.sample(c, t=1, r=(1, 0, 0))
        previous = c._previous
        self.assertIsNone(self.sample(c, t=1, r=(1, 0, 0)))
        self.assertIsNone(self.sample(c, t=0.9, r=(1, 0, 0)))
        self.assertEqual(c._previous, previous)

    def test_changed_mounting_reseeds(self):
        c = ImuMountingCompensator()
        self.sample(c, r=(1, 0, 0))
        self.assertIsNone(self.sample(c, t=0.1, r=(0, 1, 0)))

    def test_invalid_vectors_do_not_change_history(self):
        for kwargs in ({'a': (float('nan'), 0, 0)},
                       {'w': (0, float('inf'), 0)},
                       {'r': (float('nan'), 0, 0)},
                       {'t': float('nan')}, {'a': (1, 2)}):
            c = ImuMountingCompensator()
            self.sample(c)
            previous = c._previous
            with self.assertRaises(ValueError):
                self.sample(c, **kwargs)
            self.assertEqual(c._previous, previous)

    def test_invalid_quaternions_rejected(self):
        for q in ((0, 0, 0, 0), (0, 0, float('nan'), 1), (0, 0, 1)):
            with self.assertRaises(ValueError):
                unit_quaternion(q)

    def test_non_unit_quaternions_normalized(self):
        self.assertVector(unit_quaternion((0, 0, 0, 2)), IDENTITY)


if __name__ == '__main__':
    unittest.main()
