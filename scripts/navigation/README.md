# Sensors-only CAN / POR localization checkout

**Out of water: never run actuators.** Keep thruster power isolated. The checkout
below starts only the receive-only CAN sensor bridge and depth/yaw localization;
it does not start POR, the PID controller, an arm service or command publishers.
Do not run the legacy manual controller/POR steps below during this checkout.

From the repository root in a sourced ROS 2 environment (with python-can and
message_filters installed):

```bash
colcon build --symlink-install --packages-up-to hornet_can hornet_localization
source install/setup.bash

# Sensor-only automated integration test: in-memory virtual CAN, real ROS DDS.
# No physical CAN interface or actuator/controller node is opened or started.
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest \
  src/pnl/hornet_localization/test/test_can_sensor_pipeline.py -q -rs

# Only after the test passes (a skip is not validation): receive real sensors
# on the already configured CAN interface. Keep actuator power isolated.
ros2 launch hornet_localization por_sensors.launch.py \
  interface:=socketcan channel:=can0
```

In another sourced terminal, inspect telemetry without commanding anything:

```bash
ros2 topic echo /sensors/depth
ros2 topic echo /sensors/depth/surface_pressure
ros2 topic echo /localization/odometry
ros2 topic echo /comms/can/status
```

Pressure and the same-packet surface reference are absolute Pa; each pair must
have exactly matching stamps before approximate magnetic synchronization. ENU z
uses `-(pressure - surface_pressure) / (1000 * 9.80665)` with the default density
and gravity. A changed measured reference must change z; there is no host-side
startup baseline cache. The bridge uses approximate host receive timestamps.
Only z/yaw are observed; other odometry fields are unknown placeholders, not a
full navigation solution. This temporary localizer assumes level FLU magnetic
axes and ignores incoming frame IDs; verify calibration/axes before pool use.
Expect `tx_permitted: false` and zero transmitted frames throughout.

## Unmanned POR run (SAUVC video, untethered)

`unmanned_por.sh` runs `unmanned_por.py` inside tmux on the Jetson, so the run keeps
going after the tether and SSH session are unplugged. Sequence: preflight, countdown
(thrusters disarmed, unplug the tether now), arm via `/comms/can/arm`, dive, swim,
turn 180 **clockwise**, swim back, surface, disarm. Any problem (kill switch, stale
localization or bridge status, stage timeout, Ctrl+C) zeroes the command and disarms.

```bash
ssh hornetxii@<robot-ip>
cd ~/HornetXII_mono
python3 scripts/navigation/unmanned_por.py --check   # preflight only, never arms
scripts/navigation/unmanned_por.sh                   # real run; options are passed on
# ...unplug the tether during the 30 s countdown...
tmux attach -t unmanned                              # after reconnecting
```

Useful options: `--start-delay 30`, `--swim-s 2`, `--depth -0.5`, `--hold-s 5` (hold
at depth before surfacing, for the kill switch demo), `--turn cw|ccw`. Try it in the
sim with `--sim`. Logs and an MCAP bag of each run go to `~/por_runs/<date_time>/`
(open the bag in Foxglove). `tmux kill-session -t unmanned` ends it, including the
control stack if the launcher started it.

## Legacy manual POR/controller procedure — NOT for out-of-water checkout

The existing instructions below are retained for reference, not authorization to
run actuators. Never execute them while the vehicle is out of water.

- run badLocalization, which publishes only z and yaw with 
`ros2 run hornet_localization bad_localization`

- run controller with `ros2 run auv_controls PIDController`

- run the python script `python3 scripts/navigation/POR.py`

### Things I assume will need to do for pool tests
- [ ] publishing to thruster topics correctly activates the correct thruster
- [ ] ensure bad_localization is working with readings correctly
- [ ] adjust thruster coefficient in params
- [ ] adjust PID controller in params
