# hornet_can — receive-first bringup skeleton

**Not production-certified, not an emergency stop, and not permission to energize
thrusters. Physical TX is deliberately unsupported in this revision.** No code
configures a network interface, changes bitrate/pinmux, requests root, or sends
an E-stop frame. A SocketCAN socket opened by this application is receive-only
at the application level; this is **not** controller listen-only mode or a
promise that an active CAN controller will not ACK received traffic.

## Confirmed versus proposed

Confirmed project inputs: ROS 2 Jazzy; classic CAN, standard 11-bit IDs,
500 kbit/s, little-endian payloads, at most eight bytes. The confirmed identifier
registry is `hornet_can/registry.py` (`ID_REGISTRY`, immutable name-to-ID map).
**Heartbeat payloads, actual heartbeat periods, and E-stop payload/semantics are
unknown.** The previous `0x501` heartbeat / `0x001` E-stop assumptions are
superseded: `0x501` is UNKNOWN; `0x01` is the confirmed leak ID, NOT E-stop.

| Confirmed name | ID | Confirmed name | ID |
| --- | --- | --- | --- |
| ID_JETSON_THR_ESTOP | 0x00 | ID_SNS_LEAK | 0x01 |
| ID_JETSON_THR_A | 0x10 | ID_JETSON_THR_B | 0x11 |
| ID_JETSON_THR_C | 0x12 | ID_JETSON_THR_SERVO | 0x13 |
| ID_JETSON_ACO_CMD | 0x18 | ID_SNS_DEPTH | 0x20 |
| ID_SNS_IMU_ACC | 0x21 | ID_SNS_IMU_GYR | 0x22 |
| ID_SNS_MAG | 0x23 | ID_SNS_HALL | 0x24 |
| ID_SNS_IMU_TIME | 0x25 | ID_ACO_PINGER | 0x40 |
| ID_ACO_SNR | 0x41 | ID_ACO_COMM (**reserved**) | 0x42 |
| ID_ACO_BEARING | 0x43 | ID_POWER_VI1 | 0x50 |
| ID_POWER_VI2 | 0x51 | ID_JETSON_HEARTBEAT | 0x70 |
| ID_THR_HEARTBEAT | 0x71 | ID_SNS_HEARTBEAT | 0x72 |
| ID_ACO_HEARTBEAT | 0x73 | ID_POWER_HEARTBEAT | 0x74 |

Names do **not** confirm packing, health flags, sequence semantics, firmware
watchdog behavior or actual per-thruster limits. Those remain proposals requiring
MCU/electrical-team sign-off. `config/bringup.yaml` deliberately keeps the
**proposed codec** `sensor_ids`/`thrust_ids` and limits null, independently of the
complete monitoring registry, with `enable_tx`, `protocol_confirmed`,
`heartbeat_layout_confirmed` and `sensor_protocol_confirmed` all false. The
monitor needs none of those flags. Default is `socketcan` / `can0`, raw receive
and logging only. Proposed codec test IDs (0x210..212 / 0x301..303) are synthetic;
heartbeat smoke IDs are confirmed but its payloads and receive times are synthetic.
Changing a YAML flag does not constitute hardware or protocol verification.

### Proposed wire formats (not a firmware specification)

Every multi-byte field is little-endian. No CAN FD, RTR, extended or error frame
is accepted by the IMU decoder; all remain visible in raw logs. Data and DLC
must both be exactly eight for each IMU part.

| Role | DLC | Proposed fields in byte order |
| --- | --- | --- |
| thrust part A | 8 | sequence u16; force 1, 2, 3 i16 |
| thrust part B | 8 | sequence u16; force 4, 5, 6 i16 |
| thrust part C | 8 | sequence u16; force 7, 8 i16; flags u8; version u8 |
| IMU ACCEL | 8 | acquisition sequence u16; ax, ay, az i16 |
| IMU GYRO | 8 | same sequence u16; gx, gy, gz i16 |
| IMU TIMING | 8 | same sequence u16; acquisition tick_us u32; status u16 |

