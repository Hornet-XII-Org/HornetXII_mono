# Error-State Kalman Filter (ESKF)

This work builds on the ROS localization framework by **Nix Koh** and **Dao Quang Linh** and the base `optical_flow` package by **Lam Nguyen**; the **Error-State Kalman Filter (ESKF)** and dynamic grid floor-height integration were implemented by **Vũ Lê Đức Hiếu**.

---

## 1. Introduction

**ESKF** stands for **Error-State Kalman Filter** (`QuaternionEkfEstimator` in `hornet_localization/ekf_estimator.py`).

A standard Extended Kalman Filter adds corrections directly onto its full state vector, which breaks the unit-length property of 3D orientation quaternions and creates degenerate covariances. The ESKF avoids this by splitting estimation into two layers:
- A **nominal state** that smoothly tracks position, velocity, 3D orientation (as a unit quaternion), and gyroscope and accelerometer biases in body axes.
- A tiny, zero-mean **error state** that only tracks small leftover corrections and uncertainties around that nominal state.

### Inputs and Outputs

- **Inputs:**
  - **6-axis IMU (`/sensors/imu`):** body-frame linear acceleration (including gravity) and angular velocity at high rate (200 Hz on Hornet in Gazebo).
  - **Bottom-camera metric optical flow (`/bottom/flow/odometry`):** body-frame horizontal velocity `(vx, vy)` and measurement covariance from `optical_flow_node`.
  - **Optional magnetometer (`/sensors/magnetic_field`):** body-frame magnetic field vector (enabled with `use_mag: true`).
  - **Optional pressure depth (`/sensors/depth` or `/model/hornet/depth`):** sea pressure in Pa (`sensor_msgs/msg/FluidPressure`, enabled with `use_depth: true`).
- **Outputs:**
  - **`/localization/odometry` (`nav_msgs/Odometry`):** estimated pose in `odom`, `base_link` linear/angular velocity, and pose/velocity covariances.
  - **Dynamic TF (`odom -> base_link`):** updated vehicle transform.
  - **`/bottom/orientation` (`PoseWithCovarianceStamped`):** gyro-propagated attitude with rate-limited corrections and full world-axis covariance sent back to `optical_flow_node` so it can cancel camera rotation and measure floor height.
  - **`/localization/imu_bias` (`geometry_msgs/TwistStamped`):** estimated IMU biases (`angular` = gyro bias $b_g$, `linear` = accelerometer bias $b_a$).
  - **`/localization/ready` (`std_msgs/Bool`):** startup readiness flag published when `moving_start` and `use_mag` are enabled.

### Timing and startup

`FusionHistory` retains IMU checkpoints for 0.25 s by default. The next IMU
callback restores the checkpoint before any late aiding measurement, splits
IMU intervals at measurement timestamps using linear interpolation, and replays to the present.
Propagation averages the two gyro readings and rotates each endpoint's
specific force with its own attitude before averaging in world axes. Equal
timestamps use IMU, depth, flow, then magnetometer order. Duplicate, stale
and excessively future measurements are discarded. A rewind of the ROS
clock or an IMU gap over 0.5 s restarts the estimate and its relative origins.
Odometry, TF and bias use the complete posterior. Camera feedback integrates
the corrected gyro and admits at most 0.01 rad/s of posterior correction to
avoid interpreting a delayed injection as rotation between images.

### Moving start and the navigation gate

With `moving_start: true` and `use_mag: true`, odometry is **provisional**
until `/localization/ready` (`std_msgs/Bool`) becomes true. Start the flow
and ESKF nodes before unpausing Gazebo. The ESKF propagates using all three
gyro axes immediately, even during motion. It does not assume a quiet start.

