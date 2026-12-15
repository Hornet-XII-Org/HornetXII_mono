# Vehicle bridge: sensors, advisory LEDs and explicit eight-thruster TX

**Do not operate thrusters out of water.** This code is not a physical kill switch.
No launch here starts `PIDController`, a mission, or automatic arming. Physical
CAN/MCU/motor mapping and SPI wiring still require electrical/vehicle validation.

## Modes

- `can_sensor_bridge` / `sensors.launch.py` remains CAN receive-only. It can drive
  advisory LEDs after separate explicit SPI opt-in. It cannot arm thrusters.
- `can_vehicle_bridge` / `vehicle.launch.py` adds eight independent command
  subscriptions and arm/stop services, but defaults to **TX disabled**.
- The older `can_bridge` physical-TX prohibition and the limited single/group
  bench path are unchanged. Use one bridge publisher at a time to avoid duplicate
  sensor/status topics. Stop all other CAN transmitters before enabling vehicle TX.

## Updated leak contract and LEDs

User-supplied protocol image: standard classic CAN ID **0x001**, exact DLC **6**,
little-endian `<HI>`: B0–1 unsigned centi-kPa, B2–5 uint32 acquisition microseconds.
Valid counts 0..65534 become `pressure_pa = count * 10`; FFFF becomes unavailable.
The old five-byte boolean leak packet is rejected. Expected rate is 50 Hz.
Depth 0x020 retains its absolute/reference centi-kPa pair, not metres.

Advisory thresholds (strictly less-than):

- Leak pressure < **114 kPa**: red/off, 0.5 s per phase.
- Either battery in POWER_VI1 (0x050) < **14.8 V**: blue/off.
- Both: red/off/blue/off, 0.5 s per phase. No alarm is hidden by the other.
- Green/off heartbeat, 0.5 s per phase: valid fresh leak/power readings, neither
  alarm active, and no bridge I/O fault. Vehicle TX additionally requires clean,
  fresh THR feedback and progressing matched acknowledgements, with no fault/stop
  latch. A healthy startup STOPPED bridge can be green without being armed.
- Amber/off: running but alarm data are unknown/invalid/stale (expire after 2 s),
  or bridge/vehicle health is not established. Red/blue alarm patterns take priority;
  their off phases are not filled with green/amber.
- Normal shutdown attempts to turn the LEDs off. SIGKILL, loss of communication
  with the strip or a crashed process may leave its last colour latched: look for
  a changing heartbeat, not a single green snapshot. Green is advisory health,
  **not armed/ready-to-move or proof of a safe vehicle**. These indicators never
  arm/disarm or cut power. Independent hardware kill and operator checks remain mandatory.

The provided capture decodes as leak **103.02 kPa**, battery1 **0.084 V**, battery2
**16.481 V**, so both alarms are expected. Near-zero battery voltage is not ignored;
verify the supply/measurement wiring with electrical. Depth `b1 24 2b 26 ...`
means measured **93930 Pa**, reference **97710 Pa**, not 9.393 m.

LED implementation follows `~/jetson/led.py`: `board.SPI()`, 30 GRB NeoPixels,
`neopixel_spi.NeoPixel_SPI(..., auto_write=False)`, RGB channel intensity 64.
Original Jetson scripts are not imported, modified or executed. Stop `led.py`,
`led_2.py` and other SPI writers before enabling this output. No pinmux or sudo
changes are performed. SPI startup/writes run on a single-slot daemon LED worker,
not the CAN executor; a stalled optional LED cannot keep CAN commands alive or
block command expiry. Driver errors appear in status and do not enable motion.
Shutdown cleanup is bounded/best effort; physical LED output is not verified here.

## Build and receive-only checks

From the checkout root on the Jetson, after the reviewed CAN interface setup:

```bash
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-select hornet_can
source install/setup.bash
ros2 launch hornet_can vehicle.launch.py
```

The default profile has TX/hardware/protocol/mapping opt-ins false and no voltage
selected. No CAN commands are sent, even if ROS command topics receive messages.
To check sensors and LEDs without creating actuator subscriptions instead:

```bash
ros2 launch hornet_can sensors.launch.py led_enabled:=true
```

The LED driver must be installed in the interpreter actually running the node.
If the Jetson's existing `led.py` environment already imports `board` and
`neopixel_spi`, use that same ROS-capable interpreter. A private environment path
for installing optional driver dependencies without modifying system Python is:

```bash
source /opt/ros/jazzy/setup.bash
/usr/bin/python3 -m venv --system-site-packages "$HOME/.venvs/hornet-bench"
"$HOME/.venvs/hornet-bench/bin/python" -m pip install -e './src/comms/hornet_can[led]'
"$HOME/.venvs/hornet-bench/bin/python" -m hornet_can.sensor_ros --ros-args -p led_enabled:=true
```

Inspect status (includes alarm readings/freshness, LED errors and vehicle state):

```bash
ros2 topic echo /comms/can/status std_msgs/msg/String --once --full-length
ros2 topic echo /sensors/can std_msgs/msg/String --qos-reliability best_effort --once --full-length
```

## Commissioning the TX path — wet setup / independent kill required

Do not run this section for a dry topic-echo check. First confirm the flashed
v0.9 PWM/heartbeat protocol, installed motor order/signs and voltage, and use a
restrained suitable wet setup with a dedicated independent propulsion-kill operator.
Stop all other transmitters, including the electrical monitor in its default
mode. If observing with it, explicitly use `hornet_can_monitor.py --no-tx`.
The per-interface lock excludes this software's bench/vehicle senders, not arbitrary
third-party processes; received control traffic faults the vehicle sender.

