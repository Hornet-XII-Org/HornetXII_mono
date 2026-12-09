# Error-State Kalman Filter (ESKF)

This work builds on the ROS localization framework by **Nix Koh** and **Dao Quang Linh** and the base `optical_flow` package by **Lam Nguyen**; the **Error-State Kalman Filter (ESKF)** and dynamic grid floor-height integration were implemented by **Vũ Lê Đức Hiếu**.

---

## 1. Introduction

**ESKF** stands for **Error-State Kalman Filter** (`QuaternionEkfEstimator` in `hornet_localization/ekf_estimator.py`).

A standard Extended Kalman Filter adds corrections directly onto its full state vector, which breaks the unit-length property of 3D orientation quaternions and creates degenerate covariances. The ESKF avoids this by splitting estimation into two layers:
- A **nominal state** that smoothly tracks position, velocity, 3D orientation (as a unit quaternion), and gyroscope bias in real physical space.
- A tiny, zero-mean **error state** that only tracks small leftover corrections and uncertainties around that nominal state.

### Inputs and Outputs

- **Inputs:**
  - **6-axis IMU (`/sensors/imu`):** body-frame linear acceleration (including gravity) and angular velocity at high rate (~100 Hz).
  - **Bottom-camera metric optical flow (`/bottom/flow/odometry`):** body-frame horizontal velocity `(vx, vy)` and measurement covariance from `optical_flow_node`.
  - **Optional magnetometer (`/sensors/magnetic_field`):** body-frame magnetic field vector (enabled with `use_mag: true`).
  - **Optional pressure depth (`/sensors/depth` or `/model/hornet/depth`):** sea pressure in Pa (`sensor_msgs/msg/FluidPressure`, enabled with `use_depth: true`).
- **Outputs:**
  - **`/localization/odometry` (`nav_msgs/Odometry`):** estimated pose in `odom`, `base_link` linear/angular velocity, and pose/velocity covariances.
  - **Dynamic TF (`odom -> base_link`):** updated vehicle transform.
  - **`/bottom/orientation` (`PoseWithCovarianceStamped`):** current attitude estimate and covariance sent back to `optical_flow_node` so it can cancel camera rotation and measure floor height.

### Two-Stage Cycle

1. **Prediction stage (`predict_imu`, runs on every IMU sample):**
   - Subtracts the current learned gyroscope bias from the raw gyro rate, rotates the vehicle orientation forward, removes gravity from world-frame acceleration, and steps nominal position and velocity across the elapsed time `dt`.
   - Advances the error covariance `P` forward using `F` and adds IMU process uncertainty `Q` (because IMU noise accumulates between camera frames, uncertainty grows slowly until the next measurement arrives).

2. **Measurement stage (`update_flow`, `update_mag`, `update_depth`, runs when a sensor arrives):**
   - Compares what the sensor actually measured (`z`) against what the current nominal state expected (`r`), weights sensor noise (`R_meas`) against current filter uncertainty (`P`) using the Kalman gain `K`, and computes a small correction vector `dx`.
   - Folds `dx` into the nominal state (simple addition for position, velocity, and gyro bias; small 3D rotation composition for orientation so the quaternion stays unit-length), shrinks `P`, and resets the expected error back to zero.

### States & Matrices Used