- `FusionHistory` keeps up to 10 s during collection. The startup worker
  copies only the immutable prefix strictly older than the 250 ms replay
  horizon. It requires ≥3 s of magnetic coverage and at least six distinct
  accepted flow stamps spanning ≥1 s in that prefix (`startup_flow_streak`,
  `startup_flow_span_sec`). A reset or a gap over 250 ms interrupts the run.
  Live-tail measurements cannot supply the missing prefix.
- `MovingStart` uses a pilot pass and a backward tilt smoother to screen
  magnetic samples. The second pass starts from the same propagated prior,
  not the pilot posterior, using smoothed-attitude linearization and the
  relative magnetic reference update (`magnetic=True`) with the 16th error
  coordinate rather than another body angle. `reference_cov[:15]`
  holds its state cross-covariances and `reference_cov[15]` its variance.
  These augment the 15×15 marginal `P` below into a joint 16×16 covariance.
- The worker rechecks accepted flow in the actual fit. The IMU thread
  replays the remaining tail on a private candidate and commits only if
  both posteriors are finite with positive definite joint covariance,
  roll/pitch/yaw standard deviations ≤3°, yaw-bias variance below half
  its initial prior, valid magnetic lock (age ≤0.5 s), fresh continuous
  flow (age ≤0.25 s) and fresh depth when required. Stale epochs and
  resets invalidate pending fits. Catch-up never republishes old stamps.
- Trimming retains the propagated prior, including the original heading
  anchor. The log reports `trimmed` and `position_degraded`. Exceeding
  0.25 m² on either horizontal axis before first flow latches degradation
  for that epoch. A returning velocity cannot reconstruct blind travel:
  the node stays provisional. Restore flow and explicitly restart at a
  known origin. A failed fit alone does not reset the origin.
- A ready message indicates successful initialization, not a continuous
  health guarantee. Continue monitoring sensor and odometry freshness.
  The startup gate is absent if magnetic fusion or moving start is disabled.

Apply `mag_calibration` to the measured field minus `mag_offset_t` in
sensor axes before transforming it to the body. Magnetic norm, horizontal
field, dip and innovation checks guard subsequent corrections. A local
anomaly or a slowly changing field can still bias heading.

### Camera feedback and incremental covariance

`camera_attitude` integrates bias-corrected angular rate immediately but
slews posterior corrections at `camera_correction_radps` (0.01 rad/s).
With `R` mapping body to world, the published 3×3 block is
`R Pθθ Rᵀ + lag lagᵀ`, where `lag` is the world-axis rotation error from
posterior to camera attitude. There is no diagonal variance cap.

For `joint_attitude: true`, flow interpolates the initial world-axis
covariance `P₀` and checks every bracket. For an image pair separated by
Δt, the common error is shared and only the relative increment grows:
`Qinc = [σg² Δt + (σbg² + rc²) Δt²] I`. The joint blocks are `P₀`,
`P₀ + Qinc` and cross-covariance `P₀`. A correction jump in a later ESKF
marginal is not physical rotation. With mean-displacement Jacobians on
fixed inliers, propagation gives `(G₀+G₁) P₀ (G₀+G₁)ᵀ + G₁ Qinc G₁ᵀ`.
The reported velocity still uses the robust median. This model concerns
two camera instants, not independence of the camera and ESKF errors.

After the correction, the right-multiplicative quaternion injection changes
the tangent frame. With injected rotation vector δθ, the covariance reset is
`P = G P_Joseph Gᵀ`. G is identity except for the attitude block
`G[6:9,6:9] = J_r(δθ)`, the SO(3) right Jacobian. This transforms the
attitude cross-covariances as well as the attitude variance.

### Two-Stage Cycle

1. **Prediction stage (`predict_imu`, runs on every IMU sample):**
   - Subtracts the current learned gyroscope bias from the raw gyro rate, rotates the vehicle orientation forward, removes gravity from world-frame acceleration, and steps nominal position and velocity across the elapsed time `dt`.
   - Advances the error covariance `P` forward using `F` and adds IMU process uncertainty `Q` (because IMU noise accumulates between camera frames, uncertainty grows slowly until the next measurement arrives).