Thrust proposal: signed force in 0.01 N; nearest-even Python rounding, no
clipping, finite and configured-limit checks **before** packing, no integer
overflow. A command is also rejected if nearest-even quantization would exceed
its configured limit; it is never silently rounded upward past that limit.
Version = 1. Thrust flags bit 0 = armed; other bits zero. Frames A/B/C
must be atomically staged and applied by the MCU only after a complete matching
sequence, with a short firmware timeout — **MCU support is not implemented or
verified here**. Partial CAN sends cannot be undone by this application.

There is **no heartbeat or E-stop encoder, service, sender, or guessed payload**.
The obsolete virtual heartbeat sender has been removed rather than moving its
unconfirmed payload to a newly confirmed ID. `heartbeat_layout_confirmed` remains
an accepted legacy config key, false by default, but enables no sender.

IMU proposal only: acceleration 8192 LSB/g and angular velocity 65.5 LSB/(deg/s),
converted using 9.80665 m/s²/g and radians/second. MCU must confirm full-scale
settings, calibration, signs, mounting/axis mapping and status semantics.
`status` is opaque metadata, not an implemented health mask. Decoder only runs
with a complete valid sensor ID set and `sensor_protocol_confirmed: true`.
Depth and leak are intentionally **undecoded TODOs**: no guessed layout, no
fabricated sensor output or pressure/depth conversion. Agree depth units,
positive-down convention, timestamp and a suitable stamped message before
adding `/sensors/depth` (do not call depth a `FluidPressure` measurement).

## Safety state machine and remaining hazards

- Starts DISARMED, never auto-arms, never restores armed state on restart.
- Arm is rejected unless `enable_tx` and `protocol_confirmed` are literal true,
  all three thrust IDs are valid/distinct/nonreserved, all eight actual positive
  limits are configured, timing is valid, and interface is **virtual**.
  Config validation also rejects sensor/thrust ID collisions.
- **SocketCAN arm and every physical send are independently blocked**, even
  with flags true. Hardware arm acknowledgement/MCU acknowledgement and a
  verified physical mode do not exist. There is no config override for this.
- Arm clears all eight channels. All must receive a new local update after
  arm before any nonzero vector. Local monotonic per-channel freshness and
  maximum receipt-time skew must pass. First complete vector is allowed during
  the initial command-timeout grace period; missing channels after it fault.
- Commands remain eight independent `Float64` messages, not an atomic producer
  transaction. Skew checks do **not** prove common acquisition time. Float64
  has no source timestamp/sequence: DDS backlog or upstream replay can appear
  fresh at local receipt. A stamped/coherent producer contract is a TODO.
- Invalid/nonfinite/out-of-limit commands, stale/skewed vectors, send failure,
  or receive failure latch FAULT. No retry loop, automatic recovery or re-arm
  in FAULT. Restart creates a new **disarmed** session, not automatic recovery.
- Thrust application scheduling is bounded by `command_period_s` (default
  0.02 s), independently of receive polling. Python/ROS timers
  are not hard real-time watchdogs. Firmware must independently time out thrust.
- Disarm/shutdown may attempt **one** zero vector per armed session, only in
  verified virtual TX scope; at most three sends, stopping on the first send
  error. Repeated disarm does not blindly retry it. FAULT remains latched.
  Zeros, heartbeat cessation and process exit are not a physical stop guarantee.
  Fault does not automatically send zeros/retry a failed vector. Use an
  independently verified physical E-stop and MCU watchdog before actuation.

## IMU timing and publication contract

Samples are assembled by sequence with a bounded pending map and expiration
from the first part (defaults 32 sequences / 0.025 s). Reordered parts may
complete; duplicate parts do not replace stored data. Only complete, forward
sequences publish once. Missing samples increment gap counts; duplicates/old
sequences are rejected using modulo-u16 half-range ordering. Late frames do
not refresh the expiration of a pending sample. Expiration runs on incoming
frames, so an idle map can retain expired entries until the next receive, but
cannot grow without bound or publish idle repeats.

