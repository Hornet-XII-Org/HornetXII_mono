# Vehicle bringup

For the hardware-enabled CAN/LED bridge at Jetson boot (startup STOPPED, manual
arming only), see
[the systemd setup](systemd/README.md). Stop that monitor before this foreground
bringup; both own the vehicle bridge and LEDs.

From the checkout root on the Jetson:

```bash
./bringup.sh
```

This starts the vehicle bridge, physical-sensor depth/yaw localizer and
`PIDController` together. The default is CAN **receive-only**. It sources the ROS
environment and this checkout's overlay automatically. Ctrl+C stops the launch;
if any of its three processes exits, the others are shut down too. Nodes are
never automatically restarted or armed.

For the existing reviewed vehicle configuration and thruster-only operation:

```bash
./bringup.sh --hardware --led --ignore-servo-stale
```

Hardware mode uses `$HOME/hornet_vehicle.yaml`. Override it with `--params FILE`,
or select a CAN interface with `--channel can0`. Without hardware mode, a missing
home YAML falls back to the safe tracked template. An explicitly supplied missing
file is always an error. `--dry-run` prints the command without starting anything;
it does not validate ROS installation, YAML contents, CAN or physical readiness.

The launcher does not configure/reset CAN, change watchdogs, override the vehicle
YAML's duration policy, or clear a latched fault. For teleop without a session
time limit, set `max_active_s: 0.0` in `$HOME/hornet_vehicle.yaml` after updating
the bridge. This is now the template default; existing `60.0` settings still
impose 60 seconds. Command/feedback watchdogs remain active.
`--ignore-servo-stale` only enables the
existing explicit thruster-only advisory policy. The controller clamp is capped
at the smallest bridge force limit, never above its existing configured clamp.
Controller INFO-level per-thruster chatter is suppressed; warnings/errors remain.

## First build / after updating C++ code

Run on the Jetson with the project's ROS dependencies already installed:

```bash
cd "$HOME/HornetXII_mono"
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-up-to hornet_can hornet_localization auv_controls
```

If the operator YAML does not exist, copy it once, then edit it for the verified
voltage, signs, force/PWM limits and protocol/mapping confirmations:

```bash
cp -n src/comms/hornet_can/config/vehicle.yaml "$HOME/hornet_vehicle.yaml"
```

The template deliberately cannot enable hardware without that review. The
launcher never overwrites an existing operator configuration. Do not run an old
vehicle bridge, PID controller, sensor bridge or transmitting CAN monitor beside
this stack. In particular, do not also run `por_sensors.launch.py`: its sensor
bridge is already covered by the combined vehicle bridge.

## Operator terminal

Keep your existing keyboard teleop in a separate foreground terminal. Source ROS
and the overlay there before ROS commands:

```bash
source /opt/ros/jazzy/setup.bash
source "$HOME/HornetXII_mono/install/setup.bash"
ros2 topic echo /comms/can/status std_msgs/msg/String --once --full-length
```

Hardware TX starts **STOPPED**, not armed. For an approved wet test with an
independent kill, verify neutral intent and healthy fresh feedback before the
separate manual arm request:

```bash
ros2 service call /comms/can/arm std_srvs/srv/Trigger '{}'
```

Acceptance is not READY: wait for the acknowledged READY transition. The
controller is already publishing, so there is no race to start it after arming.
This launcher does not add a controller inhibit: existing depth hold can request
vertical thrust after arming even with no keyboard input. Zero Twist is not an
all-channel neutral guarantee. Do not use arming as a startup/readiness probe.

For a software stop:

```bash
ros2 service call /comms/can/stop std_srvs/srv/Trigger '{}'
```

The current stop/fault policy remains restart-required. Stop upstream intent,
Ctrl+C the bringup terminal, and rerun the same command; nothing automatically
re-arms. Software stop/Ctrl+C cannot guarantee a physical stop if CAN is broken.

## Verification

Host-only entry-point tests:

```bash
python3 -m unittest discover -s src/bringup -p test_bringup.py -v
bash -n bringup.sh
```

In a sourced ROS Jazzy environment:

```bash
python3 src/bringup/test_stack_launch.py -v
```

The launch tests use real ROS launch with stand-in executables to verify parameter
wiring, receive-only overrides, Ctrl+C cleanup and child-exit cleanup. They never
open CAN, arm, or claim physical/full-controller validation.