2. **Measurement stage (`update_flow`, `update_mag`, `update_depth`, in acquisition order at the next IMU callback):**
   - Compares what the sensor actually measured (`z`) against what the current nominal state expected (`r`), weights sensor noise (`R_meas`) against current filter uncertainty (`P`) using the Kalman gain `K`, and computes a small correction vector `dx`.
   - Folds `dx` into the nominal state (simple addition for position, velocity, and gyro bias; small 3D rotation composition for orientation so the quaternion stays unit-length), shrinks `P`, and resets the expected error back to zero.

### States & Matrices Used

| Symbol | Size | Meaning |
| --- | --- | --- |
| $\mathbf{x} = (\mathbf{p}, \mathbf{v}, \mathbf{q}, \mathbf{b}_g, \mathbf{b}_a)$ | 16 scalars | **Nominal state:** 3D world position (`p`), 3D world velocity (`v`), 4-number unit quaternion (`q`), and body gyro and accelerometer biases |
| $\delta\mathbf{x} = [\delta\mathbf{p}^T, \delta\mathbf{v}^T, \delta\theta^T, \delta\mathbf{b}_g^T, \delta\mathbf{b}_a^T]^T$ | `15 × 1` | **Error state:** small corrections for position, velocity, 3D attitude rotation vector, and both IMU biases |
| $P$ | `15 × 15` | **Error-state covariance matrix:** uncertainty of every error component and how errors correlate with one another |
| $F$ | `15 × 15` | **Error-state transition matrix:** propagates uncertainty over time step `dt`, linking attitude error to velocity via gravity and gyro bias to attitude |
| $Q$ | `15 × 15` | **Process noise covariance:** IMU accelerometer noise, gyro noise, and bias drift uncertainty injected over `dt` |
| $\mathbf{z},\; \mathbf{r}$ | `m × 1` | **Measurement & innovation:** incoming reading (`z`) and prediction error (`r = actual - predicted`), where `m = 2` for flow and `1` for mag/depth |
| $H$ | `m × 15` | **Error-state measurement Jacobian:** sensitivity matrix mapping small changes in each of the 15 error states to the sensor reading |
| $R_{\mathrm{meas}}$ | `m × m` | **Measurement noise covariance:** expected noise/uncertainty of the incoming sensor measurement |
| $S$ | `m × m` | **Innovation covariance:** combined prediction uncertainty and measurement noise for the incoming sensor |
| $K$ | `15 × m` | **Kalman gain:** optimal blending matrix deciding how much each measurement residual corrects each state |

### What Is Corrected by What (and What Is Used)

- **6-axis IMU (`a_m`, `w_m`):** drives fast prediction between camera updates. The full 3D accelerometer vector (including `a_z`, which reads ~`+9.81 m/s²` at rest) is always used — gravity acts as an implicit vertical reference that links any pitch or roll error to fake horizontal acceleration.
- **Optical flow (`/bottom/flow/odometry`):**
  - Directly corrects **Body/World horizontal velocity** `(v_x, v_y)`.
  - Indirectly corrects **roll and pitch** (because if the filter tilts slightly, the IMU predicts gravity-induced acceleration that optical flow contradicts, so the filter tilts itself back toward level).
  - Indirectly corrects **roll and pitch gyroscope biases** `(b_gx, b_gy)` over a few seconds of updates.
- **Grid height estimator (inside `optical_flow_node`):** detects pool tile intersections to track changing floor height dynamically, keeping optical flow velocity scale and `R_meas` accurate over sloped floors or depth changes.
- **Magnetometer (`/sensors/magnetic_field`, when `use_mag: true`):** corrects **yaw heading** and **yaw gyro bias** `b_gz`, locking heading relative to startup yaw `0`.
- **Pressure depth (`/sensors/depth`, when `use_depth: true`):** unlocks vertical state estimation and corrects **vertical position** `p_z` and **vertical velocity** `v_z`.
- **Intentional decoupling when sensors are disabled:** when `hold_vertical_zero: true` (no depth sensor), `p_z` and `v_z` are clamped and decoupled in `P` so vertical accelerometer drift cannot corrupt horizontal flow updates; without magnetic lock, yaw and gyro-z bias uncertainty continue to propagate while the corresponding gain rows are masked.