Copy `config/vehicle.yaml` to an operator-owned ROS parameter file and select:

- `thruster_voltage_v`: explicit manufacturer table 10/12/14/16/18/20 V. **Never
  inferred from battery/main telemetry.** Tables are open-water feedforward models,
  not measured vehicle calibration.
- Eight verified `thrust_signs`, eight approved `thrust_limits_n`, and PWM limits
  containing 1500 within 1100..1900. Defaults are conservative 2 N and 1400..1600;
  align the controller's outputs with these bounds. Out-of-range values fault,
  not silently clip. Increasing a bound requires vehicle/electrical approval.
- `protocol_confirmed: true` and `mapping_confirmed: true` only after verification.
- Optional `max_active_s`: default `0.0` disables the session duration cap for
  teleop. A positive value up to 120 seconds retains the bounded-run stop.
  Existing operator YAMLs with `60.0` still impose 60 seconds: change that value
  to `0.0`, rebuild/source the updated package and restart the bridge. This does
  not disable per-channel `command_timeout_s` (default .25), `max_skew_s` (.05),
  first complete vector deadline (1 s after READY), or CAN feedback watchdogs.
  The isolated `can_bench` still requires a finite pulse; zero is rejected there.

Only after those checks, opt in explicitly with the vehicle launch's
`enable_tx:=true enable_hardware:=true` and the approved `params_file:=...`.
This starts a **STOPPED** stream: TSTOP asserted, ARM=0, all 1500 us. Physical TX
requires all opt-ins and validated voltage/mapping before the CAN socket is opened.

Services:

- `/comms/can/arm` (`std_srvs/srv/Trigger`): request the neutral acknowledgement
  handshake. Success means accepted, **not READY**. No automatic arming occurs.
- `/comms/can/stop` and `/comms/can/disarm`: latch neutral/stop, require restart.

After a fresh disarmed-neutral ACK, explicit arm waits for armed-neutral ACK with
stop asserted, then neutral release ACK before **READY**. All eight
`/hornet/thruster1..8/cmd_thrust` topics retain `Float64` **newtons**, but acceptance
requires local RMW `received_timestamp` metadata strictly after the READY
system-time boundary. Samples already queued before READY are dropped without
latching; a genuinely new full vector can then run. Callback execution time and
publisher `source_timestamp` are never substitutes for local arrival time.
Missing/zero/invalid/future/expired receipt metadata fails closed, with
`rejected_commands` and `last_command_rejection` in vehicle status. The fixed READY
wall/monotonic clock pair maps arrival times for per-channel expiry and skew;
draining callbacks cannot renew queued commands. A local system/monotonic clock
disagreement greater than 5 ms since READY latches a clock fault. This was verified
with Jazzy's default `rmw_fastrtps_cpp`; an RMW without usable local arrival metadata
cannot command motion. Volatile depth-one QoS is not the freshness gate. These
unstamped messages still cannot prove source acquisition freshness or detect a
command delayed upstream before local middleware receipt. Maintain all eight at
the controller cadence; do not test one live channel using a publisher while
omitting the other seven. No motion commands are provided here.

Frames: 0x010 T1–3, 0x011 T4–6, 0x012 T7–8/ARM/version9 at 50 Hz with one sequence;
0x013 neutral servos accompanies every set. TSTOP 0x000 and Jetson HB 0x070 run at
10 Hz. Zero newtons maps exactly to 1500 us; other values map independently using
T200 data and the configured signs. Applied-sequence feedback is checked.

For temporary thruster-only operation, append `ignore_servo_stale:=true` to the
vehicle launch. Default is false. Only feedback error bit 0x40 becomes advisory;
neutral servo packets are still sent at 50 Hz and never trigger either mechanism.
All thrust freshness, TSTOP, arm/neutral-ACK, version, heartbeat, ACK progress,
transport, scheduler and latched-stop checks remain active. This does not repair
CAN loss and cannot clear an existing fault: restart the bridge explicitly.
`vehicle.configuration.ignore_servo_stale` identifies the selected policy;
`vehicle.error` is the policy-filtered control error, while `vehicle.raw_feedback`
and the RX JSONL retain the original MCU error, including servo-stale. Do not
interpret policy-filtered feedback as evidence of healthy servos. The supplied
thrusters_v0.9 sketch independently gates thrusters and servo freshness; confirm
that it matches the firmware actually deployed before using this opt-in.

Stale/missing/skewed/invalid inputs, heartbeat/ACK loss, scheduler gaps, MCU reboot,
CAN errors, sender conflicts and expiry of an enabled duration cap fault to a latched stop. A
stale channel cannot be hidden by seven fresh ones. No automatic re-arm/reconnect.
Raw receive feedback remains observable even after the control state has latched;
`first_fault` preserves the original offending RX frame. Error classes are named
individually; not every CAN error is labelled bus-off. Best-effort stop frames do
not guarantee physical receipt or stop. Do not reset the interface while moving.

## Verification

Tests use synthetic in-memory CAN and real ROS nodes/services/subscribers, not
physical CAN arbitration/ACK or real thrusters. They exercise neutral handshake,
all eight distinct ROS-to-CAN mappings, command expiry, stale-one-channel stop,
configuration gates, errors/conflicts/locking, advisory thresholds, fake-SPI
failure/stall isolation, raw logs and cleanup. No physical CAN/SPI was opened and
no vehicle hardware was operated. The complete POR/controller mission and physical
kill response still require separate validation; this launch never starts them.
