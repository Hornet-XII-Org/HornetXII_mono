# Hornet localization ROS package

This package provides state estimation for Hornet XII in ROS 2 Jazzy. The
primary pipeline is a **12-state Quaternion Error-State Kalman Filter (ESKF)**
(`ekf_localization_node`) fusing 6-axis IMU measurements with bottom-camera
metric velocity and dynamic grid-based floor height from
[`optical_flow`](optical_flow/README.md).

> For an intuitive architecture overview, state/matrix reference, tuning guide,
> limitations, and Gazebo qualification/stress-test plots, see **[ESKF.md](hornet_localization/ESKF.md)**.
>
> The previous Madgwick + direct-acceleration-integration baseline and legacy
> stationary test instructions documented in [OLD_README.md](hornet_localization/archive/OLD_README.md)
> have been archived to `hornet_localization/archive/`.

## Credits

- **Hieu Vu:**
  - ESKF integration (`ekf_estimator.py`, `ekf_localization_node.py`,
    `config/ekf.yaml`, `launch/ekf_localization.launch.py`, `test/test_ekf_estimator.py`)
  - Dynamic pool-tile grid floor-height estimator
    (`optical_flow/include/optical_flow/grid_height_estimator.hpp` and its
    integration in `optical_flow/src/optical_flow_node.cpp`)
- **Lam Nguyen:**
  - Base `optical_flow` package (`optical_flow/src/optical_flow_node.cpp`,
    `metric_estimator.hpp`, `flow_tracker.hpp`, `bottom_calibration.hpp`)
- **Nix Koh:**
  - Original `hornet_localization` ROS package scaffold, `/localization/odometry`
    contract, dynamic `odom -> base_link` TF interface, and legacy
    `imu_localization_node.py`
- **Dao Quang Linh:**
  - Legacy baseline files archived under `hornet_localization/archive/`
    (`inertial_estimator.py`, `madgwick_baseline/`, `yaw_aligner_node.py`,
    `localization.launch.py`) and `sim_imu_adapter_node.py` (BlueROV2 Gazebo
    IMU axis converter)
- **Kian Mehta:**
  - Rigid-body IMU mounting & lever-arm compensation (`imu_mounting.py`,
    `test_imu_mounting.py`, `test_imu_mounting_callback.py`) and
    `use_bluerov_adapter` / `gravity_mps2` launch parameters

Avoid breaking shared ROS topic and TF contracts without coordinating first.

## Other P&L packages

- [`front_camera`](front_camera/README.md) (`hornet_front_camera`): front stereo calibration,
  rectification and the camera model shared with depth estimation. Includes the sim calibration.
- [`depth_estimation`](depth_estimation/README.md) (`hornet_depth`): stereo triangulation of
  matched left/right object centres into `/objects/<type>/position` in `map`. Moved from
  Hornet-XII-PL, by Hieu Vu.

## What Is Implemented & What It Corrects

- **Quaternion ESKF (`ekf_localization_node` / `QuaternionEkfEstimator`):**
  - **IMU + Optical Flow (default active mode):** corrects **Body/World
    horizontal velocity**, **roll and pitch attitude** (via gravity coupling
    during velocity updates), and **roll/pitch gyroscope biases** (`b_gx`,
    `b_gy`). Vertical `(p_z, v_z)` stays locked and unobservable yaw / `b_gz`
    are decoupled when no depth or magnetometer sensor is active.
  - **Magnetometer hook (`use_mag: true`):** corrects **yaw heading** and
    **yaw gyroscope bias** (`b_gz`) with magnetic-dip compensation.
  - **Depth sensor hook (`use_depth: true`):** unlocks vertical estimation and
    corrects **vertical position** (`p_z`) and **vertical velocity** (`v_z`).
- **Metric Optical Flow + Dynamic Grid Height ([`optical_flow`](optical_flow/README.md)):**
  - Corrects bottom-camera pixel tracks for **camera rotation** (SLERP on
    `/bottom/orientation`), **camera-to-body lever arm** (`r_bc`, `t_bc`),
    and **changing floor altitude** via pool-tile grid detection
    (`use_grid_height: true`), publishing `base_link` XY velocity on
    `/bottom/flow/odometry` and body height above floor on `/bottom/flow/height_m`.

## Interfaces

| Direction | Topic | Type | Notes |
| --- | --- | --- | --- |
| Input | `/sensors/imu` | `sensor_msgs/msg/Imu` | Body-frame accel & gyro (`base_link` axes; `sim_imu_adapter_node` converts Gazebo axes when `use_sim:=true`) |
| Input | `/bottom/flow/odometry` | `nav_msgs/msg/Odometry` | Body-frame XY velocity + covariance from `optical_flow_node` |
| Input | `/sensors/magnetic_field` | `sensor_msgs/msg/MagneticField` | Body magnetic field in tesla (`use_mag: true` by default in `config/ekf.yaml`) |
| Input | `/sensors/depth` | `sensor_msgs/msg/FluidPressure` | Sea pressure in Pa (`use_depth: true` by default; `use_sim:=true` selects `/model/hornet/depth` or `/model/bluerov2/depth`) |
| Internal | `/bottom/orientation` | `geometry_msgs/msg/PoseWithCovarianceStamped` | Published by `ekf_localization_node` to `optical_flow_node` for rotation compensation & grid projection |
| Output | `/localization/odometry` | `nav_msgs/msg/Odometry` | Filtered pose in `odom` and linear/angular velocity in `base_link` |