---

## 2. What Can Be Tuned & How to Tune

All ESKF parameters live in [`config/ekf.yaml`](config/ekf.yaml), and optical-flow noise floors live in [`../optical_flow/config/optical_flow.yaml`](../optical_flow/config/optical_flow.yaml). Intuitively, tuning balances **trust in the IMU (`Q`)** against **trust in the camera/compass/depth measurements (`R_meas`)**.

### Hornet simulation

With `use_sim:=true robot:=hornet`, launch applies `hornet_launch_overrides`
using the installed Hornet simulation settings. The table below reports
the base YAML settings, before this override.

- At 200 Hz the independent per-sample standard deviations are 0.00348 m/s²
  and 0.000248 rad/s. Dividing by √200 gives the white-noise amplitudes.
  The original process tuning takes the larger of three times that amplitude
  and 0.05 m/s²/√Hz for acceleration, and the larger of five times that
  amplitude and 0.005 rad/s/√Hz for gyro. With the current sensor settings,
  both floors apply. The filter retains the original bias random walks of
  5 × 10⁻⁵ rad/s/√s and 1 × 10⁻⁴ m/s²/√s. With zero startup spread
  the raw sensor calculation uses a one-second sample mean. The launch
  instead inherits the matching bias prior from `ekf.yaml` for each zero
  spread, or both when IMU noise is disabled. With both zero, the effective
  gyro and accelerometer priors are 0.01224745 rad/s and 0.25 m/s².
- Magnetic noise of 0.0004 G is 40 nT. For a horizontal field of 31.13 µT,
  the white-noise heading deviation is about 0.00129 rad. The original
  tuning combines it with a residual tilt allowance, applies a 2.5× margin,
  and keeps a 0.015 rad floor. The current heading variance is therefore
  2.25 × 10⁻⁴ rad². Recheck the field strength when changing worlds.
- Pressure noise of 0.028 kPa is 28 Pa. The depth standard deviation is
  28 / 9806.38 m, about 2.86 mm. The final pressure topic carries Pa².
- Flow covariance still comes from each image pair and its geometry.
  The simulation has no independent velocity noise specification for flow.

### Tunable Parameters

| File | Parameter | Default | Role & Tuning Effect |
| --- | --- | --- | --- |
| `ekf.yaml` | `accel_noise_std` | `0.05` | IMU velocity process noise (`Q`). **Higher** = reacts faster to quick speed changes, passes slightly more flow noise; **lower** = smoother velocity, slower response during sudden thrust |
| `ekf.yaml` | `gyro_noise_std` | `0.005` | Attitude process noise (`Q`). Controls how quickly roll/pitch (and yaw if `use_mag`) uncertainty grows and how strongly measurements pull orientation |
| `ekf.yaml` | `gyro_bias_rw_std` | `5.0e-5` | Gyro bias adaptation speed. **Higher** = tracks temperature/bias drift faster; **lower** = steadier attitude when stationary |
| `ekf.yaml` | `use_mag` | `true` | Enables `/sensors/magnetic_field` fusion (auto-disabled for `robot:=bluerov2` in sim) |
| `ekf.yaml` | `mag_yaw_noise_std` | `0.015` | Heading measurement standard deviation in radians |
| `ekf.yaml` | `mag_ready_samples` | `5` | Consecutive consistent field samples for lock or recovery |
| `ekf.yaml` | `use_depth` | `true` | Enables `FluidPressure` depth fusion (`depth_topic`, Pa -> positive-down m); automatically unlocks `p_z` and `v_z` |
| `ekf.yaml` | `depth_noise_std` | `0.028` | Minimum depth noise floor (m); message variance is used if larger |
| `ekf.yaml` | `depth_relative_to_start` | `true` | `true`: sets startup depth as `p_z = 0`; `false`: uses `p_z = -depth` below water surface |
| `ekf.yaml` | `surface_pressure_pa` | `101325.0` | Water-surface atmospheric reference pressure in Pa |
| `ekf.yaml` | `pressure_pa_per_meter` | `9806.38` | Hydrostatic pressure gradient in Pa/m (`rho * g`) |
| `ekf.yaml` | `hold_vertical_zero` | `false` | Clamps `p_z = v_z = 0` when set `true` and `use_depth: false` |
| `ekf.yaml` | `max_flow_var` | `25.0` | Safety gate rejecting badly degraded horizontal optical flow messages |
| `optical_flow.yaml` | `velocity_noise_mps` | `0.012` | Minimum optical-flow velocity noise floor. Raise on murky/sparse real pool bottoms to keep EKF smooth |
| `optical_flow.yaml` | `min_height_std_m` | `0.014` | Minimum floor-height uncertainty propagated into optical-flow covariance |