| Symbol | Size | Meaning |
| --- | --- | --- |
| $\mathbf{x} = (\mathbf{p}, \mathbf{v}, \mathbf{q}, \mathbf{b}_g)$ | 13 scalars | **Nominal state:** 3D world position (`p`), 3D world velocity (`v`), 4-number unit quaternion (`q`), and 3-axis body gyro bias (`b_g`) |
| $\delta\mathbf{x} = [\delta\mathbf{p}^T, \delta\mathbf{v}^T, \delta\theta^T, \delta\mathbf{b}_g^T]^T$ | `12 × 1` | **Error state:** small corrections for position, velocity, 3D attitude tilt vector, and gyro bias |
| $P$ | `12 × 12` | **Error-state covariance matrix:** uncertainty of every error component and how errors correlate with one another |
| $F$ | `12 × 12` | **Error-state transition matrix:** propagates uncertainty over time step `dt`, linking attitude error to velocity via gravity and gyro bias to attitude |
| $Q$ | `12 × 12` | **Process noise covariance:** IMU accelerometer noise, gyro noise, and gyro-bias drift uncertainty injected over `dt` |
| $\mathbf{z},\; \mathbf{r}$ | `m × 1` | **Measurement & innovation:** incoming reading (`z`) and prediction error (`r = actual - predicted`), where `m = 2` for flow and `1` for mag/depth |
| $H$ | `m × 12` | **Error-state measurement Jacobian:** sensitivity matrix mapping small changes in each of the 12 error states to the sensor reading |
| $R_{\mathrm{meas}}$ | `m × m` | **Measurement noise covariance:** expected noise/uncertainty of the incoming sensor measurement |
| $S$ | `m × m` | **Innovation covariance:** combined prediction uncertainty and measurement noise for the incoming sensor |
| $K$ | `12 × m` | **Kalman gain:** optimal blending matrix deciding how much each measurement residual corrects each state |

### What Is Corrected by What (and What Is Used)

- **6-axis IMU (`a_m`, `w_m`):** drives fast prediction between camera updates. The full 3D accelerometer vector (including `a_z`, which reads ~`+9.81 m/s²` at rest) is always used — gravity acts as an implicit vertical reference that links any pitch or roll error to fake horizontal acceleration.
- **Optical flow (`/bottom/flow/odometry`):**
  - Directly corrects **Body/World horizontal velocity** `(v_x, v_y)`.
  - Indirectly corrects **roll and pitch** (because if the filter tilts slightly, the IMU predicts gravity-induced acceleration that optical flow contradicts, so the filter tilts itself back toward level).
  - Indirectly corrects **roll and pitch gyroscope biases** `(b_gx, b_gy)` over a few seconds of updates.
- **Grid height estimator (inside `optical_flow_node`):** detects pool tile intersections to track changing floor height dynamically, keeping optical flow velocity scale and `R_meas` accurate over sloped floors or depth changes.
- **Magnetometer (`/sensors/magnetic_field`, when `use_mag: true`):** corrects **yaw heading** and **yaw gyro bias** `b_gz`, locking heading relative to startup yaw `0`.
- **Pressure depth (`/sensors/depth`, when `use_depth: true`):** unlocks vertical state estimation and corrects **vertical position** `p_z` and **vertical velocity** `v_z`.
- **Intentional decoupling when sensors are disabled:** when `hold_vertical_zero: true` (no depth sensor), `p_z` and `v_z` are clamped and decoupled in `P` so vertical accelerometer drift cannot corrupt horizontal flow updates; when `use_mag: false`, yaw and `b_gz` are similarly decoupled so unbounded yaw uncertainty cannot twist flow covariances.

---

## 2. What Can Be Tuned & How to Tune

All ESKF parameters live in [`config/ekf.yaml`](config/ekf.yaml), and optical-flow noise floors live in [`../optical_flow/config/optical_flow.yaml`](../optical_flow/config/optical_flow.yaml). Intuitively, tuning balances **trust in the IMU (`Q`)** against **trust in the camera/compass/depth measurements (`R_meas`)**.

### Tunable Parameters