All calculations use acquisition timestamps from input message headers rather
than callback-completion time. The TF chain is `map -> odom -> base_link`, with
static identity `map -> odom` from launch and dynamic `odom -> base_link`
published by `ekf_localization_node`.

## Estimator Contract

`QuaternionEkfEstimator` in `hornet_localization/ekf_estimator.py` tracks nominal
`p(3), v(3), q_xyzw(4), bg(3)` and 12D error covariance `P`:

```python
ekf.predict_imu(timestamp_sec, accel_body_mps2, gyro_body_radps)
ekf.update_flow(timestamp_sec, vel_body_xy_mps, cov_body_2x2)
ekf.update_mag(timestamp_sec, mag_body)          # active when use_mag=True
ekf.update_depth(timestamp_sec, depth_down_m)    # active when hold_vertical_zero=False
vel_base = ekf.body_velocity()
```

*(Legacy baseline code from the deprecated Madgwick pipeline is archived in `archive/`.)*

## Build & Verification

From the `HornetXII_mono` root with ROS 2 Jazzy sourced:

```bash
source /opt/ros/jazzy/setup.bash
colcon build --packages-select hornet_localization optical_flow
source install/setup.bash
colcon test --packages-select hornet_localization optical_flow
colcon test-result --all
```

The automated test suites cover finite-difference Jacobian verification (`F`,
`H_flow`, `H_mag` with magnetic dip), tilt & gyro-bias recovery, vertical/yaw
observability decoupling, depth fusion, tilt-projected flow covariance gating,
invalid timestamps/NaNs, simulator IMU axis conversion, and `optical_flow`
metric/contract checks (14 suites/tests total: 10 in `hornet_localization` + 4 in
`optical_flow`).

## Run

Run ESKF localization and optical flow with `HornetXII_mono/install/setup.bash`
sourced in each terminal:

**Terminal 1 — ESKF localization (IMU + FluidPressure depth + magnetometer enabled by default):**
```bash
# Real hardware (uses /sensors/imu, /sensors/magnetic_field, /sensors/depth):
ros2 launch hornet_localization ekf_localization.launch.py

# Gazebo simulation — Hornet (uses imu_link TF, 50 Hz magnetometer, 60 Hz /model/hornet/depth):
ros2 launch hornet_localization ekf_localization.launch.py use_sim:=true

# Gazebo simulation — BlueROV2 (starts sim_imu_adapter_node + /model/bluerov2/depth; no mag):
ros2 launch hornet_localization ekf_localization.launch.py use_sim:=true robot:=bluerov2
```

**Terminal 2 — Optical flow + grid height (`optical_flow` package):**
```bash
# Real hardware:
ros2 launch optical_flow optical_flow.launch.py \
  calibration_file:=/absolute/path/to/bottom_camera.yaml

# Gazebo simulation (BlueROV2 downward camera on /model/bluerov2/camera/down):
ros2 run optical_flow optical_flow_node --ros-args \
  --params-file install/optical_flow/share/optical_flow/config/optical_flow.yaml \
  -p use_sim_time:=true \
  -p calibration_file:=$(ros2 pkg prefix optical_flow)/share/optical_flow/config/sim_bottom_camera.yaml \
  -r /bottom/image_rect:=/model/bluerov2/camera/down
```

**Terminal 3 (optional) — Open the optical-flow preview window:**
```bash
ros2 run rqt_image_view rqt_image_view /bottom/flow/image
```

*(Both `ekf_localization_node` (`odom_frame: odom`) and `optical_flow_node`
(`reference_frame: odom`) default to `odom`, so `/bottom/orientation` and
`/bottom/flow/odometry` connect directly with default configs.)*

Legacy baseline files (Madgwick config, `imu_localization_node.py`,
`inertial_estimator.py`, `yaw_aligner_node.py`, `localization.launch.py`, and
[OLD_README.md](hornet_localization/archive/OLD_README.md)) are archived under `hornet_localization/archive/`.

## Current Limitations & Integration Notes

- Without an external absolute position reference (e.g., USBL or surveyed
  landmarks), integrated horizontal `(x, y)` position still accumulates slow
  odometry drift over long trajectories.
- Magnetometer (`use_mag: true`) and `FluidPressure` depth (`use_depth: true`)
  are enabled by default in `config/ekf.yaml` (override with `use_mag:=false` or
  `use_depth:=false` if a sensor driver is offline or uncalibrated on hardware).
- Optical flow requires a measured rectified `calibration_file` (default
  `../optical_flow/config/bottom_camera.yaml` is a placeholder).
- IMU measurements are assumed aligned with `base_link` axes on real hardware.