### Practical Tuning Workflow

1. Estimate the IMU white noise density using the sample standard deviation divided by the square root of the independent sample rate. Account separately for correlated vibration.
2. **Balance smoothness vs. acceleration lag:** command stop-start maneuvers while comparing `/localization/odometry` velocity against raw `/bottom/flow/odometry`.
   - *Too sluggish during thrust changes?* Raise `accel_noise_std` (e.g., `0.25 → 0.40`) or lower `velocity_noise_mps` (`0.03 → 0.02`).
   - *Too jittery during smooth cruising?* Lower `accel_noise_std` (`0.25 → 0.15`) or raise `velocity_noise_mps` (`0.03 → 0.05`) / `min_height_std_m`.
3. **Check grid height over pool slopes:** verify `/bottom/flow/height_m` changes smoothly as the vehicle dives or crosses shallow-to-deep pool floors.
4. **Calibrate before enabling optional sensors:** only flip `use_mag: true` after calibrating hard and soft iron in sensor axes (and keep `use_mag: false` in steel/rebar indoor pools with strong magnetic anomalies).

---

## 3. Limitations

- **Tilt during vertical motion.** The flow estimator rotates a horizontal
  world displacement into the body. The filter predicts the horizontal
  components of full body velocity. The missing term is
  `(Rᵀ [0,0,v_z_world]ᵀ)[:2]`. Depth fusion alone cannot remove this discrepancy.

- **Slow long-term XY position drift:** because optical flow measures velocity (not absolute pool coordinates), integrating velocity into position `(p_x, p_y)` still drifts gradually over long runs unless an external position reference (USBL or mapped landmarks) is added.
- **Unbounded yaw without magnetometer:** when `use_mag: false`, yaw relies purely on integrated gyro rate and accumulates slow heading drift (`b_gz` cannot be observed by gravity or optical flow).
- **Vertical projection assumption without depth (`hold_vertical_zero: true`):** holding `v_z = 0` works cleanly for level-trim AUV motion (`pitch < ~2°`), but steep nose-down dives with fast vertical motion need `use_depth: true` enabled so `p_z` and `v_z` are tracked.
- **IMU frame & camera calibration dependence:** `/sensors/imu` is assumed aligned with `base_link` (`sim_imu_adapter_node` handles the upside-down Gazebo BlueROV2 IMU), and optical flow requires an accurately calibrated `bottom_camera.yaml` plus visible textured floor features.
- Horizontal accelerometer bias is difficult to distinguish from tilt before a heading maneuver. Optical-flow bias is not a state.

---

## 4. Tests

