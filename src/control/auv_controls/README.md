# Hornet PID controller

`PIDController` closes the Z and yaw loops and allocates force to Hornet's
eight thrusters; `/cmd_vel` supplies surge/sway and optional manual yaw. The
horizontal TAM and dynamic PID gain callbacks follow the existing Hornet
implementation. Topics use ROS body axes: X forward, Y left, Z up; the four
vertical thrusters push down for positive commands.

Standalone defaults remain `/localization/odometry` for state and `/reference`
for pose targets, with `/hornet/thruster1..8/cmd_thrust` outputs. The `state_topic`
parameter selects another `nav_msgs/Odometry` source. State and pose references
must use the same coordinate frame. Run only one controller for the vehicle.

Implemented control options:

- `state_timeout` (0.5 s): wall-time odometry watchdog.
- `reference_timeout` (0 by default): optional pose-reference heartbeat timeout;
  both state and reference watchdog paths zero all eight outputs.
- `accept_cmd_vel` (true by default): set false to disable `/cmd_vel` input.
  Teleop `linear.x`/`linear.y` drive surge/sway, and nonzero `angular.z` drives
  yaw directly while latching the reference heading to the measured heading;
  once `angular.z` returns to zero the yaw PID holds that heading.
- `command_timeout` (0 by default): optional direct-command watchdog.
- `use_velocity_derivative` (false by default): optional damping on measured
  body velocity, avoiding derivative kicks from incoming pose references.
- `heave_feedforward` (0 by default): model-specific body Z-up trim in newtons.
- `state_frame` (empty by default): optional input frame check, not a transform.
- `max_thruster_force` (10 N): symmetric bound on each final command after scaling.

Invalid odometry is rejected and PID timing initializes from the first sample;
nonpositive dt and large timestamp jumps reset the loop. `/moveTo` cancellation
terminates the action, and success requires heading/position, low speed and a
settling period. A mission executor can alternatively publish `/reference`
directly and own its mission progress checks.

`/reference` closes depth and heading while `/cmd_vel` provides horizontal
teleop. The original `PIDController_params.yaml` is retained for existing users;
check its TAM before use because it predates the current Hornet defaults. Trim and
gains require retuning after CAD/buoyancy changes and for the physical robot.
These software stops do not replace a physical kill switch.

## Manual experiments

With an existing Hornet simulation running, start one controller with its
desired state source. For ground-truth simulation:

```bash
ros2 run auv_controls PIDController --ros-args \
  -p use_sim_time:=true -p state_topic:=/model/hornet/odometry
```

This standalone command uses the controller defaults. Pose targets on
`/reference` must be valid quaternions
and XYZ coordinates in the odometry frame. Inspect the current pose before
choosing a target. Tune the gains and trim for the vehicle before running a route.

See the [CAD-derived Hornet thruster layout](../../simulation/hornet_sim/docs/THRUSTERS.md)
for positions, force directions and allocation. The simulation motor signs
remain pending confirmation for the real electronics. Do not substitute an
old BlueROV TAM for this eight-thruster model.

## Separate single-thruster ros2_control example

The older test below is a separate example, not the Hornet mission controller:

```bash
ros2 launch auv_sims test_sim.launch.py
ros2 run controller_manager spawner pid_controller
ros2 topic pub /pid_controller/reference control_msgs/msg/MultiDOFCommand \
  "{dof_names: ['thruster_joint'], values: [2.0]}"
```

`auv_sims` contains the example hardware interface which republishes effort to
Gazebo. Stop other simulation and controller launches before running it.
