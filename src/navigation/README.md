# Hornet qualification navigation

This package runs the simulated eight-thruster Hornet through the qualification
gate, turns 180 degrees beyond it, crosses back and holds underwater. It uses
Gazebo ground-truth odometry; camera perception and localization are not needed.

## Build

Use a native Ubuntu 24.04 / ROS 2 Jazzy / Gazebo Harmonic environment with the
repository dependencies installed. Build from the workspace root:

```bash
cd ~/HornetXII_mono
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-up-to auv_navigation sauvc_world hornet_sim dave_worlds \
  --cmake-args -DPython_EXECUTABLE=/usr/bin/python3 -DPython3_EXECUTABLE=/usr/bin/python3
source install/setup.bash
```

The build explicitly includes the existing `dave_worlds` assets and follows
Hornet's dependency on its CAD description. No simulation package edits are required.
Every additional terminal must source both `/opt/ros/jazzy/setup.bash` and
`~/HornetXII_mono/install/setup.bash`. Rebuild after updating the source; do not
reuse build/install files copied from another machine.

## Run

Stop old simulation launches, standalone controllers, qualification launches
and keyboard teleop. Leave exactly one simulator and one controller running.

Terminal 1: start the controller and executor first. It waits for odometry
until the simulator starts; the initial waiting message is expected.

```bash
ros2 launch auv_navigation qualification.launch.py autostart:=true
```

Terminal 2: start a fresh qualification simulation:

```bash
ros2 launch sauvc_world sauvc.launch.py mode:=qualification robot:=hornet
```

The navigation launch starts `PIDController` and the waypoint executor; do not
start another controller. It never starts a second simulator. The simulator's
general default layout is finals, so pass `mode:=qualification` explicitly.

### Arena lanes (2027)

In the 2027 arena (`mode:=arena`) the pool has three qualification lanes, 1
(south, y=-10) to 3 (north, y=+10). Pick the lane on both launches: `lane:=` for
navigation, which then uses that lane's gate from the `arena` layout, and the
matching `start:=qualification_<lane>` for the simulator. Without `start:=`, the
arena puts the robot in the finals starting zone, far from every gate.

```bash
ros2 launch auv_navigation qualification.launch.py autostart:=true lane:=3
ros2 launch sauvc_world sauvc.launch.py mode:=arena robot:=hornet start:=qualification_3
```

Leaving `lane:=` empty keeps the single gate of `mode:=qualification`, which is
the same gate as arena lane 2.

To wait for an explicit start, omit `autostart:=true`, then run:

```bash
ros2 service call /waypoint_executor/start std_srvs/srv/Trigger '{}'
```

Monitor or cancel from another sourced terminal:

```bash
ros2 topic echo /navigation/status
ros2 service call /waypoint_executor/cancel std_srvs/srv/Trigger '{}'
```

The states are DIVE, ALIGN, APPROACH, CROSS_OUT, U_TURN, CROSS_BACK, COMPLETE.
Arrival requires position/yaw tolerance, low speed and an uninterrupted settling
period. The turn begins only beyond the configured vehicle turning clearance.
COMPLETE holds the final pose underwater; it does not surface or hit the wall.

## Interfaces

| Interface | Meaning |
|---|---|
| `/model/hornet/odometry` | Ground-truth `nav_msgs/Odometry`, frame `world` |
| `/reference` | Gradual `geometry_msgs/Pose` targets in that same frame |
| `/hornet/thruster1/cmd_thrust` through `/hornet/thruster8/cmd_thrust` | Body thruster commands in newtons |
| `/navigation/status` | Retained JSON `std_msgs/String`: state, phase, index/count, reason and input error |
| `/navigation/path` | `nav_msgs/Path` of mission endpoints, for inspection |

The launch supplies the same `state_topic` to the executor and the controller.
`PIDController` still defaults to `/localization/odometry` when run independently;
its eight-thruster Hornet allocation and dynamic gain callbacks are retained.
The dedicated qualification profile enables velocity damping, simulated buoyancy
trim, thrust limits and reference/state watchdogs, and disables keyboard input.
Its gains/trim are specific to the current simulated CAD mass and buoyancy box.
They are not validated gains for the physical vehicle.

## Shared gate geometry

The launch reads `sauvc_world/config/field_objects.yaml`, using the qualification
gate's model pose plus its `center` offset (with `lane:=N`, the gate
`qualification_gate_0N` of the `arena` layout). It derives the clear opening from
that model's post and top-bar boxes. This is shared simulation configuration,
not a live object detection or a subscription to moved Gazebo props.

The current opening center is `(-14.4, 0, -0.5)`, with forward normal +X.
The model has a 1.5 m outer width and two 4 cm posts: the actual inner opening
is 1.42 m wide and 1.0 m high. The existing gate is visual only: navigation checks
geometric clearance, but the simulator does not enforce contact with its bars.
Navigation reads these files without modifying them. If the simulation team
updates the field or model, restart both launches to load their changes.