These historical Gazebo runs used ground truth for vehicle control. The
ESKF ran alongside the controller. Errors below use direct ESKF position
with one initial translation unless explicitly marked as integrated. This
is not an ESKF-controlled navigation trial or a wall-clock throughput claim.

Both zero-bias runs used a dedicated test launcher with initial gyro and
accelerometer bias standard deviations of 0.012222 rad/s and 0.25088 m/s²,
and magnetic yaw noise of 0.022 rad. They predate the current launch policy.
Every in-window camera stamp matched a metric-flow stamp (2,780 and 5,508
respectively), with 34 ms maximum flow gap. Each run had one startup expiry
before the mission. Qualification had one missing ESKF epoch (10 ms gap);
the 50 m zero-bias run had no missing in-window IMU epochs in the ESKF output.
The reported flow fallback counter concerns joint attitude covariance only,
not the source of camera height.

### Summary Comparison

| Metric | Qualification (No Bias) | 50 m Stress Test (No Bias) | 50 m Stress Test (With Bias) |
| --- | --- | --- | --- |
| **IMU Bias Config (`gyro` / `accel` std)** | `0` / `0` | `0` / `0` | `8.73e-3 rad/s` / `0.196 m/s²` |
| **Travel / Active Duration** | `13.71 m` / `92.64 s` (`t = 3.46..96.10 s`) | `50.00 m` / `183.63 s` (`t = 3.54..187.166 s`) | `50.00 m` / `183.62 s` (`t = 3.44..187.065 s`) |
| **MovingStart Ready / Solve / Catch-up** | `3.440 s` / `0.281 s` / `0.029 s` | `3.505 s` / `0.322 s` / `0.038 s` | `3.405 s` / `0.226 s` / `0.041 s` |
| **ESKF `p(t)` Horiz. End Error (Drift %)** | **`4.22 cm`** | **`1.66 cm`** (`0.033%`) | **`2.16 cm`** (`0.043%`) |
| **ESKF `p(t)` Horiz. RMSE / Peak** | `2.57 cm` / `4.36 cm` | `0.99 cm` / `2.34 cm` | `1.54 cm` / `2.47 cm` |
| **Velocity RMSE (`vx` / `vy` / `vz`)** | `1.49` / `1.81` / `9.17 mm/s` | `0.76` / `1.10` / `8.99 mm/s` | `0.84` / `1.31 mm/s` (`vx`, `vy`) |
| **Raw Optical Flow RMSE (`vx` / `vy`)** | `2.91` / `4.49 mm/s` | `1.12` / `1.64 mm/s` | `1.23` / `1.70 mm/s` |
| **Attitude RMSE (Roll / Pitch / Yaw)** | `0.015°` / `0.035°` / `0.025°` | `0.005°` / `0.019°` / `0.013°` | `0.063°` / `0.252°` / `0.165°` |
| **3D Geodesic Attitude RMSE** | **`0.045°`** | **`0.023°`** | **`0.308°`** |

---

### 4.1 Qualification Course — No IMU Bias (`zero-imu-20261214-010301-17076`)

Autonomous SAUVC qualification run (`IDLE -> DIVE -> ALIGN -> APPROACH -> CROSS_OUT -> U_TURN -> CROSS_BACK -> COMPLETE`, `6/6` waypoints, `13.71 m` XY travel over `92.64 s`, `t = 3.46..96.10 s`, `gyro_bias_std = 0`, `accel_bias_std = 0`):

- **MovingStart timing:** ready at `3.440 s`, solve `0.281 s`, catch-up `0.029 s`.
- **Direct ESKF `p(t)` horizontal error (mission-anchored):** **`4.22 cm`** end (`RMSE 2.57 cm`, `peak 4.36 cm`; vertical RMSE `2.50 mm`).
- **Velocity RMSE:** `vx = 1.49 mm/s`, `vy = 1.81 mm/s`, `vz = 9.17 mm/s` (raw optical flow `2.91 / 4.49 mm/s` at `30.00 Hz`).
- **Attitude RMSE:** `roll = 0.015°`, `pitch = 0.035°`, `yaw = 0.025°`, `3D geodesic = 0.045°`. Biases remained near `0.0`.

