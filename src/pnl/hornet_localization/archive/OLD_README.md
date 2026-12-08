# Hornet localization ROS package

This package is the initial ROS 2 Jazzy integration point for Hornet XII
localization.  It provides the first working IMU-to-odometry pipeline, but it
is not yet a validated real-robot localization solution.

It was migrated into `src/pnl` from the merged localisation work in
`Hornet-XII-PL`. The included Madgwick and direct IMU-integration chain is an
experimental baseline, not the final estimator architecture. Hieu has stated
that the team intends to use an EKF; keep the ROS topic and frame interfaces
below stable while that estimator is integrated.

## Parallel ownership

Nix owns:

- `imu_localization_node.py`
- ROS subscriptions and parameters
- `/localization/odometry` publication
- dynamic `odom -> base_link` TF publication
- conversion of map-axis estimator velocity into `base_link` axes for
  `Odometry.twist`

Dao Quang Linh owns:

- `inertial_estimator.py`
- Madgwick configuration and launch integration
- gravity removal and acceleration integration
- estimator tests and drift characterization

Avoid editing the other owner's files without coordinating first.

## Interfaces

These defaults are the boundary between sensor producers, localization and
downstream consumers. Coordinate before changing them.

| Direction | Topic | Type |
| --- | --- | --- |
| Input | `/sensors/imu` | `sensor_msgs/msg/Imu` |
| Reserved input | `/sensors/magnetic_field` | `sensor_msgs/msg/MagneticField` |
| Output | `/localization/odometry` | `nav_msgs/msg/Odometry` |

The launch chain passes `/sensors/imu` through Madgwick and the yaw aligner
before the localization node receives it.  Magnetometer fusion is currently
disabled (`use_mag: false`); the magnetic-field topic is reserved for later
hardware validation.

All calculations use acquisition timestamps from input message headers.  Do
not replace them with callback-completion time.

The initial TF scope is `map -> odom -> base_link`.  The launch integration may
provide an identity `map -> odom` while the node owns the changing
`odom -> base_link` transform.  Camera and sensor mounting transforms require
measured extrinsics and are outside this initial scaffold.

## Estimator contract

The estimator exposes:

```python
position_map, velocity_map = estimator.update(
    timestamp_sec,
    acceleration_body_mps2,
    orientation_map_from_base_xyzw,
)
```

Both returned vectors are expressed in map axes.  Before publishing
`Odometry.twist.twist.linear`, the node must rotate `velocity_map` by the
inverse orientation quaternion so the twist is expressed in `base_link` axes.

## Verification

Build and automated tests:

```bash
cd ~/HornetXII_mono
source /opt/ros/jazzy/setup.bash
colcon build --packages-select hornet_localization
source install/setup.bash
colcon test --packages-select hornet_localization
colcon test-result --verbose
```

The automated suite covers estimator integration, rejected timestamps and
invalid values, quaternion/vector rotation, simulator axis conversion, and
yaw alignment.

### Stationary software smoke test

This test checks the complete ROS topic and TF wiring without claiming real
sensor accuracy.  Open three sourced terminals.

Terminal 1 — start the localization chain:

```bash
ros2 launch hornet_localization localization.launch.py
```

Terminal 2 — publish a level, stationary, synthetic IMU at 20 Hz:

```bash
ros2 topic pub --rate 20 /sensors/imu sensor_msgs/msg/Imu \
  "{header: auto, angular_velocity: {x: 0.0, y: 0.0, z: 0.0}, linear_acceleration: {x: 0.0, y: 0.0, z: 9.81}}"
```

Terminal 3 — confirm that odometry and the dynamic transform are available:

```bash
ros2 topic echo --once /localization/odometry
ros2 run tf2_ros tf2_echo odom base_link
```

For the stationary message above, position and velocity should remain close
to zero.  Stop each long-running command with Ctrl+C.

### Verification record

Verified on 2026-11-09 using ROS 2 Jazzy on Ubuntu 24.04 ARM64:

- the package built successfully;
- all 30 automated tests passed with no errors, failures, or skips;
- the complete launch chain received a synthetic stationary IMU stream;
- `/localization/odometry` reported zero position and velocity; and
- both `odom -> base_link` and `map -> base_link` TF lookups reported zero
  translation and the identity quaternion.

This is a software wiring check.  It does not replace validation using the
real sensor mounting, calibration, noise, and vehicle motion.

### Gazebo integration check

The monorepo simulation publishes `sensor_msgs/msg/Imu` on
`/model/bluerov2/imu`. With `use_sim:=true`, the simulator adapter converts
that sensor's Gazebo/ArduPilot axes into `base_link` axes and republishes it on
`/sensors/imu` for the localization chain.

After building the workspace, use three sourced terminals.

Terminal 1 — start the current SAUVC Gazebo world:

```bash
ros2 launch sauvc_world sauvc.launch.py
```

Terminal 2 — start localization with simulator time and the IMU adapter:

```bash
ros2 launch hornet_localization localization.launch.py use_sim:=true
```

Terminal 3 — verify the input and outputs:

```bash
ros2 topic echo --once /model/bluerov2/imu
ros2 topic echo --once /localization/odometry
ros2 run tf2_ros tf2_echo odom base_link
```

This live Gazebo check is still outstanding. Do not describe the package as
simulator-validated until the commands above have produced IMU, odometry and
TF data from the running world.

## Current limitations

- The current Madgwick/direct-integration estimator is a temporary baseline;
  the planned EKF has not yet been integrated.
- The node does not publish fake zero odometry while its estimate is invalid.
- IMU-only position will drift and cannot provide stable absolute X/Y.
- The angular-velocity output currently assumes the incoming IMU axes are
  aligned with `base_link`.
- Magnetometer fusion is disabled until its calibration and mounting are
  confirmed.
- Real covariances, sensor mounting transforms, dropout behavior, and measured
  stationary/movement drift remain to be agreed and tested on hardware.

## Run

Run only the final interface node with:

```bash
ros2 run hornet_localization imu_localization_node
```

Run the complete chain with:

```bash
ros2 launch hornet_localization localization.launch.py
```