`field_objects_file:=/absolute/path/to/field_objects.yaml` selects another field
file for navigation; the simulator must use the same layout. Moving a prop in
the GUI after launch does not update the mission. A future gate-pose input can
replace this configuration read without changing the low-level pose controller.

The conservative full Hornet envelope is 0.75 x 0.6 x 0.5 m with a 0.1 m gate
margin, configurable in the qualification YAML. The XYZ bounds restrict the
vehicle center to a practice region; they are not a complete pool contact or
terrain checker. Tilt beyond 0.35 rad invalidates the planar-plus-depth model.
The path topic is not an obstacle-avoiding global plan.

## Stopping and failures

Start navigation before the simulator for an unattended attempt. Hornet is
positively buoyant and can drift while waiting without active control. A hot
start after a long idle may therefore reject its starting position. The error
identifies the coordinate and permitted range. For example, x=-24.696 m is
behind the minimum x=-24.600 m even though surface depth is allowed for DIVE.
Do not widen the boundary into the pool wall; restart/reset the simulated robot
to the qualification launch pose and explicitly start a new attempt.


Cancel holds the most recent valid measured pose. Invalid/stopped state fails
the mission and stops pose references. The controller zeros thrust when state
or references expire, even when simulation time is paused. Stop the mission
explicitly before pausing; failed missions never resume automatically. After
resuming, start a new attempt from upstream of the gate or restart the sim.
These software behaviors do not replace the physical kill switch.

The executor requires one odometry publisher, one reference publisher and one
controller publisher on `/hornet/thruster1/cmd_thrust`. A zero count means a
missing/disconnected controller; more than one means duplicate launches. Inspect:

```bash
ros2 topic info /model/hornet/odometry --verbose
ros2 topic info /hornet/thruster1/cmd_thrust --verbose
ros2 node info /PIDController
```

## Custom waypoints and localization

Copy `auv_navigation/config/qualification.yaml`, keep its controller section,
and set executor parameters `mission: waypoints`, `frame_id: world`, and a flat
`waypoints: [x1, y1, z1, yaw1, x2, y2, z2, yaw2]` array. Launch with
`config:=/absolute/path/to/mission.yaml`. All units are metres and radians.

To use estimated odometry, supply `state_topic:=/localization/odometry` only
when that estimate is expressed in the same world frame as the simulated field.
An estimator with a different origin or axes needs an explicit frame adapter;
renaming the frame or topic does not transform coordinates or remove drift.
This implementation does not perform TF conversions, fuse sensors or use
perception detections.

## Tests

Pure route, timing and shared-field geometry tests, from the repository root:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src/navigation/auv_navigation \
  python3 -m pytest -q src/navigation/auv_navigation/test
```

The following checks use a sourced workspace and create a separate ROS domain
and Gazebo partition. They stop only their own test processes:

```bash
python3 scripts/navigation/check_qualification.py
python3 scripts/navigation/check_qualification.py --start -24.4 -0.25 -0.1 -0.2
python3 scripts/navigation/check_qualification.py --scenario cancel
python3 scripts/navigation/check_qualification.py --scenario stale-state
python3 scripts/navigation/check_qualification.py --scenario duplicate-state
```

The headless test converts the same Hornet xacro used by the GUI launch and
retains the mass, inertias, buoyancy, drag and eight thrusters. Visuals and IMU
sensors are omitted; it tests physics/control integration, not rendering or P&L.
It generates temporary test files without modifying simulation sources. The
existing visual-only gate means these checks do not validate physical gate contact.
Logs, `trajectory.csv` and `result.json` go in the printed temporary directory;
`--output /absolute/path` selects one. Failure tests require mission failure and
zero commands on all eight thrusters. This is simulation validation, not proof
of real-water accuracy. The route has also completed in the native Ubuntu
24.04.4 / ROS 2 Jazzy Distrobox simulator, including recovery after resetting
a drifted starting pose.

Validation on 2026-12-07: 23 pure Python tests passed. The Hornet physics test
completed the crossing, U-turn and return from an underwater offset start and
a near-surface start with a different lateral/heading offset. The latter ended
about 1.8 cm from the final pose target, at z=-0.499 m. Cancellation, stale-state
and duplicate-state scenarios passed. Synthetic-state controller checks also
passed for action completion/cancellation, keyboard exclusion, output limiting,
and state/reference watchdog stops on all eight outputs.

Native GUI validation on 2026-12-07: a rejected start had x=-24.696 m against
minimum x=-24.600 m. Resetting only simulated Hornet to (-24.4, 0, -0.65) and
calling the start service completed CROSS_OUT, U_TURN and CROSS_BACK. The
vehicle finished near (-15.914, 0.010, -0.499) and held underwater. The boundary
was retained; the error now identifies the coordinate and permitted range.
