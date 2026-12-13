"""Sensor-noise-to-covariance conversion algorithm for Hornet ESKF and Optical Flow.

Converts discrete sensor datasheet / Gazebo noise specs (e.g. from hornet_params.yaml)
and empirical corner-tracker optical-flow residuals into physically grounded ESKF
matrices (P0, Q(dt), R_mag, R_depth) and optical-flow covariance settings (R_flow).

Run standalone:
    python3 -m hornet_localization.noise_covariance
    python3 -m hornet_localization.noise_covariance --hornet-params path/to/hornet_params.yaml
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import math
from typing import Dict, Optional, Tuple
import numpy as np


@dataclass(frozen=True)
class ImuNoiseSpec:
    """Discrete IMU noise parameters at sampling rate rate_hz (e.g. ICM-42688-P @ 200 Hz)."""

    rate_hz: float = 200.0
    gyro_noise_std_radps: float = 2.48e-4
    gyro_bias_init_std_radps: float = 0.0
    gyro_bias_rw_std: float = 5.0e-5
    accel_noise_std_mps2: float = 3.48e-3
    accel_bias_init_std_mps2: float = 0.0
    accel_bias_rw_std: float = 1.0e-4
    gravity_mps2: float = 9.80


@dataclass(frozen=True)
class MagNoiseSpec:
    """Hornet field estimate for DAVE at 35.074823 N, 129.084798 E.

    Horizontal magnitude controls heading precision. Revisit on a world change.
    """
    rate_hz: float = 50.0
    noise_std_tesla: float = 4.0e-8
    field_world_tesla: Tuple[float, float, float] = (
        3.08651881e-5, -4.02563043e-6, 3.81382219e-5,
    )


@dataclass(frozen=True)
class DepthNoiseSpec:
    """Bar30 noise in Pa, converted once to metres."""
    rate_hz: float = 50.0
    pressure_noise_std_pa: float = 28.0
    pa_per_meter: float = 9806.38


@dataclass(frozen=True)
class OpticalFlowNoiseSpec:
    """Empirical corner-only optical-flow accuracy and nominal operating point."""

    empirical_vx_rms_mps: float = 0.0035        # measured stress-test corner-only raw flow RMS
    empirical_vy_rms_mps: float = 0.0017
    empirical_height_rms_m: float = 0.0048      # measured GridHeightEstimator RMS
    pixel_noise_px: float = 0.25                # subpixel LK corner noise
    mechanical_extrinsic_std_rad: float = 0.012  # physical camera-to-body mounting uncertainty
    safety_factor: float = 3.0                  # margin over nominal sim RMS for real-world/turns
    nominal_height_m: float = 1.0
    nominal_dt_s: float = 1.0 / 30.0
    nominal_focal_px: float = 552.47
    nominal_tracks: int = 12
    nominal_speed_mps: float = 0.30
    lever_arm_norm_m: float = 0.223             # ||[0.15, 0.0, -0.165]||


@dataclass(frozen=True)
class TuningMatrices:
    """Computed ESKF and optical-flow tuning parameters and numerical matrices."""

    # Continuous-time ESKF process-noise parameters (for ekf.yaml, 15-state)
    accel_noise_std: float
    gyro_noise_std: float
    gyro_bias_rw_std: float
    accel_bias_rw_std: float
    gyro_bias_init_std: float
    accel_bias_init_std: float

    # ESKF measurement noise parameters (for ekf.yaml)
    mag_yaw_noise_std: float
    depth_noise_std: float

    # Optical-flow covariance parameters (for optical_flow.yaml)
    pixel_noise_px: float
    velocity_noise_mps: float
    min_height_std_m: float
    extrinsic_angle_std_rad: float

    # Intermediate diagnostic quantities
    gyro_arw_cont: float
    accel_vrw_cont: float
    accel_bias_tilt_rad: float
    mag_dip_rad: float
    mag_yaw_white_rad: float
    mag_yaw_dip_rad: float
    depth_resolution_m: float

    # Explicit numerical matrices (15-state ESKF: [dp, dv, dtheta, dbg, dba])
    P0: np.ndarray            # 15x15 initial error-state covariance
    Q_imu_step: np.ndarray    # 15x15 discrete process noise over 1/rate_hz
    R_mag: np.ndarray         # 1x1 magnetometer yaw variance (rad^2)
    R_depth: np.ndarray       # 1x1 depth variance floor (m^2)
    R_flow_nominal: np.ndarray  # 2x2 nominal optical-flow velocity covariance (m^2/s^2)


def discrete_to_continuous_noise(discrete_std: float, rate_hz: float) -> float:
    """Convert per-sample discrete white noise std at rate_hz to continuous noise density."""
    if not (math.isfinite(discrete_std) and discrete_std >= 0 and math.isfinite(rate_hz) and rate_hz > 0):
        raise ValueError('discrete_std must be >= 0 and rate_hz must be > 0')
    return float(discrete_std) / math.sqrt(float(rate_hz))


def build_discrete_Q(
    dt: float,
    accel_noise_std: float,
    gyro_noise_std: float,
    gyro_bias_rw_std: float,
    accel_bias_rw_std: float = 1.0e-4,
) -> np.ndarray:
    """White acceleration p-v integral plus first-order gyro and bias driving noise."""
    if dt <= 0.0:
        raise ValueError('dt must be > 0')
    a_var = float(accel_noise_std) ** 2
    g_var = float(gyro_noise_std) ** 2
    bg_var = float(gyro_bias_rw_std) ** 2
    ba_var = float(accel_bias_rw_std) ** 2

    Q = np.zeros((15, 15), dtype=float)
    Q[0:3, 0:3] = np.eye(3) * (((dt ** 3) / 3.0) * a_var)
    Q[0:3, 3:6] = np.eye(3) * (0.5 * (dt * dt) * a_var)
    Q[3:6, 0:3] = Q[0:3, 3:6]
    Q[3:6, 3:6] = np.eye(3) * (dt * a_var)
    Q[6:9, 6:9] = np.eye(3) * (dt * g_var)
    Q[9:12, 9:12] = np.eye(3) * (dt * bg_var)
    Q[12:15, 12:15] = np.eye(3) * (dt * ba_var)
    return Q


def compute_tuning_matrices(
    imu: ImuNoiseSpec = ImuNoiseSpec(),
    mag: MagNoiseSpec = MagNoiseSpec(),
    depth: DepthNoiseSpec = DepthNoiseSpec(),
    flow: OpticalFlowNoiseSpec = OpticalFlowNoiseSpec(),
    nominal_orient_var_rad2: float = 1.0e-6,
) -> TuningMatrices:
    """Apply the original Hornet tuning margins to the sim sensor noise.

    The UI bandwidth is already accounted for by the simulated sample sigma.
    Model uncertainty remains even when simulated sensor noise is disabled.
    """
    for spec in (imu, mag, depth):
        if not math.isfinite(spec.rate_hz) or spec.rate_hz <= 0:
            raise ValueError('Invalid sensor rate')
    for sigma in (imu.gyro_bias_init_std_radps, imu.accel_bias_init_std_mps2,
                  imu.gyro_bias_rw_std, imu.accel_bias_rw_std,
                  mag.noise_std_tesla, depth.pressure_noise_std_pa):
        if not math.isfinite(sigma) or sigma < 0:
            raise ValueError('Invalid sensor standard deviation')
    gyro_arw = discrete_to_continuous_noise(imu.gyro_noise_std_radps, imu.rate_hz)
    accel_vrw = discrete_to_continuous_noise(imu.accel_noise_std_mps2, imu.rate_hz)
    # Preserve the original margins for vibration, turns and discretization.
    gyro_noise_std = round(max(0.005, 5.0 * gyro_arw), 4)
    accel_noise_std = round(max(0.05, 3.0 * accel_vrw), 3)
    gyro_bias_rw_std = imu.gyro_bias_rw_std
    accel_bias_rw_std = imu.accel_bias_rw_std
    # Apply the original launch-offset factors with a positive covariance
    # floor for calibrated sensors. The floor uses a one-second sample mean.
    gyro_bias_init_std = max(1.4 * imu.gyro_bias_init_std_radps, gyro_arw, 1e-8)
    accel_bias_init_std = max(1.28 * imu.accel_bias_init_std_mps2, accel_vrw, 1e-7)
    accel_bias_tilt_rad = imu.accel_bias_init_std_mps2 / imu.gravity_mps2

    bx, by, bz = mag.field_world_tesla
    bh = math.hypot(bx, by)
    if not math.isfinite(bh) or bh <= 1e-12 or not math.isfinite(bz):
        raise ValueError('Invalid magnetic field')
    mag_dip_rad = math.atan2(abs(bz), bh)
    mag_yaw_white_rad = mag.noise_std_tesla / bh
    # Keep the original heading margin for residual tilt coupled to unmodeled bias.
    mag_yaw_dip_rad = abs(bz) / bh * (0.35 * accel_bias_tilt_rad)
    mag_yaw_noise_std = round(max(0.015, 2.5 * math.hypot(mag_yaw_white_rad, mag_yaw_dip_rad)), 3)
    depth_res_m = depth.pressure_noise_std_pa / depth.pa_per_meter
    depth_noise_std = max(1e-6, depth_res_m)

    # Image noise and mechanical uncertainty remain independent of IMU calibration.
    pixel_noise_px = round(flow.pixel_noise_px, 2)
    emp_vel_rms = max(flow.empirical_vx_rms_mps, flow.empirical_vy_rms_mps)
    velocity_noise_mps = round(max(0.010, flow.safety_factor * emp_vel_rms * 1.15), 3)
    min_height_std_m = round(max(0.012, flow.safety_factor * flow.empirical_height_rms_m), 3)
    extrinsic_angle_std_rad = flow.mechanical_extrinsic_std_rad

    bg_init_var = gyro_bias_init_std ** 2
    ba_init_var = accel_bias_init_std ** 2
    P0 = np.diag([
        1e-4, 1e-4, 1e-2,                        # dp (0:3)
        1e-2, 1e-2, 1e-2,                        # dv (3:6)
        1e-2, 1e-2, 1e-2,                        # dtheta (6:9)
        bg_init_var, bg_init_var, bg_init_var,   # dbg (9:12)
        ba_init_var, ba_init_var, ba_init_var,   # dba (12:15)
    ])

    Q_imu_step = build_discrete_Q(
        1.0 / imu.rate_hz,
        accel_noise_std=accel_noise_std,
        gyro_noise_std=gyro_noise_std,
        gyro_bias_rw_std=gyro_bias_rw_std,
        accel_bias_rw_std=accel_bias_rw_std,
    )
    R_mag = np.array([[mag_yaw_noise_std ** 2]], dtype=float)
    R_depth = np.array([[depth_noise_std ** 2]], dtype=float)

    # Illustrative only. C++ uses each pair of heights, inliers and Jacobians.
    px_scale = (
        pixel_noise_px
        * (flow.nominal_height_m + flow.lever_arm_norm_m)
        / flow.nominal_focal_px
    )
    var_px = (2.0 * (px_scale ** 2) / flow.nominal_tracks) / (flow.nominal_dt_s ** 2)
    var_h = ((min_height_std_m / flow.nominal_height_m) * flow.nominal_speed_mps) ** 2
    var_ext = (0.5 * extrinsic_angle_std_rad * flow.nominal_speed_mps) ** 2
    var_ori = 2.0 * (flow.nominal_height_m ** 2) * nominal_orient_var_rad2 / (flow.nominal_dt_s ** 2)
    var_flow_diag = var_px + var_h + var_ext + var_ori + (velocity_noise_mps ** 2)
    R_flow_nominal = np.eye(2, dtype=float) * var_flow_diag

    return TuningMatrices(
        accel_noise_std=accel_noise_std,
        gyro_noise_std=gyro_noise_std,
        gyro_bias_rw_std=gyro_bias_rw_std,
        accel_bias_rw_std=accel_bias_rw_std,
        gyro_bias_init_std=gyro_bias_init_std,
        accel_bias_init_std=accel_bias_init_std,
        mag_yaw_noise_std=mag_yaw_noise_std,
        depth_noise_std=depth_noise_std,
        pixel_noise_px=pixel_noise_px,
        velocity_noise_mps=velocity_noise_mps,
        min_height_std_m=min_height_std_m,
        extrinsic_angle_std_rad=extrinsic_angle_std_rad,
        gyro_arw_cont=gyro_arw,
        accel_vrw_cont=accel_vrw,
        accel_bias_tilt_rad=accel_bias_tilt_rad,
        mag_dip_rad=mag_dip_rad,
        mag_yaw_white_rad=mag_yaw_white_rad,
        mag_yaw_dip_rad=mag_yaw_dip_rad,
        depth_resolution_m=depth_res_m,
        P0=P0,
        Q_imu_step=Q_imu_step,
        R_mag=R_mag,
        R_depth=R_depth,
        R_flow_nominal=R_flow_nominal,
    )


def specs_from_hornet_params(yaml_dict: Dict) -> Tuple[ImuNoiseSpec, MagNoiseSpec]:
    """Read independent sample deviations, including the simulation enable flags."""
    i, m = yaml_dict['imu'], yaml_dict['mag']
    enabled = i.get('noise_enabled', True)
    imu = ImuNoiseSpec(
        rate_hz=float(i['rate_hz']),
        gyro_noise_std_radps=float(i['gyro_noise_std']) if enabled else 0.,
        gyro_bias_init_std_radps=float(i['gyro_bias_std']) if enabled else 0.,
        accel_noise_std_mps2=float(i['accel_noise_std']) if enabled else 0.,
        accel_bias_init_std_mps2=float(i['accel_bias_std']) if enabled else 0.,
    )
    mag = MagNoiseSpec(
        rate_hz=float(m['rate_hz']),
        noise_std_tesla=float(m['noise_std']) * 1e-4 if m.get('noise_enabled', True) else 0.,
    )
    return imu, mag


def depth_from_hornet_params(yaml_dict: Dict) -> DepthNoiseSpec:
    d = yaml_dict['depth']
    return DepthNoiseSpec(
        rate_hz=float(d['rate_hz']),
        pressure_noise_std_pa=float(d['noise_std_kpa']) * 1000 if d['noise_enabled'] else 0.,
    )


def hornet_sim_overrides(params: Dict) -> Dict[str, float]:
    """Sensor-derived values before launch applies its startup-prior policy."""
    imu, mag = specs_from_hornet_params(params)
    depth = depth_from_hornet_params(params)
    m = compute_tuning_matrices(imu, mag, depth)
    keys = ('gyro_noise_std', 'accel_noise_std', 'gyro_bias_init_std',
            'accel_bias_init_std', 'gyro_bias_rw_std', 'accel_bias_rw_std',
            'mag_yaw_noise_std', 'depth_noise_std')
    return {**{k: float(getattr(m, k)) for k in keys},
            'gravity_mps2': imu.gravity_mps2, 'pressure_pa_per_meter': depth.pa_per_meter}


def hornet_launch_overrides(params: Dict) -> Dict[str, float]:
    """Keep the configured ESKF prior for each axis family with zero physical bias.

    A one-second sample-mean prior can prevent the moving-start yaw-bias
    variance gate from converging. Never change the gate or the simulated IMU.
    """
    values = hornet_sim_overrides(params)
    imu = params['imu']
    for sensor in ('gyro', 'accel'):
        if not imu.get('noise_enabled', True) or float(imu[f'{sensor}_bias_std']) <= 0.0:
            values.pop(f'{sensor}_bias_init_std')
    return values


def format_report(m: TuningMatrices, imu: ImuNoiseSpec) -> str:
    """Format a human-readable numerical summary of all computed matrices."""
    lines = [
        '=== Hornet ESKF & Optical-Flow Noise-to-Covariance Report ===',
        f'IMU continuous densities: ARW={m.gyro_arw_cont:.3e} rad/s/sqrt(Hz), '
        f'VRW={m.accel_vrw_cont:.3e} m/s^2/sqrt(Hz)',
        f'Accel bias tilt ({imu.accel_bias_init_std_mps2:.4g} m/s^2 / {imu.gravity_mps2:.2f}): '
        f'{m.accel_bias_tilt_rad:.4f} rad ({math.degrees(m.accel_bias_tilt_rad):.2f} deg)',
        f'Mag dip={math.degrees(m.mag_dip_rad):.2f} deg | '
        f'white={m.mag_yaw_white_rad:.4f} rad, dip*tilt={m.mag_yaw_dip_rad:.4f} rad '
        f'-> mag_yaw_noise_std={m.mag_yaw_noise_std:.7f} rad ({math.degrees(m.mag_yaw_noise_std):.2f} deg)',
        f'Depth Bar30 resolution={m.depth_resolution_m:.4f} m -> depth_noise_std={m.depth_noise_std:.7f} m',
        '',
        'Hornet sensor-derived tuning (15-state, BEFORE launch prior selection):',
        f'  accel_noise_std: {m.accel_noise_std}',
        f'  gyro_noise_std: {m.gyro_noise_std}',
        f'  gyro_bias_rw_std: {m.gyro_bias_rw_std:.1e}',
        f'  accel_bias_rw_std: {m.accel_bias_rw_std:.1e}',
        f'  gyro_bias_init_std: {m.gyro_bias_init_std}',
        f'  accel_bias_init_std: {m.accel_bias_init_std}',
        f'  mag_yaw_noise_std: {m.mag_yaw_noise_std}',
        f'  depth_noise_std: {m.depth_noise_std}',
        '',
        'optical_flow.yaml parameters:',
        f'  pixel_noise_px: {m.pixel_noise_px}',
        f'  velocity_noise_mps: {m.velocity_noise_mps}',
        f'  min_height_std_m: {m.min_height_std_m}',
        f'  extrinsic_angle_std_rad: {m.extrinsic_angle_std_rad}',
        '',
        f'diag(P0)           = {np.diag(m.P0).tolist()}',
        f'diag(Q(dt={1.0/imu.rate_hz:.4f}s)) = {[float(f"{x:.3e}") for x in np.diag(m.Q_imu_step)]}',
        f'R_mag              = {m.R_mag[0, 0]:.3e} rad^2',
        f'R_depth            = {m.R_depth[0, 0]:.3e} m^2',
        f'R_flow_nominal     = diag({m.R_flow_nominal[0, 0]:.3e}, {m.R_flow_nominal[1, 1]:.3e}) m^2/s^2 '
        f'(std={math.sqrt(m.R_flow_nominal[0, 0]):.4f} m/s)',
    ]
    return '\n'.join(lines)


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description='Convert sensor noise specs to ESKF/flow covariances.')
    parser.add_argument('--hornet-params', type=str, default=None, help='Path to hornet_params.yaml')
    args = parser.parse_args(argv)

    imu = ImuNoiseSpec()
    mag = MagNoiseSpec()
    depth = DepthNoiseSpec()
    if args.hornet_params:
        import yaml
        with open(args.hornet_params, 'r', encoding='utf-8') as f:
            params = yaml.safe_load(f)
            imu, mag = specs_from_hornet_params(params)
            depth = depth_from_hornet_params(params)

    matrices = compute_tuning_matrices(imu=imu, mag=mag, depth=depth)
    print(format_report(matrices, imu))
    if args.hornet_params:
        applied = hornet_launch_overrides(params)
        print('Hornet launch bias priors (an inherited value comes from ekf.yaml):')
        for name in ('gyro_bias_init_std', 'accel_bias_init_std'):
            print(f"  {name}: {applied.get(name, 'inherit ekf.yaml')}")


if __name__ == '__main__':
    main()