At a proposed 200 Hz, each completed sample produces exactly one publication;
a polling timer does not republish the last reading. `/sensors/imu` is
`sensor_msgs/Imu`, `imu_link`, SI units, orientation unavailable
(`orientation_covariance[0] = -1`); all-zero acceleration/gyro covariances mean
unknown, not zero noise. Axis transformation is not implemented.

Header stamp is **host system-wall receipt/readout time of the final part**,
approximate and potentially delayed by driver/OS queues, **not acquisition
accuracy**, not kernel timestamp mapping, and not ROS simulated time.
`/sensors/imu/can_metadata` (`std_msgs/String`, JSON) preserves raw `tick_us`,
sequence/status, gap, tick delta, host monotonic receipt time and
`receive_wall_ns`, labeled `host_system_receive_approximate`. Topics are not
atomically delivered; correlate metadata using its receive stamp, not arrival
order alone. Raw logger also preserves the python-can bus timestamp separately.

u32 tick delta accepts forward steps across wrap; zero/backward/half-range
jumps are flagged as discontinuities, never silently mapped to host time.
**Wrap versus reboot is inherently ambiguous without a boot ID**: some resets
can resemble forward wrap. No absolute tick epoch, synchronization, drift
estimator, acquisition-age rejection or absolute stale-sample guarantee is
implemented. Sensor sequence reset may be rejected as old; explicitly restart
the disarmed receiver after investigating firmware reset rather than silently
resynchronizing into potentially stale data. Request a boot counter and agreed
reset/status semantics from MCU firmware.

## Raw logging and diagnostics

Every frame delivered by `recv` is enqueued **before** decode/filtering,
including unknown IDs, malformed lengths, FD/RTR/extended/error frames. Unique
UTC/UUID run directories contain `rx.jsonl`: host wall/monotonic ns, bus
timestamp, ID, DLC, hex data, flags, `message_name`, `team`, and `reserved`.
Team is the exact name prefix: JETSON, THR, SNS, ACO, POWER, or UNKNOWN.
Names apply only to standard classic CAN data frames; extended/RTR/error/FD
frames with the same low ID are UNKNOWN, never falsely attributed to a board.
Malformed DLC/data remains raw logged (a known classic data ID can still be
named, but cannot update liveness). A bounded asynchronous queue keeps
filesystem writes off the receive path. It drops rather than blocking when
full. `queued`, `written`, `dropped`, `errors`, last error and shutdown timeout
are observable in CLI JSON reports and `/comms/can/status` JSON; ROS warns on
log loss/errors or FAULT. Rx errors and assembly drops/gaps have counters too.

Logging is best effort, not lossless: OS/driver drops before recv cannot be
counted here. Shutdown drain has a bounded wait; storage stalls can lose data.
No disk rotation/retention/fsync policy is implemented: monitor storage and
session counters, archive runs, and stop before filling the Jetson filesystem.

## Heartbeat receive dashboard (no payload decoding)

The nested `heartbeat` object in `Bridge.status()` is also published unchanged
by the existing ROS `/comms/can/status` adapter. It observes only other boards:
Thruster `0x71`, Sensor `0x72`, Acoustics `0x73`, Power `0x74`. Jetson `0x70`
and every other ID remain raw logged, but do not count as an other-board heartbeat.
Only standard classic CAN **data** frames with integer DLC 0..8 and exact
`len(data) == dlc` count. Unknown heartbeat payloads of every length 0..8 are
accepted; repeated identical bytes still count. Nothing interprets payload health.

- `NEVER_SEEN`: no valid heartbeat in this process session; age is null, not zero.
- `RECEIVING`: last host monotonic receipt age is <= the configured threshold.
- `TIMED_OUT`: age is strictly greater. A valid next frame returns to RECEIVING;
  this is observational recovery, not arming or a safety decision.
- Each board includes last-seen monotonic seconds, `age_s`, count, latest opaque
  `payload_hex`, DLC, DLC-change count, observed Hz, and maximum receive gap.
