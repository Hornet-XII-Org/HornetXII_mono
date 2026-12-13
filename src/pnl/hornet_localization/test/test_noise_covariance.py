"""Unit tests for the noise-to-covariance conversion algorithm."""

import math
from pathlib import Path
import yaml
from hornet_localization.ekf_estimator import QuaternionEkfEstimator
import numpy as np
import pytest

from hornet_localization.noise_covariance import (
    DepthNoiseSpec,
    ImuNoiseSpec,
    MagNoiseSpec,
    OpticalFlowNoiseSpec,
    build_discrete_Q,
    compute_tuning_matrices,
    discrete_to_continuous_noise,
    specs_from_hornet_params,
    depth_from_hornet_params,
    hornet_sim_overrides,
    hornet_launch_overrides,
)


def test_discrete_to_continuous_matches_independent_sim_samples():
    """The filtered sample RMS is already present in the simulation parameters."""
    arw = discrete_to_continuous_noise(2.48e-4, 200.0)
    vrw = discrete_to_continuous_noise(3.48e-3, 200.0)
    assert arw == pytest.approx(1.7536248e-5, rel=1e-2)
    assert vrw == pytest.approx(2.4607316e-4, rel=1e-2)


def test_discrete_Q_is_symmetric_psd_and_matches_closed_form():
    """Verify 15x15 build_discrete_Q structure, symmetry, and positive semi-definiteness."""
    dt = 0.005
    Q = build_discrete_Q(
        dt, accel_noise_std=0.05, gyro_noise_std=0.005,
        gyro_bias_rw_std=5e-5, accel_bias_rw_std=1e-4,
    )
    assert Q.shape == (15, 15)
    np.testing.assert_allclose(Q, Q.T, atol=1e-15)
    eigvals = np.linalg.eigvalsh(Q)
    assert np.all(eigvals >= -1e-15)
    assert Q[3, 3] == pytest.approx(dt * (0.05 ** 2))
    assert Q[0, 3] == pytest.approx(0.5 * (dt ** 2) * (0.05 ** 2))
    assert Q[6, 6] == pytest.approx(dt * (0.005 ** 2))
    assert Q[9, 9] == pytest.approx(dt * (5e-5 ** 2))
    assert Q[12, 12] == pytest.approx(dt * (1e-4 ** 2))


def test_compute_tuning_matrices_reflects_15state_accel_bias_and_corner_flow():
    """Verify 15-state Hornet matrices capture b_a initialization, dip, and tight flow."""
    m = compute_tuning_matrices(
        imu=ImuNoiseSpec(),
        mag=MagNoiseSpec(),
        depth=DepthNoiseSpec(),
        flow=OpticalFlowNoiseSpec(),
    )
    assert m.P0.shape == (15, 15)
    assert m.Q_imu_step.shape == (15, 15)
    assert m.accel_noise_std == 0.05
    assert m.gyro_noise_std == 0.005
    assert m.gyro_bias_rw_std == 5.0e-5
    assert m.accel_bias_rw_std == 1.0e-4
    assert m.mag_yaw_noise_std == 0.015
    assert m.mag_yaw_white_rad == pytest.approx(4e-8 / math.hypot(3.08651881e-5, -4.02563043e-6))
    assert math.degrees(m.mag_dip_rad) == pytest.approx(50.78, abs=.01)
    assert m.depth_noise_std == pytest.approx(28. / 9806.38)
    assert m.pixel_noise_px == pytest.approx(0.25)
    assert m.velocity_noise_mps == pytest.approx(0.012, abs=0.002)
    assert m.min_height_std_m == pytest.approx(0.014, abs=0.002)
    assert m.extrinsic_angle_std_rad == pytest.approx(0.012, abs=0.002)
    assert m.P0[9, 9] == pytest.approx(.000248**2 / 200.)
    assert m.P0[12, 12] == pytest.approx(.00348**2 / 200.)
    assert np.all(np.linalg.eigvalsh(m.P0) > 0.0)
    assert np.all(np.linalg.eigvalsh(m.R_flow_nominal) > 0.0)


def test_specs_from_hornet_params_converts_gauss_to_tesla():
    """Verify hornet_params.yaml parser converts Gazebo gauss mag noise to SI tesla."""
    sample = {
        'imu': {
            'rate_hz': 200.0,
            'gyro_noise_std': 6.91e-4,
            'gyro_bias_std': 8.73e-3,
            'accel_noise_std': 9.71e-3,
            'accel_bias_std': 0.196,
        },
        'mag': {
            'rate_hz': 50.0,
            'noise_std': 1.0e-3,
        },
    }
    imu, mag = specs_from_hornet_params(sample)
    assert imu.rate_hz == 200.0
    assert imu.accel_bias_init_std_mps2 == pytest.approx(0.196)
    assert mag.noise_std_tesla == pytest.approx(1.0e-7)
    assert math.isfinite(compute_tuning_matrices(imu=imu, mag=mag).mag_yaw_noise_std)


