"""12-state Quaternion Error-State Kalman Filter (ESKF) for Hornet XII.

Nominal state (13 scalars):
    p   (3): World ENU position [m]
    v   (3): World ENU linear velocity [m/s]
    q   (4): Unit quaternion Body-to-World in ROS xyzw order
    bg  (3): Body-frame gyroscope bias [rad/s]

Error state (12D minimal vector, zero-mean after reset):
    dx = [dp(0:3), dv(3:6), dtheta(6:9), dbg(9:12)]^T
    with right-multiplicative attitude error: q_true = q (*) dq(dtheta).

Sensor hooks:
    - predict_imu(t, accel_body, gyro_body)      : 6-axis IMU propagation
    - update_flow(t, vel_body_xy, cov_body_2x2)  : Body-frame horizontal optical flow
    - update_mag(t, mag_body)                    : Tilt-compensated magnetometer heading
    - update_depth(t, depth_down_m, depth_var)   : Pressure depth (positive-down metres)
"""

import math
from typing import Optional, Tuple
import numpy as np


def wrap_angle(rad: float) -> float:
    return math.atan2(math.sin(rad), math.cos(rad))


def skew(v: np.ndarray) -> np.ndarray:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    return np.array([
        [0.0, -z, y],
        [z, 0.0, -x],
        [-y, x, 0.0],
    ], dtype=float)


def quat_mul(q1: np.ndarray, q2: np.ndarray) -> np.ndarray:
    """Hamilton product in ROS xyzw order."""
    x1, y1, z1, w1 = q1
    x2, y2, z2, w2 = q2
    return np.array([
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
    ], dtype=float)


def rotvec_to_quat(rv: np.ndarray) -> np.ndarray:
    ang = float(np.linalg.norm(rv))
    if ang < 1e-12:
        q = np.array([0.5 * rv[0], 0.5 * rv[1], 0.5 * rv[2], 1.0], dtype=float)
        return q / np.linalg.norm(q)
    axis = rv / ang
    s = math.sin(0.5 * ang)
    return np.array([axis[0] * s, axis[1] * s, axis[2] * s, math.cos(0.5 * ang)], dtype=float)


def quat_to_rot(q: np.ndarray) -> np.ndarray:
    """Rotation matrix R_world_from_body for unit quaternion in xyzw order."""
    x, y, z, w = q
    return np.array([
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w),       2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w),       1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w),       2.0 * (y * z + x * w),       1.0 - 2.0 * (x * x + y * y)],
    ], dtype=float)