- Hz is **entire-session `(count-1)/(last-first)`**, not configured frequency or
  a rolling estimate. It is null until a positive time span exists. It includes
  resumed-stream gaps in its denominator, but does not decay while idle; read
  `age_s` separately. `max_gap_s` is null until two frames and includes the full
  inter-receipt gap on recovery. An ongoing gap is represented by age, not max gap.
- Invalid frames and invalid/regressing clock inputs have separate monitor
  counters; ignored valid non-heartbeat traffic is counted too. All rejected
  frames still go to raw logging before monitor filtering. Invalid/nonfinite
  timing/boolean config values are rejected. JSON uses null, never NaN/infinity.

`heartbeat_timeout_s: 2.0` is a **provisional observation threshold**, NOT a
confirmed firmware period, payload-health claim, or safety watchdog. Optional
`heartbeat_timeouts_s` overrides use exact other-board names, for example:

```yaml
heartbeat_timeout_s: 2.0
heartbeat_timeouts_s:
  ID_SNS_HEARTBEAT: 3.0
```

`--heartbeat-timeout 2` overrides the global threshold; named config overrides
still take precedence. `--dashboard` prints human board names/IDs, state, age,
Hz, maximum gap, count, payload/DLC, raw-log path and loss/error counters.
A TTY redraws once per second; redirected/non-TTY output appends plain snapshots
with **no ANSI**. Timeout ages advance on reports even with no incoming traffic.
Without `--dashboard`, existing session-start/status/session-end JSON reports
remain, with an additive nested heartbeat field. The CLI forcibly disables
**all TX flags and the proposed sensor decoder**, even with a custom config;
there is no CLI transmit or arm option.

## Run without ROS (no physical interface required)

From the repository root, create a private venv (do not install globally):

```bash
python3 -m venv /path/to/private/hornet-can-venv
/path/to/private/hornet-can-venv/bin/pip install -e ./src/comms/hornet_can pytest
cd src/comms/hornet_can
/path/to/private/hornet-can-venv/bin/python -m pytest tests -q
/path/to/private/hornet-can-venv/bin/python -m hornet_can.virtual_smoke --samples 40
/path/to/private/hornet-can-venv/bin/python -m hornet_can.heartbeat_smoke
```

The new `heartbeat_smoke` accepts only `--log-directory`, never an interface
or physical channel. It uses the confirmed IDs with **synthetic opaque payloads**
and deterministic synthetic receive times to exercise never-seen, receiving,
timeout, recovery, unchanged bytes, DLC changes, ignored own heartbeat,
unknown/obsolete IDs and extended/malformed rejection. It reads back JSONL and
asserts 11 RX/log records, 8 named + 3 UNKNOWN, 6 accepted other-board heartbeats,
and zero receiver TX, printing those verified counts as JSON. No synthetic byte
from this demo can be sent to SocketCAN.

The existing codec smoke uses **only python-can's in-memory `virtual` interface**, a unique named
bus, synthetic reordered/duplicate/unknown/malformed frames and 200 Hz target
acquisition cadence. It creates no SocketCAN/vcan link, needs no kernel module,
root or actuator, and checks sample count, raw logs and zero receiver TX. Virtual
CAN does not model physical arbitration, bus load, ACK, wiring or MCU behavior.
The pytest suite additionally exercises real in-memory virtual command sends,
latched send/receive errors, frame masks, bounded logging and pure codecs.
python-can is optional for importing/testing `core`, `sensor` and `safety`.
Full integration/CLI needs python-can and PyYAML; ROS is not required.

Receive/log only on an **already provisioned** `can0` (no send path in this CLI):

```bash
python -m hornet_can.cli --config config/bringup.yaml --seconds 30
# Or an empty in-memory receive/log session; separate processes do not share it:
python -m hornet_can.cli --interface virtual --channel hornet_bringup --seconds 1
```

CLI forcibly disables all TX flags even when passed a TX-enabled test config.
It prints session path/status/counters and exits nonzero on receive/log errors.
Use Ctrl-C for a clean bounded log drain. No `cansend` recipes are provided.

