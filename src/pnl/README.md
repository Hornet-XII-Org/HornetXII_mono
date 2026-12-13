# Hornet XII perception and localization

The ROS 2 Jazzy pipeline estimates **local pose and body velocity** with a
15-state quaternion error-state Kalman filter (ESKF). It uses a six-axis IMU,
bottom-camera velocity, magnetic heading and pressure depth. The grid under the
robot gives optical flow a metric scale. It does **not** give the filter an
absolute XY position or a pressure-depth observation.

[Drift-test navigation](#drift-test-navigation) · [Manual launch](#run-in-gazebo) · [Startup checks](#startup-and-recovery) ·
[ROS interfaces](#ros-interfaces) · [ESKF details and plots](hornet_localization/ESKF.md) ·
[Optical flow](optical_flow/README.md)

## Build and test

### Standalone checkout

Place this directory at `src/pnl` in a clean ROS 2 Jazzy workspace. From the
**workspace root**, with ROS and the declared dependencies installed:

```bash
source /opt/ros/jazzy/setup.bash
colcon build --packages-select hornet_localization optical_flow hornet_front_camera
source install/setup.bash
colcon test --packages-select hornet_localization optical_flow hornet_front_camera --return-code-on-test-failure
colcon test-result --verbose
```

The tracker test creates a deterministic sequence in a temporary directory
and removes it when the test exits. No videos are built or installed. Optional
playback requires your own rectified file and an explicit `video_path`.
The Python stereo geometry can be tested locally. The **live** `hornet_depth`
adapter requires the separately maintained `hornet_interfaces` package;
see [depth prerequisites](depth_estimation/README.md#shared-ros-interfaces).
A successful Python package build alone does not establish ROS message availability.

### Monorepo checkout

Use the top-level `HornetXII_mono/README.md` for the full simulator and
navigation workspace. To rebuild the two localization/flow packages in an
already configured workspace:

```bash
source /opt/ros/jazzy/setup.bash
colcon build --packages-select hornet_localization optical_flow
source install/setup.bash
colcon test --packages-select hornet_localization optical_flow
colcon test-result --verbose
```

The suites cover propagation and measurement Jacobians, sensor mounting,
bias and depth updates, moving starts, delayed measurements, epoch resets,
noise conversion, camera geometry and the flow message contract. They do not
replace a live camera run.

## Run in Gazebo

These are **integration** commands, not standalone PNL tests. They require
the matching external packages `hornet_sim`, `sauvc_world`, `auv_navigation`,
`auv_controls`, `ros_gz_sim` and the DAVE worlds/plugins. The drift scripts
also require SciPy and run from source, not the installed launch directory.
Check the simulated camera pose below before comparing a different checkout
with the published results.

Use a separate terminal for each step. Source ROS 2 Jazzy and this checkout's
`install/setup.bash` in **each** one. Run only one vehicle at a time.

> **Zero startup bias:** an earlier launch that used very small sensor-derived
> priors remained provisional at `yaw-bias uncertainty`. The current launch
> retains the corresponding `ekf.yaml` bias prior when the physical bias spread
> is zero. This is not the same configuration as the two historical zero-bias
> trials. Verify readiness in the current session. See
> [simulation calibration and noise](#simulation-calibration-and-noise).

### Hornet

Start with Gazebo and navigation stopped. For either run, open **ESKF
first, then optical flow** in the same ROS domain. Leave both running.
Do **not** wait for `Localization ready` yet: the simulator provides the
sensor data. Choose either qualification or [drift](#drift-test-navigation)
for Terminals 3 and 5. Do not mix them.

**Terminal 1 — ESKF.** Start the filter independently, then start Terminal 2
without waiting for localization readiness.

```bash
ros2 launch hornet_localization ekf_localization.launch.py use_sim:=true robot:=hornet
```

**Terminal 2 — optical flow.** Use the matching calibration and reliable
Gazebo image QoS. `opencv_threads:=1` is an explicit run setting.

```bash
ros2 run optical_flow optical_flow_node --ros-args \
  --params-file install/optical_flow/share/optical_flow/config/optical_flow.yaml \
  -p use_sim_time:=true -p input_reliable:=true -p opencv_threads:=1 \
  -p calibration_file:="$(ros2 pkg prefix optical_flow)/share/optical_flow/config/hornet_sim_bottom_camera.yaml" \
  -r /bottom/image_rect:=/model/hornet/camera/bottom
```

For **drift**, go straight to [Drift-test navigation](#drift-test-navigation).
For **qualification**, continue below.

**Qualification · Terminal 3 — Simulation and spawn.** Start Gazebo and
spawn one Hornet in the qualification layout. Leave Terminals 1–3 running.

```bash
ros2 launch sauvc_world sauvc.launch.py mode:=qualification robot:=hornet
```

Press **Play** if paused. To preview flow in an extra tab:

```bash
ros2 run rqt_image_view rqt_image_view /bottom/flow/image
```

**Terminal 4 — Verify startup (optional).** This command waits for the
moving-start handoff. Skip this terminal if you are watching Terminal 1.
The ready topic is available only with moving start and magnetic fusion enabled.

```bash
ros2 topic echo /localization/ready std_msgs/msg/Bool --filter 'm.data' --once
```

**Qualification · Terminal 5 — Navigation.** Leave Terminals 1–3 running. Wait for
`Localization ready` in Terminal 1 or `data: true` in optional Terminal 4.
Check that flow and odometry are still updating. This command starts the
qualification route automatically. Skip it for drift or localization only.

```bash
ros2 launch auv_navigation qualification.launch.py autostart:=true
```

If the executor is already running with `autostart:=false`, call
`ros2 service call /waypoint_executor/start std_srvs/srv/Trigger '{}'` instead.
Do not launch a second controller. The external `auv_navigation/launch/qualification.launch.py`
uses **Gazebo truth** (`/model/hornet/odometry`) for control by default; the
ESKF runs alongside it. This tests estimation, not closed-loop navigation on
ESKF position. The course is in world coordinates, so substituting local
odometry without transforming the route changes the experiment.

### BlueROV2 instead of Hornet

Use three fresh terminals. Replace the Hornet commands above; do not run
both vehicles in the same graph.

```bash
# 1. ESKF and automatic upside-down IMU adapter
ros2 launch hornet_localization ekf_localization.launch.py use_sim:=true robot:=bluerov2 gravity_mps2:=9.8
```

```bash
# 2. BlueROV2 camera and calibration
ros2 run optical_flow optical_flow_node --ros-args \
  --params-file install/optical_flow/share/optical_flow/config/optical_flow.yaml \
  -p use_sim_time:=true -p input_reliable:=true -p opencv_threads:=1 \
  -p calibration_file:="$(ros2 pkg prefix optical_flow)/share/optical_flow/config/sim_bottom_camera.yaml" \
  -r /bottom/image_rect:=/model/bluerov2/camera/down
```

```bash
# 3. World
ros2 launch sauvc_world sauvc.launch.py mode:=qualification robot:=bluerov2
```

## Startup and recovery

- **Hornet:** `moving_start` and `use_mag` are enabled. Odometry and camera
  feedback start immediately, but `Quaternion ESKF started` is **not** a
  navigation signal. Wait for `Localization ready` or the Boolean above.
- The startup solver needs at least 3 s of consistent magnetic coverage and
  six or more accepted flow samples spanning at least 1 s in history older
  than the 250 ms replay window. A tracker reset or a flow gap over 250 ms
  breaks the sequence. It rechecks the fit and the replayed tail for fresh
  sensors, a valid joint covariance and sufficient attitude and bias certainty.
  Readiness marks initialization, not continuous sensor health.
- If the log reports `degraded pre-lock XY position`, restore flow and
  restart at a known origin. Velocity cannot recover missing initial travel.
  If it reports `yaw-bias uncertainty`, compare the active gyro-bias prior
  with the simulated startup-bias setting. A very small prior can prevent
  the required variance reduction. Do not bypass the gate.
- **BlueROV2:** the simulation launch converts its upside-down IMU and disables
  magnetic fusion. There is no moving-start ready publisher. Check live
  odometry and flow instead. Do not use Hornet qualification control.
- For diagnostic runs, `use_mag:=false` removes the magnetic heading reference
  and moving-start gate. `use_depth:=false` selects the vertical lock: zero
  vertical position and velocity, with vertical accelerometer bias decoupled.
  These are launch overrides, not automatic responses to stale messages.

## Drift-test navigation

**Terminal 1: ESKF → Terminal 2: optical flow → Terminal 3: drift simulation
→ Play → Terminal 4: optional check → Terminal 5: drift navigation.**

Use the [same first two commands](#hornet) and leave them running. Start
with no other simulator or controller running. Do **not** wait for readiness
until after pressing Play. Use the built workspace, Python 3, NumPy and SciPy.

**Drift A · Terminal 3 — Simulation and spawn.** Run this instead of the
qualification world. Leave it open.

```bash
ros2 launch src/pnl/hornet_localization/test/drift_sim.launch.py
```

[Drift A](hornet_localization/test/drift_sim.launch.py) opens the original
50 m pool paused. It requests one Hornet at world coordinates
`(0, -5.2, -0.81) m`, yaw `0 rad`. Press **Play** in Gazebo and confirm
Hornet is present. The low-level PID holds the start pose. No route runs yet.

**Terminal 4 — Verify startup (optional).** Wait for `Localization ready`
in Terminal 1 or `data: true` from this check. Confirm flow and odometry are
updating. If startup stays provisional, see [Startup and recovery](#startup-and-recovery).

```bash
ros2 topic echo /localization/ready std_msgs/msg/Bool --filter 'm.data' --once
```

**Drift B · Terminal 5 — Navigation only.** Start this instead of qualification
navigation. Keep Terminals 1–3 running.

```bash
ros2 launch src/pnl/hornet_localization/test/drift_test.launch.py
```

[Drift B](hornet_localization/test/drift_test.launch.py) starts the
[50 m course](hornet_localization/test/drift_course.py) automatically
once it sees the drift simulator, a fresh ready signal and current flow,
ESKF odometry and IMU bias. It follows Gazebo truth and holds the final
reference. There is no waypoint service call, second spawn, recording or
scoring. To stop, press **Ctrl+C** in Drift B, then Drift A and Terminals
2 and 1. Start a fresh session for another run.

## ROS interfaces

| Topic | Type | Meaning |
| --- | --- | --- |
| `/sensors/imu` | `sensor_msgs/msg/Imu` | Specific force and angular rate. Hornet uses the sensor TF and lever arm; only BlueROV2 sim needs the axis adapter by default. |
| `/sensors/magnetic_field` | `sensor_msgs/msg/MagneticField` | Field in tesla, calibrated then rotated into body axes. Heading is relative to the startup reference. |
| `/sensors/depth` or `/model/<robot>/depth` | `sensor_msgs/msg/FluidPressure` | Pressure in Pa. Simulation selects the vehicle topic. By default, positive-up Z is relative to starting depth. |
| `/bottom/image_rect` | `sensor_msgs/msg/Image` | Rectified input to flow. Remap to the matching simulated camera as shown above. |
| `/bottom/orientation` | `geometry_msgs/msg/PoseWithCovarianceStamped` | ESKF attitude feedback for rotation compensation and grid projection. |
| `/bottom/flow/odometry` | `nav_msgs/msg/Odometry` | Metric body XY velocity and covariance, not an independent position fix. |
| `/bottom/flow/height_m`, `/bottom/flow/height_std_m` | `std_msgs/msg/Float64` | Body clearance above the floor and its uncertainty, including fallback if used. |
| `/bottom/flow/valid`, `/bottom/flow/reset` | `std_msgs/msg/Bool`, `std_msgs/msg/Header` | Per-frame metric validity and tracker reset events. Valid output need not pass the ESKF gate. |
| `/localization/ready` | `std_msgs/msg/Bool` | Published only with moving start and magnetic fusion. |
| `/localization/odometry` | `nav_msgs/msg/Odometry` | Local pose in `odom`; linear and angular velocity in `base_link`. |
| `/localization/imu_bias` | `geometry_msgs/msg/TwistStamped` | `twist.angular`: gyro bias (rad/s). `twist.linear`: accelerometer bias (m/s²). |

Launch publishes static identity `map → odom`; the ESKF publishes dynamic
`odom → base_link`. Neither aligns the local origin with Gazebo's world.
Compare trajectories at matching sensor timestamps after aligning origins
and initial heading. Use the published position, not a second integration
of velocity: measurement corrections can change position directly. Without an
absolute horizontal measurement, XY drift can accumulate over long runs.

### Output Message Formats & Coordinate Frames

| Topic | Message Type | Frame(s) | Exact Fields & Conventions |
| --- | --- | --- | --- |
| `/localization/odometry` | `nav_msgs/msg/Odometry` | `header.frame_id`: `odom`<br>`child_frame_id`: `base_link` | **`pose.pose.position`**: `(x, y, z)` in `odom` (m)<br>**`pose.pose.orientation`**: `(x, y, z, w)` body-to-`odom` quaternion<br>**`pose.covariance`**: 6×6 row-major (`[0..2]` pos `P[0:3, 0:3]`, `[3..5]` body-axis rot `P[6:9, 6:9]`)<br>**`twist.twist.linear`**: `(vx, vy, vz)` in `base_link` (m/s)<br>**`twist.twist.angular`**: bias-corrected gyro `(wx, wy, wz)` in `base_link` (rad/s)<br>**`twist.covariance`**: `[0..2]` body-frame velocity cov `Rᵀ P[3:6, 3:6] R` |
| `/tf` and `/tf_static` | `tf2_msgs/msg/TFMessage` (`geometry_msgs/msg/TransformStamped`) | `odom → base_link` (ESKF)<br>`map → odom` (launch, `/tf_static`) | **`transform.translation`**: `(x, y, z)` in `odom` (m)<br>**`transform.rotation`**: `(x, y, z, w)` body-to-`odom` quaternion<br>*(Launch also publishes static identity `map → odom`)* |
| `/bottom/orientation` | `geometry_msgs/msg/PoseWithCovarianceStamped` | `header.frame_id`: `odom` | **`pose.pose.orientation`**: rate-limited camera-feedback quaternion `(x, y, z, w)`<br>**`pose.covariance[3..5, 3..5]`**: world-axis attitude cov `R P[6:9, 6:9] Rᵀ + lag·lagᵀ` (rad²) |
| `/localization/imu_bias` | `geometry_msgs/msg/TwistStamped` | `header.frame_id`: `base_link` | **`twist.angular`**: estimated gyro bias `b_g` `(x, y, z)` (rad/s)<br>**`twist.linear`**: estimated accelerometer bias `b_a` `(x, y, z)` (m/s²) |
| `/localization/ready` | `std_msgs/msg/Bool` | — | **`data`**: `true` once `MovingStart` completes and commits the state (published when `moving_start: true` and `use_mag: true`) |

## How the estimate is formed

- [Estimator](hornet_localization/hornet_localization/ekf_estimator.py):
  nominal `p, v, q_xyzw, bg, ba` have 16 scalars. The 15 error coordinates
  are `δp, δv, δθ, δbg, δba`. The magnetic reference adds one uncertain
  scalar and its cross-covariances to the 15×15 marginal, giving a 16×16 joint
  covariance. It is not a second vehicle attitude.
- [Moving start](hornet_localization/hornet_localization/moving_start.py):
  a pilot pass and smoothed tilt screen magnetic observations. A second
  pass uses the original prior, then catches up to the live IMU stream.
- [Fusion history](hornet_localization/hornet_localization/fusion_history.py):
  IMU propagation uses endpoint measurements. Delayed pressure, flow and
  field measurements within 250 ms are replayed at acquisition time on
  the next IMU callback. Only IMU callbacks publish state. A clock rewind
  or IMU gap over 0.5 s resets the estimate and relative origins.
- [Camera processing](optical_flow/src/optical_flow_node.cpp): the camera
  follows bias-corrected gyro motion immediately. Only posterior corrections
  are rate-limited (0.01 rad/s). Flow accounts for shared attitude uncertainty
  between frames, lever arm and per-frame floor clearance. The default grid
  is 0.20 m square; when the grid estimate is unavailable the configured
  fallback is 1 m with at least 0.30 m standard deviation. A height value
  alone does not prove grid lock.

## Simulation calibration and noise

The local Hornet camera pose is XYZ (0.15, 0, −0.165) m and RPY (0, π/2, 0)
on `base_link`. Match [Hornet calibration](optical_flow/config/hornet_sim_bottom_camera.yaml)
to the simulated mount in `hornet_sim/urdf/hornet.urdf.xacro`. The older CAD-parented mount has a different lever arm.
Do not use the uncalibrated hardware template in place of the sim file.

Hornet simulation reads the **installed** sensor settings in `hornet_sim/config/hornet_params.yaml`.
[Launch](hornet_localization/launch/ekf_localization.launch.py) derives ESKF
overrides with [noise_covariance.py](hornet_localization/hornet_localization/noise_covariance.py)
and uses 9.8 m/s² instead of the hardware 9.81. The IMU runs at 200 Hz,
magnetic field and depth at 50 Hz. With the 0.028 kPa depth setting, the
noise node adds 28 Pa standard deviation once, giving 784 Pa² or about
2.86 mm standard deviation in depth. Use `/model/hornet/depth`, not
`/model/hornet/depth_raw`.

Zero `gyro_bias_std` and `accel_bias_std` mean zero spread of simulated
startup offsets. They do not disable white noise or remove bias states.
For each zero spread, the simulator launch inherits the corresponding
`ekf.yaml` initial bias standard deviation. With both zero, the effective
gyro, acceleration and magnetic yaw values are 0.01224745 rad/s, 0.25 m/s²
and 0.015 rad. The [historical runs](hornet_localization/ESKF.md#4-tests)
used a separate launcher. To inspect sensor-derived tuning and which priors
the current launch inherits:

```bash
python3 -m hornet_localization.noise_covariance \
  --hornet-params "$(ros2 pkg prefix hornet_sim)/share/hornet_sim/config/hornet_params.yaml"
```

After changing the model, noise or pressure plugin, rebuild the affected
packages and re-source the workspace before restarting:

```bash
colcon build --packages-select dave_gz_sensor_plugins hornet_sim hornet_localization optical_flow
source install/setup.bash
```

## Hardware interface

Without `use_sim:=true`, the default ESKF launch uses the sensor topics in
[ekf.yaml](hornet_localization/config/ekf.yaml). Supply the IMU and magnetic
sensor transforms to `base_link` and calibrate the field in sensor axes.
The flow launch expects rectified images and a measured calibration file.
Keep `input_reliable:=false` for a best-effort-only camera. These are
separate node launches, not simulation commands.

```bash
ros2 launch hornet_localization ekf_localization.launch.py
```

```bash
ros2 launch optical_flow optical_flow.launch.py \
  calibration_file:=/absolute/path/to/bottom_camera.yaml
```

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

The previous Madgwick and direct-integration pipeline is preserved in
[the archive](hornet_localization/archive/OLD_README.md).