class QuaternionEkfEstimator:
    """Nominal: p(3), v(3), q_xyzw(4), b_g(3). Error state: [dp, dv, dtheta, dbg]."""

    def __init__(
        self,
        accel_noise_std: float = 0.25,
        gyro_noise_std: float = 0.015,
        gyro_bias_rw_std: float = 1e-4,
        mag_yaw_noise_std: float = 0.08,
        use_mag: bool = False,
        ref_mag_yaw_rad: Optional[float] = None,
        depth_noise_std: float = 0.05,
        depth_relative_to_start: bool = True,
        gravity_mps2: float = 9.81,
        hold_vertical_zero: bool = True,
        max_dt_sec: float = 0.5,
    ) -> None:
        self._accel_var = float(accel_noise_std) ** 2
        self._gyro_var = float(gyro_noise_std) ** 2
        self._bg_rw_var = float(gyro_bias_rw_std) ** 2
        self._mag_yaw_var = float(mag_yaw_noise_std) ** 2
        self._depth_var = float(depth_noise_std) ** 2
        self._use_mag = bool(use_mag)
        self._init_ref_mag_yaw_rad = (
            None if ref_mag_yaw_rad is None else wrap_angle(float(ref_mag_yaw_rad))
        )
        self._depth_relative_to_start = bool(depth_relative_to_start)
        self._g = np.array([0.0, 0.0, float(gravity_mps2)], dtype=float)
        self._hold_z = bool(hold_vertical_zero)
        self._max_dt_sec = float(max_dt_sec)
        self.reset()

    def reset(self) -> None:
        self.p = np.zeros(3, dtype=float)
        self.v = np.zeros(3, dtype=float)
        self.q = np.array([0.0, 0.0, 0.0, 1.0], dtype=float)
        self.bg = np.zeros(3, dtype=float)

        pz_init_var = 1e-6 if self._hold_z else 1e-2
        vz_init_var = 1e-6 if self._hold_z else 1e-2
        yaw_init_var = 1e-2 if self._use_mag else 1e-6
        bgz_init_var = 1e-4 if self._use_mag else 1e-12

        self.P = np.diag([
            1e-4, 1e-4, pz_init_var,         # dp
            1e-2, 1e-2, vz_init_var,         # dv
            1e-2, 1e-2, yaw_init_var,        # dtheta (roll, pitch, yaw)
            1e-4, 1e-4, bgz_init_var,        # dbg
        ])
        self._last_imu_sec: Optional[float] = None
        self._last_flow_sec: Optional[float] = None
        self._last_mag_sec: Optional[float] = None
        self._last_depth_sec: Optional[float] = None
        self._ref_mag_yaw_rad: Optional[float] = self._init_ref_mag_yaw_rad
        self._ref_depth_down_m: Optional[float] = None

    def predict_imu(
        self,
        timestamp_sec: float,
        accel_body: Tuple[float, float, float],
        gyro_body: Tuple[float, float, float],
    ) -> bool:
        a = np.array(accel_body, dtype=float)
        w_meas = np.array(gyro_body, dtype=float)
        if not (math.isfinite(timestamp_sec) and np.all(np.isfinite(a)) and np.all(np.isfinite(w_meas))):
            return False

        if self._last_imu_sec is None:
            self._last_imu_sec = timestamp_sec
            return True

        dt = timestamp_sec - self._last_imu_sec
        if abs(dt) > self._max_dt_sec:
            self._last_imu_sec = timestamp_sec
            return False
        if dt <= 0.0:
            return False
        self._last_imu_sec = timestamp_sec

        w = w_meas - self.bg
        R = quat_to_rot(self.q)
        a_world = R @ a - self._g

        # Nominal state propagation
        self.p = self.p + self.v * dt + 0.5 * a_world * (dt * dt)
        self.v = self.v + a_world * dt
        self.q = quat_mul(self.q, rotvec_to_quat(w * dt))
        self.q /= np.linalg.norm(self.q)

        if self._hold_z:
            self.p[2] = 0.0
            self.v[2] = 0.0

        # Exact discrete error-state transition Jacobian F (12x12, Sola 2017)
        R_a_skew = R @ skew(a)
        F = np.eye(12, dtype=float)
        F[0:3, 3:6] = np.eye(3) * dt
        F[0:3, 6:9] = -0.5 * R_a_skew * (dt * dt)
        F[3:6, 6:9] = -R_a_skew * dt
        F[6:9, 6:9] = quat_to_rot(rotvec_to_quat(-w * dt))
        F[6:9, 9:12] = -np.eye(3) * dt

        # Continuous-time white-noise discretization (exact p-v block, linear in dt)
        Q = np.zeros((12, 12), dtype=float)
        Q[0:3, 0:3] = np.eye(3) * (((dt ** 3) / 3.0) * self._accel_var)
        Q[0:3, 3:6] = np.eye(3) * (0.5 * (dt * dt) * self._accel_var)
        Q[3:6, 0:3] = Q[0:3, 3:6]
        Q[3:6, 3:6] = np.eye(3) * (dt * self._accel_var)
        Q[6:9, 6:9] = np.eye(3) * (dt * self._gyro_var)
        Q[9:12, 9:12] = np.eye(3) * (dt * self._bg_rw_var)

        if self._hold_z:
            # Keep clamped vertical states (p_z, v_z) decoupled from covariance growth
            for idx in (2, 5):
                F[idx, :] = 0.0
                F[:, idx] = 0.0
                F[idx, idx] = 1.0
                Q[idx, :] = 0.0
                Q[:, idx] = 0.0

        if not self._use_mag:
            # Keep unobservable yaw & yaw-bias decoupled when magnetometer is disabled
            for idx in (8, 11):
                F[idx, :] = 0.0
                F[:, idx] = 0.0
                F[idx, idx] = 1.0
                Q[idx, :] = 0.0
                Q[:, idx] = 0.0

        self.P = F @ self.P @ F.T + Q
        self.P = 0.5 * (self.P + self.P.T)
        return True

    def _apply_update(
        self,
        H: np.ndarray,
        innov: np.ndarray,
        R_meas: np.ndarray,
    ) -> bool:
        """Apply Joseph-form Kalman correction, state injection, and error reset."""
        S = H @ self.P @ H.T + R_meas
        S = 0.5 * (S + S.T)
        try:
            K = np.linalg.solve(S, H @ self.P).T
        except np.linalg.LinAlgError:
            return False

        if not np.all(np.isfinite(K)):
            return False

        # Mask decoupled rows of K BEFORE injection AND Joseph covariance update
        # so the posterior covariance matches the actual gain applied.
        if self._hold_z:
            K[2, :] = 0.0
            K[5, :] = 0.0
        if not self._use_mag:
            K[8, :] = 0.0
            K[11, :] = 0.0

        dx = (K @ innov).ravel()

        # Inject error state into nominal state (addition + right quaternion composition)
        self.p = self.p + dx[0:3]
        self.v = self.v + dx[3:6]
        self.q = quat_mul(self.q, rotvec_to_quat(dx[6:9]))
        self.q /= np.linalg.norm(self.q)
        self.bg = self.bg + dx[9:12]

        if self._hold_z:
            self.p[2] = 0.0
            self.v[2] = 0.0

        # Numerically stable Joseph form + symmetrization
        I_KH = np.eye(12, dtype=float) - K @ H
        self.P = I_KH @ self.P @ I_KH.T + K @ R_meas @ K.T
        self.P = 0.5 * (self.P + self.P.T)
        return True

    def update_flow(
        self,
        timestamp_sec: float,
        vel_body_xy: Tuple[float, float],
        cov_body_2x2: np.ndarray,
    ) -> bool:
        """Fuse 2D Body-frame horizontal velocity from optical flow."""
        z = np.array(vel_body_xy, dtype=float)
        if not (math.isfinite(timestamp_sec) and np.all(np.isfinite(z))):
            return False
        if cov_body_2x2.shape != (2, 2) or not np.all(np.isfinite(cov_body_2x2)):
            return False
        if self._last_flow_sec is not None and timestamp_sec <= self._last_flow_sec:
            return False

        R_meas = 0.5 * (cov_body_2x2 + cov_body_2x2.T)
        if R_meas[0, 0] <= 0.0 or R_meas[1, 1] <= 0.0 or np.linalg.det(R_meas) <= 0.0:
            return False

        R = quat_to_rot(self.q)
        vb = R.T @ self.v
        innov = z - vb[0:2]

        H = np.zeros((2, 12), dtype=float)
        H[:, 3:6] = R.T[0:2, :]
        H[:, 6:9] = skew(vb)[0:2, :]
        if self._hold_z:
            H[:, 5] = 0.0
        if not self._use_mag:
            H[:, 8] = 0.0

        if not self._apply_update(H, innov, R_meas):
            return False
        self._last_flow_sec = timestamp_sec
        return True

    def update_mag(
        self,
        timestamp_sec: float,
        mag_body: Tuple[float, float, float],
        mag_yaw_var_rad2: Optional[float] = None,
    ) -> bool:
        """Fuse tilt-compensated magnetometer heading when use_mag is True."""
        if not self._use_mag:
            return False
        m = np.array(mag_body, dtype=float)
        if not (math.isfinite(timestamp_sec) and np.all(np.isfinite(m))):
            return False
        if self._last_mag_sec is not None and timestamp_sec <= self._last_mag_sec:
            return False

        var = self._mag_yaw_var if mag_yaw_var_rad2 is None else float(mag_yaw_var_rad2)
        if not math.isfinite(var) or var <= 0.0:
            return False

        R = quat_to_rot(self.q)
        mw = R @ m
        mh2 = float(mw[0] * mw[0] + mw[1] * mw[1])
        if mh2 < 1e-18:
            return False

        meas_angle = math.atan2(float(mw[1]), float(mw[0]))
        if self._ref_mag_yaw_rad is None:
            self._ref_mag_yaw_rad = meas_angle
            self._last_mag_sec = timestamp_sec
            return True

        innov = np.array([wrap_angle(self._ref_mag_yaw_rad - meas_angle)], dtype=float)
        # Exact 3D Jacobian of wrap(ref_yaw - atan2(mw_y, mw_x)) w.r.t. dtheta;
        # reduces identically to R[2, :] when magnetic dip mw_z == 0.
        H = np.zeros((1, 12), dtype=float)
        H[0, 6:9] = (np.array([mw[1], -mw[0], 0.0], dtype=float) @ skew(mw) @ R) / mh2
        R_meas = np.array([[var]], dtype=float)

        if not self._apply_update(H, innov, R_meas):
            return False
        self._last_mag_sec = timestamp_sec
        return True

    def update_depth(
        self,
        timestamp_sec: float,
        depth_down_m: float,
        depth_var_m2: Optional[float] = None,
    ) -> bool:
        """Fuse pressure-sensor depth (positive-down metres) into World ENU p_z.

        Requires hold_vertical_zero=False; returns False if vertical motion is locked.
        """
        if self._hold_z:
            return False
        if not (math.isfinite(timestamp_sec) and math.isfinite(depth_down_m)):
            return False
        if self._last_depth_sec is not None and timestamp_sec <= self._last_depth_sec:
            return False

        var = self._depth_var if depth_var_m2 is None else float(depth_var_m2)
        if not math.isfinite(var) or var <= 0.0:
            return False

        if self._depth_relative_to_start:
            if self._ref_depth_down_m is None:
                self._ref_depth_down_m = float(depth_down_m)
                self._last_depth_sec = timestamp_sec
                return True
            z_world = -(float(depth_down_m) - self._ref_depth_down_m)
        else:
            z_world = -float(depth_down_m)

        innov = np.array([z_world - float(self.p[2])], dtype=float)
        H = np.zeros((1, 12), dtype=float)
        H[0, 2] = 1.0
        R_meas = np.array([[var]], dtype=float)

        if not self._apply_update(H, innov, R_meas):
            return False
        self._last_depth_sec = timestamp_sec
        return True

    def body_velocity(self) -> np.ndarray:
        return quat_to_rot(self.q).T @ self.v