def test_tuning_uses_original_margins_when_sensor_noise_exceeds_floors():
    imu = ImuNoiseSpec(
        rate_hz=100.0, accel_noise_std_mps2=0.2, gyro_noise_std_radps=0.02,
        accel_bias_init_std_mps2=0.2, gyro_bias_init_std_radps=0.01,
    )
    mag = MagNoiseSpec(noise_std_tesla=4e-7, field_world_tesla=(4e-5, 0., 4e-5))
    m = compute_tuning_matrices(imu=imu, mag=mag)
    assert m.accel_noise_std == pytest.approx(0.06)
    assert m.gyro_noise_std == pytest.approx(0.01)
    assert m.accel_bias_init_std == pytest.approx(0.256)
    assert m.gyro_bias_init_std == pytest.approx(0.014)
    assert m.mag_yaw_noise_std == 0.031


def reference_sensor_settings():
    # Minimal standalone sensor fixture. No dependency on a sibling checkout,
    # installed simulator, current local calibration, or generated URDF.
    return {
        'imu': dict(rate_hz=200., noise_enabled=True, gyro_noise_std=2.48e-4,
                    accel_noise_std=3.48e-3, gyro_bias_std=0., accel_bias_std=0.),
        'mag': dict(rate_hz=50., noise_enabled=True, noise_std=.0004),
        'depth': dict(rate_hz=50., noise_enabled=True, noise_std_kpa=.028),
    }


def test_sensor_derived_settings_match_actual_covariances():
    params = reference_sensor_settings()
    i, m = specs_from_hornet_params(params)
    d = depth_from_hornet_params(params)
    assert (i.rate_hz, m.rate_hz, d.rate_hz) == (200., 50., 50.)
    assert d.pressure_noise_std_pa == 28.
    assert m.noise_std_tesla == pytest.approx(4e-8)
    assert i == ImuNoiseSpec()
    assert d == DepthNoiseSpec()
    tuning = compute_tuning_matrices(i, m, d)
    overrides = hornet_sim_overrides(params)
    assert overrides.pop('pressure_pa_per_meter') == d.pa_per_meter
    ekf = QuaternionEkfEstimator(**overrides, use_mag=True, hold_vertical_zero=False)
    np.testing.assert_allclose(ekf.P, tuning.P0, atol=1e-18)
    assert ekf._mag_yaw_var == pytest.approx(tuning.R_mag.item())
    assert ekf._depth_var == pytest.approx(tuning.R_depth.item())
    ekf.P.fill(0.)
    for t in [0., .005]:
        ekf.predict_imu(t, (0., 0., 9.8), (0., 0., 0.))
    np.testing.assert_allclose(ekf.P, tuning.Q_imu_step, atol=1e-18)
    for sensor in ('imu', 'mag', 'depth'):
        params[sensor]['noise_enabled'] = False
    quiet = hornet_sim_overrides(params)
    assert quiet['accel_noise_std'] == 0.05
    assert quiet['gyro_noise_std'] == 0.005
    assert 0 < quiet['depth_noise_std'] < 1e-5
    assert quiet['mag_yaw_noise_std'] == 0.015


@pytest.mark.parametrize('gyro,accel,enabled', [
    (0., 0., True), (.00873, .196, True), (0., .196, True),
    (.00873, 0., True), (.00873, .196, False),
])
def test_launch_retains_yaml_priors_only_for_calibrated_sensors(gyro, accel, enabled):
    params = reference_sensor_settings()
    params['imu'].update(gyro_bias_std=gyro, accel_bias_std=accel, noise_enabled=enabled)
    config = Path(__file__).resolve().parents[1] / 'config/ekf.yaml'
    defaults = yaml.safe_load(config.read_text())['ekf_localization_node']['ros__parameters']
    derived = hornet_sim_overrides(params)
    overrides = hornet_launch_overrides(params)
    for name, sigma in [('gyro_bias_init_std', gyro), ('accel_bias_init_std', accel)]:
        if enabled and sigma:
            assert overrides[name] == derived[name]
        else:
            assert name not in overrides
            assert defaults[name] > derived[name] > 0.
    assert overrides['mag_yaw_noise_std'] == derived['mag_yaw_noise_std']
    assert overrides['gyro_noise_std'] == derived['gyro_noise_std']
    assert overrides['accel_noise_std'] == derived['accel_noise_std']