| File | Parameter | Default | Role & Tuning Effect |
| --- | --- | --- | --- |
| `ekf.yaml` | `accel_noise_std` | `0.25` | IMU velocity process noise (`Q`). **Higher** = reacts faster to quick speed changes, passes slightly more flow noise; **lower** = smoother velocity, slower response during sudden thrust |
| `ekf.yaml` | `gyro_noise_std` | `0.015` | Attitude process noise (`Q`). Controls how quickly roll/pitch (and yaw if `use_mag`) uncertainty grows and how strongly measurements pull orientation |
| `ekf.yaml` | `gyro_bias_rw_std` | `1.0e-4` | Gyro bias adaptation speed. **Higher** = tracks temperature/bias drift faster; **lower** = steadier attitude when stationary |
| `ekf.yaml` | `use_mag` | `true` | Enables `/sensors/magnetic_field` fusion (auto-disabled for `robot:=bluerov2` in sim) |
| `ekf.yaml` | `mag_yaw_noise_std` | `0.08` | Compass trust (`~4.6°` default). **Raise** (`0.15–0.25`) if thruster currents pull magnetometer readings; **lower** (`0.04–0.06`) if compass is very clean |
| `ekf.yaml` | `use_depth` | `true` | Enables `FluidPressure` depth fusion (`depth_topic`, Pa -> positive-down m); automatically unlocks `p_z` and `v_z` |
| `ekf.yaml` | `depth_noise_std` | `0.05` | Minimum depth noise floor (m); message variance is used if larger |
| `ekf.yaml` | `depth_relative_to_start` | `true` | `true`: sets startup depth as `p_z = 0`; `false`: uses `p_z = -depth` below water surface |
| `ekf.yaml` | `surface_pressure_pa` | `101325.0` | Water-surface atmospheric reference pressure in Pa |
| `ekf.yaml` | `pressure_pa_per_meter` | `9806.38` | Hydrostatic pressure gradient in Pa/m (`rho * g`) |
| `ekf.yaml` | `hold_vertical_zero` | `false` | Clamps `p_z = v_z = 0` when set `true` and `use_depth: false` |
| `ekf.yaml` | `max_flow_var` | `25.0` | Safety gate rejecting badly degraded horizontal optical flow messages |
| `optical_flow.yaml` | `velocity_noise_mps` | `0.03` | Minimum optical-flow velocity noise floor. Raise on murky/sparse real pool bottoms to keep EKF smooth |
| `optical_flow.yaml` | `min_height_std_m` | `0.06` | Minimum floor-height uncertainty propagated into optical-flow covariance |

### Practical Tuning Workflow

1. **Measure bench IMU noise first:** record ~60 s of stationary `/sensors/imu` data, take the raw std of acceleration and angular rate, and set `accel_noise_std` and `gyro_noise_std` to roughly **1.5×–3×** those numbers (to cover thruster vibration and water drag).
2. **Balance smoothness vs. acceleration lag:** command stop-start maneuvers while comparing `/localization/odometry` velocity against raw `/bottom/flow/odometry`.
   - *Too sluggish during thrust changes?* Raise `accel_noise_std` (e.g., `0.25 → 0.40`) or lower `velocity_noise_mps` (`0.03 → 0.02`).
   - *Too jittery during smooth cruising?* Lower `accel_noise_std` (`0.25 → 0.15`) or raise `velocity_noise_mps` (`0.03 → 0.05`) / `min_height_std_m`.
3. **Check grid height over pool slopes:** verify `/bottom/flow/height_m` changes smoothly as the vehicle dives or crosses shallow-to-deep pool floors.
4. **Calibrate before enabling optional sensors:** only flip `use_mag: true` after calibrating magnetometer hard/soft-iron offsets in the AUV frame (and keep `use_mag: false` in steel/rebar indoor pools with strong magnetic anomalies).

---

## 3. Limitations

- **Slow long-term XY position drift:** because optical flow measures velocity (not absolute pool coordinates), integrating velocity into position `(p_x, p_y)` still drifts gradually over long runs unless an external position reference (USBL or mapped landmarks) is added.
- **Unbounded yaw without magnetometer:** when `use_mag: false`, yaw relies purely on integrated gyro rate and accumulates slow heading drift (`b_gz` cannot be observed by gravity or optical flow).
- **Vertical projection assumption without depth (`hold_vertical_zero: true`):** holding `v_z = 0` works cleanly for level-trim AUV motion (`pitch < ~2°`), but steep nose-down dives with fast vertical motion need `use_depth: true` enabled so `p_z` and `v_z` are tracked.
- **IMU frame & camera calibration dependence:** `/sensors/imu` is assumed aligned with `base_link` (`sim_imu_adapter_node` handles the upside-down Gazebo BlueROV2 IMU), and optical flow requires an accurately calibrated `bottom_camera.yaml` plus visible textured floor features.
- **No accelerometer or optical-flow bias estimation:** accelerometer bias is absorbed into `accel_noise_std` (unobservable from tilt during flat-trim cruising), and optical-flow bias cannot be corrected without an independent velocity or position sensor.