![Qualification No Bias Velocity vx vy](docs/qual_nobias_vxy.png)

![Qualification No Bias Quaternions](docs/qual_nobias_quat.png)

![Qualification No Bias IMU Biases](docs/qual_nobias_bias.png)

![Qualification No Bias 2D Trajectory](docs/qual_nobias_traj.png)

---

### 4.2 50 m Stress Test — No IMU Bias (`zero-imu-50m-20261214-014012-6463`)

Full `50.00 m` truth-controlled stress benchmark over `183.63 s` (`t = 3.54..187.166 s`) with zero simulated IMU turn-on bias (`gyro_bias_std = 0`, `accel_bias_std = 0`):

- **MovingStart timing:** ready at `3.505 s`, solve `0.322 s`, catch-up `0.038 s` (`30.00 Hz` flow, `max_gap = 0.034 s`).
- **Direct ESKF `p(t)` horizontal error (mission-anchored):** **`1.66 cm` (`0.033%`)** end (`RMSE 0.99 cm`, `peak 2.34 cm`; vertical RMSE `1.56 mm`).
- **Velocity RMSE:** `vx = 0.76 mm/s`, `vy = 1.10 mm/s`, `vz = 8.99 mm/s` (raw optical flow `1.12 / 1.64 mm/s`).
- **Attitude RMSE:** `roll = 0.005°`, `pitch = 0.019°`, `yaw = 0.013°`, `3D geodesic = 0.023°`. Biases remained near `0.0`.

![50m Stress Test No Bias Velocity vx vy](docs/stress50m_nobias_vxy.png)

![50m Stress Test No Bias Quaternions](docs/stress50m_nobias_quat.png)

![50m Stress Test No Bias IMU Biases](docs/stress50m_nobias_bias.png)

![50m Stress Test No Bias 2D Trajectory](docs/stress50m_nobias_traj.png)

---

### 4.3 50 m Stress Test — With IMU Bias (`survey-20261213-223325-17296`)

Full `50.00 m` truth-controlled stress benchmark over `183.62 s` (`t = 3.44..187.065 s`) with realistic simulated IMU biases (`gyro_bias_std = 8.73e-3 rad/s`, `accel_bias_std = 0.196 m/s²`):

- **MovingStart timing:** ready at `3.405 s`, solve `0.226 s`, catch-up `0.041 s` (`30.00 Hz` flow, `max_gap = 0.034 s`).
- **Direct ESKF `p(t)` horizontal error:** **`2.16 cm` (`0.043%`)** end (`RMSE 1.54 cm`, `peak 2.47 cm`); integrated `(vx, vy, yaw)` trajectory error: `3.44 cm` (`0.0688%`, `RMSE 1.95 cm`, `peak 4.01 cm`).
- **Velocity & floor-height RMSE:** `vx = 0.84 mm/s`, `vy = 1.31 mm/s` (raw optical flow `1.23 / 1.70 mm/s`, grid floor-height RMSE `1.05 mm`).
- **Attitude RMSE:** `roll = 0.063°`, `pitch = 0.252°`, `yaw = 0.165°`, `3D geodesic = 0.308°`.
- **Converged biases:** `b_g = (-0.847, +0.470, +0.428) °/s`, `b_a = (-0.140, +0.050, -0.269) m/s²`.

![50m Stress Test With Bias Velocity vx vy](docs/stress50m_bias_vxy.png)

![50m Stress Test With Bias Quaternions](docs/stress50m_bias_quat.png)

![50m Stress Test With Bias IMU Biases](docs/stress50m_bias_bias.png)

![50m Stress Test With Bias 2D Trajectory](docs/stress50m_bias_traj.png)