### Exact Orin receive-only command (no ROS required)

Assuming the checkout is `$HOME/HornetXII_comms`, install into a private venv:

```bash
cd "$HOME/HornetXII_comms"
python3 -m venv "$HOME/.venvs/hornet-can"
"$HOME/.venvs/hornet-can/bin/python" -m pip install -e ./src/comms/hornet_can
"$HOME/.venvs/hornet-can/bin/python" -m hornet_can.cli \
  --interface socketcan --channel can0 --dashboard --heartbeat-timeout 2 \
  --seconds 30 --log-directory "$HOME/hornet-can-logs"
```

**External prerequisites:** the operator/hardware team must already have set up
Orin pinmux/controller/transceiver, correct wiring/termination, permissions and
SocketCAN `can0` up at the agreed classic-CAN bitrate (project input: 500 kbit/s).
This package performs no privileged setup or network configuration. Review the
hardware checklist below first, keep actuators isolated, and decide externally
whether controller listen-only is required. **Application RX-only does not mean
hardware listen-only: an active controller may still ACK bus traffic.** This
command is documented for the Orin; hardware execution is not claimed here.

## ROS 2 Jazzy adapter

Prerequisites: the normal project ROS environment, `rclpy`, `sensor_msgs`,
`std_msgs`, `std_srvs`, python-can and PyYAML (see `package.xml`). This package
does not install or provision the host automatically.

```bash
# From workspace root after sourcing the operator's Jazzy environment:
colcon build --packages-select hornet_can
source install/setup.bash
ros2 launch hornet_can bringup.launch.py
# config_file:=/absolute/path/to/reviewed.yaml is an application-config path,
# not --params-file; default config remains receive-only.
```

Subscriptions: `/hornet/thruster1/cmd_thrust` through
`/hornet/thruster8/cmd_thrust`, `std_msgs/Float64` force in N, queue depth 1.
Services: `/comms/can/arm` and `/comms/can/disarm`, `std_srvs/Trigger` (arm can
succeed only in explicitly enabled virtual tests). IMU/metadata use sensor QoS;
status is `/comms/can/status`, `std_msgs/String`. Config is loaded once, no
runtime parameter mutation/reconfiguration. Single-threaded ROS executor owns
safety updates. The polling timer drains a bounded batch without duplicate
sample publication. Physical application TX and time synchronization remain
unsupported; controller ACK/listen-only behavior is externally configured.

## Before the Jetson physical receive session

Have the responsible hardware/firmware owners confirm, in writing:

1. Carrier/controller/transceiver availability, pinmux, CAN voltage levels,
   connector pinout, grounding/isolation, bus topology, termination and power
   sequencing. Do not connect logic-level pins directly to CAN-H/CAN-L.
2. Operator-provisioned `can0` really is classic 500 kbit/s, standard IDs;
   whether controller listen-only is required, and appropriate bus/error
   monitoring. Application receive-only does not configure listen-only.
3. Final noncolliding ID map, exact DLC, units/scaling, force sign/order,
   thrust clamps, axis mapping, sample coherence and sequence/tick reset rules.
4. E-stop's real electrical path/payload/latching/release rules and heartbeat
   payload/watchdog timing. Reserved ID alone is insufficient to implement it.
5. MCU atomic multi-frame commit, missing-part timeout, stale-command watchdog,
   hardware arm acknowledgement and an independent de-energization procedure.
6. A receive-only capture with actuators isolated, reviewed raw logs/counters,
   then a separately reviewed physical-TX implementation. This revision cannot
   arm SocketCAN and is not the implementation for that later test.

## Verification limits

Standalone tests and real python-can virtual integration are runnable here.
ROS field conversion is unit-tested without ROS; manifest/config contracts are
checked. ROS 2 launch, colcon, Jetson hardware, physical CAN, actual sensor
rates/axes, firmware interoperability and thruster response require their real
environments and are **not** established by these tests. Package maintainer
contact/license are explicit placeholders pending project ownership review.