---

## 4. Tests

All tests below were run live in the Gazebo SAUVC pool world (`BlueROV2`, `use_mag: false`, dynamic tile-grid floor height enabled) with **ground-truth `/model/bluerov2/odometry` recorded solely for evaluation**.

### Latest Qualification Test (`SAUVC` Qualification Course, Sloped Floor)

The vehicle runs `DIVE -> ALIGN -> APPROACH -> CROSS_OUT -> U_TURN -> CROSS_BACK -> COMPLETE` across the sloped SAUVC shallow-to-deep pool (`0.821 m` to `1.166 m` floor clearance, `13.27 m` path over `97.61 s`).

![Qualification Velocity Evaluation](docs/qualification_velocity.png)

![Qualification Orientation Evaluation](docs/qualification_orientation.png)

- **Dynamic floor-height RMSE (`GridHeightEstimator`):** **`0.0048 m`** (`MAE 0.0041 m`) across the sloped floor.
- **Forward velocity `vx` RMSE:** **`0.0084 m/s`** across all moving phases (`0.0051 m/s` on `CROSS_OUT`, `0.0070 m/s` on `CROSS_BACK`), vs. `0.0174 m/s` on raw dynamic-height optical flow.
- **Lateral velocity `vy` & speed RMSE:** **`0.0027 m/s`** lateral RMSE (`0.0055 m/s` RMSE / `0.0131 m/s` peak error during `U_TURN`) and **`0.0083 m/s`** horizontal speed RMSE.
- **3D Orientation accuracy:** **`0.05°` mean geodesic error** (`0.52°` max) through the 180° `U_TURN`.
- **Covariance sanitization through turns:** Rotating the optical-flow covariance into World frame before gating (`sanitize_flow_covariance()`) and bounding `/bottom/orientation` attitude variance kept both `vx` and `vy` smooth through the 180° `U_TURN` with no dropped flow updates or velocity spikes.

### Stress Test (`145.4 s` Multi-Maneuver Benchmark, `29.40 m` Path)

A sustained 10-phase stress test combining stationary diving/climbing (`-0.089 m` to `-0.977 m` depth), brisk accelerations/decelerations (`0 -> 0.40 m/s`), sweeping turns, and two in-place rotations (`0° -> -60° -> +10° -> +145° -> +185°`), run **after** the tilt-projected flow covariance fix (`max |roll| = 0.082°`, `max |pitch| = 0.434°`):

![Stress Test Forward Velocity vx](docs/stress_test_vx.png)

![Stress Test Lateral Velocity vy](docs/stress_test_vy.png)

![Stress Test 2D Trajectory Comparison](docs/stress_test_trajectory_xy.png)

| Metric | Measured Result |
| --- | --- |
| **Duration / Path Length** | `145.38 s` / `29.404 m` (`2,908` samples) |
| **Dynamic Floor-Height RMSE** | **`0.0055 m`** (`5.5 mm`) |
| **ESKF Forward `vx` (RMSE / MAE / bias)** | **`0.0067`** / `0.0037` / `-0.0006 m/s` *(raw optical flow RMSE: `0.0087 m/s`)* |
| **ESKF Lateral `vy` (RMSE / MAE / bias)** | **`0.0021`** / `0.0013` / `-0.0003 m/s` *(raw optical flow RMSE: `0.0046 m/s`)* |
| **Integrated 2D XY Trajectory Error** | **`0.0499 m` RMSE**, **`0.0501 m`** final endpoint error (**`0.17%`** of path) |
