"""15-state Quaternion Error-State Kalman Filter (ESKF) for Hornet XII.

Nominal state (16 scalars):
    p   (3): World ENU position [m]
    v   (3): World ENU linear velocity [m/s]
    q   (4): Unit quaternion Body-to-World in ROS xyzw order
    bg  (3): Body-frame gyroscope bias [rad/s]
    ba  (3): Body-frame accelerometer bias [m/s^2]

Error state (15D minimal vector, zero-mean after reset):
    dx = [dp(0:3), dv(3:6), dtheta(6:9), dbg(9:12), dba(12:15)]^T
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

from hornet_localization.noise_covariance import build_discrete_Q


def wrap_angle(rad: float) -> float:
    return math.atan2(math.sin(rad), math.cos(rad))


def skew(v: np.ndarray) -> np.ndarray:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    return np.array([
        [0.0, -z, y],
        [z, 0.0, -x],
        [-y, x, 0.0],
    ], dtype=float)


def right_jacobian(phi: np.ndarray) -> np.ndarray:
    """SO(3) derivative of Log(Exp(-phi) Exp(phi + epsilon)) at epsilon=0."""
    theta2 = float(phi @ phi)
    W = skew(phi)
    if theta2 < 1e-6:
        a = 0.5 - theta2 / 24.0 + theta2**2 / 720.0
        b = 1.0 / 6.0 - theta2 / 120.0 + theta2**2 / 5040.0
    else:
        theta = math.sqrt(theta2)
        a = (1.0 - math.cos(theta)) / theta2
        b = (theta - math.sin(theta)) / (theta2 * theta)
    return np.eye(3) - a * W + b * (W @ W)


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
    """Nominal: p(3), v(3), q_xyzw(4), b_g(3), b_a(3). Error state: [dp, dv, dtheta, dbg, dba]."""

    def __init__(
        self,
        accel_noise_std: float = 0.25,
        gyro_noise_std: float = 0.015,
        gyro_bias_rw_std: float = 1e-4,
        accel_bias_rw_std: float = 1e-4,
        accel_bias_init_std: float = 0.20,
        mag_yaw_noise_std: float = 0.08,
        use_mag: bool = False,
        ref_mag_yaw_rad: Optional[float] = None,
        mag_ready_samples: int = 1,
        mag_gate_rad: float = math.radians(15),
        mag_norm_tolerance: float = 0.20,
        depth_noise_std: float = 0.05,
        depth_relative_to_start: bool = True,
        gravity_mps2: float = 9.81,
        hold_vertical_zero: bool = True,
        max_dt_sec: float = 0.5,
        startup_align_samples: int = 0,
        startup_timeout_sec: float = 2.0,
        stationary_gyro_radps: float = 0.035,
        stationary_accel_mps2: float = 0.5,
        stationary_std_mps2: float = 0.12,
        gyro_bias_init_std: float = math.sqrt(1.5e-4),
        moving_start: bool = False,
    ) -> None:
        self.moving_start = moving_start
        self._process_std = (accel_noise_std, gyro_noise_std, gyro_bias_rw_std, accel_bias_rw_std)
        self._bg_init_var = float(gyro_bias_init_std) ** 2
        self._ba_init_var = float(accel_bias_init_std) ** 2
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
        self._mag_ready_samples = max(1, int(mag_ready_samples))
        self._mag_gate = float(mag_gate_rad)
        self._mag_norm_tol = float(mag_norm_tolerance)
        self._startup_align_samples = max(0, int(startup_align_samples))
        self._startup_timeout = float(startup_timeout_sec)
        self._stationary_gyro = float(stationary_gyro_radps)
        self._stationary_accel = float(stationary_accel_mps2)
        self._stationary_std = float(stationary_std_mps2)
        limits = (self._mag_gate, self._mag_norm_tol, self._startup_timeout,
                  self._stationary_gyro, self._stationary_accel, self._stationary_std)
        if not all(math.isfinite(x) and x > 0 for x in limits):
            raise ValueError("Invalid magnetic or alignment threshold")
        self.reset()

    def reset(self) -> None:
        self.p = np.zeros(3, dtype=float)
        self.v = np.zeros(3, dtype=float)
        self.q = np.array([0.0, 0.0, 0.0, 1.0], dtype=float)
        self.bg = np.zeros(3, dtype=float)
        self.ba = np.zeros(3, dtype=float)

        pz_init_var = 1e-6 if self._hold_z else 1e-2
        vz_init_var = 1e-6 if self._hold_z else 1e-2
        yaw_init_var = 1e-2 if self._use_mag else 1e-6
        bg_xy_init_var = bgz_init_var = self._bg_init_var
        ba_xy_init_var = self._ba_init_var
        baz_init_var = 1e-12 if self._hold_z else self._ba_init_var

        self.P = np.diag([
            1e-4, 1e-4, pz_init_var,                       # dp (0:3)
            1e-2, 1e-2, vz_init_var,                       # dv (3:6)
            1e-2, 1e-2, yaw_init_var,                      # dtheta (6:9)
            bg_xy_init_var, bg_xy_init_var, bgz_init_var,  # dbg (9:12)
            ba_xy_init_var, ba_xy_init_var, baz_init_var,  # dba (12:15)
        ])
        self._last_imu_sec: Optional[float] = None
        self._prev_accel = self._prev_gyro = None
        self._last_flow_sec: Optional[float] = None
        self._last_mag_sec: Optional[float] = None
        self._last_depth_sec: Optional[float] = None
        self._ref_mag_yaw_rad: Optional[float] = self._init_ref_mag_yaw_rad
        self._ref_depth_down_m: Optional[float] = None
        self._depth_origin_samples = ()
        self._flow_updates: int = 0
        self._align_accel_samples = ()
        self._startup_start = None
        self._initial_quiet = True
        self.startup_status = 'ready' if not self._startup_align_samples else 'preparing'
        self.reference_cov = None
        self.flow_streak = 0
        self.flow_nis = None
        # A later velocity fix does not observe the XY origin lost before it.
        # This latch is part of each replay checkpoint, not wall-clock state.
        self.position_degraded = False
        if self.moving_start:
            self.startup_status = 'collecting'
            # Local yaw is defined at first IMU, independent of magnetic north.
            self.P[8, 8] = 1.e-12
        self._mag_locked = False
        self._mag_candidates = ()
        self._mag_norm = None
        self._mag_dip = None
        self._last_mag_seen = None
        self.mag_rejections = 0

    @property
    def _mag_active(self) -> bool:
        return self._use_mag and self._mag_locked

    def _prepare(self, t, a, w):
        """Use only a contiguous quiet IMU window. Never arrest the gyro."""
        if self.startup_status != 'preparing':
            return
        if self._startup_start is None:
            self._startup_start = t
        elapsed = t - self._startup_start
        if elapsed >= self._startup_timeout:
            self.startup_status = 'timed_out'
            self._align_accel_samples = ()
            return
        if (np.linalg.norm(w) > self._stationary_gyro
                or abs(np.linalg.norm(a) - self._g[2]) > self._stationary_accel
                or np.linalg.norm(quat_to_rot(self.q) @ a - self._g) > 0.8):
            self._align_accel_samples = ()
            self._initial_quiet = False
            return
        n = self._startup_align_samples
        self._align_accel_samples = (*self._align_accel_samples, a)[-n:]
        if len(self._align_accel_samples) < n:
            return
        window = np.asarray(self._align_accel_samples)
        if np.max(window.std(axis=0)) > self._stationary_std:
            self._initial_quiet = False
            return
        # Discard provisional gravity leakage only for an uninterrupted
        # stationary start with no independent motion observations.
        if self._initial_quiet and not self._flow_updates and self._last_depth_sec is None:
            self.p.fill(0.)
            self.v.fill(0.)
        x, y, z = window.mean(axis=0)
        roll = math.atan2(y, z)
        pitch = math.atan2(-x, math.hypot(y, z))
        rot = quat_to_rot(self.q)
        yaw = math.atan2(rot[1, 0], rot[0, 0])
        tilt = quat_mul(rotvec_to_quat(np.array([0., pitch, 0.])),
                        rotvec_to_quat(np.array([roll, 0., 0.])))
        self.q = quat_mul(rotvec_to_quat(np.array([0., 0., yaw])), tilt)
        self.q /= np.linalg.norm(self.q)
        self.startup_status = 'aligned'
        self._align_accel_samples = ()

    def predict_imu(
        self,
        timestamp_sec: float,
        accel_body: Tuple[float, float, float],
        gyro_body: Tuple[float, float, float],
    ) -> bool:
        a_meas = np.array(accel_body, dtype=float)
        w_meas = np.array(gyro_body, dtype=float)
        if not (math.isfinite(timestamp_sec) and np.all(np.isfinite(a_meas)) and np.all(np.isfinite(w_meas))):
            return False

        if self._last_imu_sec is not None:
            dt = timestamp_sec - self._last_imu_sec
            if dt <= 0.0:
                return False
            if dt > self._max_dt_sec:
                # No known input over this gap. Start a new estimation epoch.
                self.reset()
                self._last_imu_sec = timestamp_sec
                self._prev_accel, self._prev_gyro = a_meas, w_meas
                return False
            self._propagate(dt, a_meas, w_meas)
        self._prev_accel, self._prev_gyro = a_meas, w_meas
        self._last_imu_sec = timestamp_sec
        self._prepare(timestamp_sec, a_meas, w_meas)
        if self._last_mag_seen is not None and timestamp_sec - self._last_mag_seen > 0.5:
            self._mag_locked = False
            self._mag_candidates = ()
        return True

    def _propagate(self, dt, a_meas, w_meas):
        # Sampled specific force belongs to the attitude at its own timestamp.
        a0 = self._prev_accel - self.ba
        a1 = a_meas - self.ba
        phi = ((self._prev_gyro + w_meas) * .5 - self.bg) * dt
        self._prev_accel, self._prev_gyro = a_meas, w_meas
        R = quat_to_rot(self.q)
        dq = rotvec_to_quat(phi)
        D = quat_to_rot(dq)
        R1 = R @ D
        a_world = .5 * (R @ a0 + R1 @ a1) - self._g

        self.p = self.p + self.v * dt + 0.5 * a_world * (dt * dt)
        self.v = self.v + a_world * dt
        self.q = quat_mul(self.q, dq)
        self.q /= np.linalg.norm(self.q)

        if self._hold_z:
            self.p[2] = 0.0
            self.v[2] = 0.0

        F = self._transition(dt, R, D, phi, a0, a1)
        Q = build_discrete_Q(dt, *self._process_std)

        if self._hold_z:
            # Keep clamped vertical states (p_z, v_z, b_az) decoupled from covariance growth
            for idx in (2, 5, 14):
                F[idx, :] = 0.0
                F[:, idx] = 0.0
                F[idx, idx] = 1.0
                Q[idx, :] = 0.0
                Q[:, idx] = 0.0

        # Keep uncertainty propagation active even when heading is unaided.
        if self.reference_cov is not None:
            self.reference_cov[:15] = F @ self.reference_cov[:15]
        self.P = F @ self.P @ F.T + Q
        self.P = 0.5 * (self.P + self.P.T)
        if (self.moving_start and self._last_flow_sec is None
                and max(self.P[0, 0], self.P[1, 1]) > .25):
            self.position_degraded = True
        return F

    @staticmethod
    def _transition(dt, R, D, phi, a0, a1):
        """Jacobian of endpoint-averaged world acceleration in right errors."""
        R1 = R @ D
        J = right_jacobian(phi) * dt
        F = np.eye(15)
        F[:3, 3:6] = np.eye(3) * dt
        F[3:6, 6:9] = -.5 * dt * R @ skew(a0 + D @ a1)
        F[3:6, 9:12] = .5 * dt * R1 @ skew(a1) @ J
        F[3:6, 12:15] = -.5 * dt * (R + R1)
        F[:3, 6:] = .5 * dt * F[3:6, 6:]
        F[6:9, 6:9] = D.T
        F[6:9, 9:12] = -J
        return F

    def _apply_update(
        self,
        H: np.ndarray,
        innov: np.ndarray,
        R_meas: np.ndarray,
        heading_only: bool = False,
        magnetic: bool = False,
        flow: bool = False,
    ) -> bool:
        """Apply Joseph-form Kalman correction, state injection, and error reset."""
        # Keep the estimated magnetic reference as a scalar nuisance variable.
        prior = self.P
        if self.reference_cov is not None:
            prior = np.empty((16, 16))
            prior[:15, :15] = self.P
            prior[:, 15] = prior[15, :] = self.reference_cov
            H = np.pad(H, ((0, 0), (0, 1)))
            if magnetic:
                H[0, 15] = -1.
        S = H @ prior @ H.T + R_meas
        S = 0.5 * (S + S.T)
        try:
            K = np.linalg.solve(S, H @ prior).T
            if flow:
                self.flow_nis = float(innov @ np.linalg.solve(S, innov))
        except np.linalg.LinAlgError:
            return False

        if not np.all(np.isfinite(K)):
            return False

        # Mask decoupled rows of K BEFORE injection AND Joseph covariance update
        # so the posterior covariance matches the actual gain applied.
        if self._hold_z:
            K[2, :] = 0.0
            K[5, :] = 0.0
            K[14, :] = 0.0
        if not self._mag_active and not heading_only and not self.moving_start:
            K[8, :] = 0.0
            K[11, :] = 0.0
        if heading_only:
            # In a right error, pure world yaw is R^T e_z, not body z.
            # Project before both injection and Joseph, retaining only bg_z.
            up = quat_to_rot(self.q)[2, :]
            K[6:9] = np.outer(up, up) @ K[6:9]
            K[:6] = 0.
            K[9:11] = 0.
            K[12:15] = 0.

        dx = (K @ innov).ravel()

        # Inject error state into nominal state (addition + right quaternion composition)
        self.p = self.p + dx[0:3]
        self.v = self.v + dx[3:6]
        self.q = quat_mul(self.q, rotvec_to_quat(dx[6:9]))
        self.q /= np.linalg.norm(self.q)
        self.bg = self.bg + dx[9:12]
        self.ba = self.ba + dx[12:15]

        if self._hold_z:
            self.p[2] = 0.0
            self.v[2] = 0.0
            self.ba[2] = 0.0

        # Joseph posterior still lives in the old right-error coordinates.
        I_KH = np.eye(len(prior)) - K @ H
        posterior = I_KH @ prior @ I_KH.T + K @ R_meas @ K.T
        # q+ = q Exp(dtheta). Recenter the entire covariance, including all
        # attitude cross-covariances, at the injected nominal quaternion.
        G = np.eye(len(prior))
        G[6:9, 6:9] = right_jacobian(dx[6:9])
        posterior = G @ posterior @ G.T
        posterior = 0.5 * (posterior + posterior.T)
        self.P = posterior[:15, :15]
        if self.reference_cov is not None:
            self.reference_cov = posterior[:, 15].copy()
            self._ref_mag_yaw_rad = wrap_angle(self._ref_mag_yaw_rad + dx[15])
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

        H = np.zeros((2, 15), dtype=float)
        H[:, 3:6] = R.T[0:2, :]
        H[:, 6:9] = skew(vb)[0:2, :]
        if self._hold_z:
            H[:, 5] = 0.0
        if not self._mag_active and not self.moving_start:
            H[:, 8] = 0.0

        if not self._apply_update(H, innov, R_meas, flow=True):
            return False
        if self._last_flow_sec is None or timestamp_sec-self._last_flow_sec > .2000001:
            self.flow_streak = 0
        self.flow_streak += 1
        self._last_flow_sec = timestamp_sec
        self._flow_updates += 1
        return True

    def update_mag(
        self,
        timestamp_sec: float,
        mag_body: Tuple[float, float, float],
        mag_yaw_var_rad2: Optional[float] = None,
    ) -> bool:
        """Fuse tilt-compensated magnetometer heading when use_mag is True."""
        if not self._use_mag or self.startup_status in ('preparing', 'collecting'):
            return False
        if not math.isfinite(timestamp_sec):
            return False
        if self._last_mag_seen is not None:
            dt = timestamp_sec - self._last_mag_seen
            if dt <= 0:
                return False
            if dt > 0.5:
                self._mag_locked = False
                self._mag_candidates = ()
        self._last_mag_seen = timestamp_sec
        m = np.asarray(mag_body, dtype=float)
        var = self._mag_yaw_var if mag_yaw_var_rad2 is None else float(mag_yaw_var_rad2)
        if m.shape != (3,) or not np.isfinite(m).all() or not math.isfinite(var) or var <= 0:
            return self._reject_mag()
        R = quat_to_rot(self.q)
        mw = R @ m
        norm = np.linalg.norm(mw)
        mh2 = float(mw[:2] @ mw[:2])
        if not math.isfinite(norm) or norm < 1e-9 or mh2 < (0.2 * norm)**2:
            return self._reject_mag()
        angle = math.atan2(mw[1], mw[0])
        dip = math.atan2(mw[2], math.sqrt(mh2))
        if self._mag_norm is not None and (
                abs(norm / self._mag_norm - 1.) > self._mag_norm_tol
                or abs(dip - self._mag_dip) > self._mag_gate):
            return self._reject_mag()
        if self._ref_mag_yaw_rad is not None:
            error = wrap_angle(self._ref_mag_yaw_rad - angle)
            if abs(error) > self._mag_gate:
                return self._reject_mag()
        if not self._mag_locked:
            if self._mag_candidates:
                a0, n0, d0 = self._mag_candidates[0]
                if (abs(wrap_angle(angle - a0)) > 0.5 * self._mag_gate
                        or abs(norm / n0 - 1.) > self._mag_norm_tol
                        or abs(dip - d0) > 0.5 * self._mag_gate):
                    self._mag_candidates = ()
            self._mag_candidates += ((angle, norm, dip),)
            if len(self._mag_candidates) < self._mag_ready_samples:
                return False
            angles, norms, dips = np.asarray(self._mag_candidates).T
            self._mag_candidates = ()
            if self._mag_norm is None:
                self._mag_norm = float(norms.mean())
                self._mag_dip = float(dips.mean())
            if self._ref_mag_yaw_rad is None:
                self._ref_mag_yaw_rad = math.atan2(np.sin(angles).mean(), np.cos(angles).mean())
                self._last_mag_sec = timestamp_sec
                self._mag_locked = True
                return True

        innov = np.array([error])
        # Exact 3D Jacobian of wrap(ref_yaw - atan2(mw_y, mw_x)) w.r.t. dtheta;
        # reduces identically to R[2, :] when magnetic dip mw_z == 0.
        H = np.zeros((1, 15), dtype=float)
        H[0, 6:9] = (np.array([mw[1], -mw[0], 0.0], dtype=float) @ skew(mw) @ R) / mh2
        R_meas = np.array([[var]], dtype=float)

        s = (H @ self.P @ H.T).item() + var
        if self.reference_cov is not None:
            s += self.reference_cov[15] - 2*(H @ self.reference_cov[:15]).item()
        if error**2 > 16.0 * s:
            return self._reject_mag()
        if not self._apply_update(H, innov, R_meas, heading_only=True, magnetic=True):
            return self._reject_mag()
        self._mag_locked = True
        self._last_mag_sec = timestamp_sec
        return True

    def _reject_mag(self):
        self.mag_rejections += 1
        self._mag_locked = False
        self._mag_candidates = ()
        return False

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
                if self.startup_status == 'preparing' and self._initial_quiet:
                    self._depth_origin_samples = (float(depth_down_m),)
                self._last_depth_sec = timestamp_sec
                return True
            if self._depth_origin_samples:
                # Learn the common pressure datum only during the initial
                # quiet window. Do not fuse these readings a second time.
                quiet = self._initial_quiet and self.startup_status != 'timed_out'
                stable = abs(depth_down_m - self._ref_depth_down_m) <= 4.*math.sqrt(2.*var)
                if quiet and stable and self.startup_status == 'preparing':
                    self._depth_origin_samples += (float(depth_down_m),)
                    self._last_depth_sec = timestamp_sec
                    return True
                if quiet and stable and self.startup_status == 'aligned':
                    self._ref_depth_down_m = float(np.mean(self._depth_origin_samples))
                self._depth_origin_samples = ()
            z_world = -(float(depth_down_m) - self._ref_depth_down_m)
        else:
            z_world = -float(depth_down_m)

        innov = np.array([z_world - float(self.p[2])], dtype=float)
        H = np.zeros((1, 15), dtype=float)
        H[0, 2] = 1.0
        R_meas = np.array([[var]], dtype=float)

        if not self._apply_update(H, innov, R_meas):
            return False
        self._last_depth_sec = timestamp_sec
        return True

    def body_velocity(self) -> np.ndarray:
        return quat_to_rot(self.q).T @ self.v
