# hornet_can — v0.8 receive-first bringup

**Physical application TX is unsupported, including heartbeats and TSTOP. This
is not an emergency stop or permission to energize actuators.** The application
never configures pinmux, bitrate, network interfaces or root privileges. An
active SocketCAN controller may still ACK received traffic: application RX-only
is **not** hardware listen-only.

## Provenance and scope

The receive contract is the supplied `/home/km/jetson/hornet_protocol.py`, headed
“HORNET XII CAN protocol v0.8”, together with `README_JETSON.txt`,
`thr_watch.py`, `aco_control.py`, `hornet_can_monitor.py` and
`FULL_STACK_OPERATING_v0.8.pdf` (10 Dec 2026). They were read as data; no original
was modified or run. The setup script is deliberately not imported, copied or
executed: it writes raw hardware registers. Protocol-source SHA-256:

```text
e9ce50b7f36a58d5b4bfee442e6f5a14afcb646a233ec3ca2a1614bfcb4d9698
```

This establishes a **supplied electrical-test contract, not the version flashed
on any running board**, verified timing, calibrated axes, or powered-actuation
readiness. Every RX JSONL record and status report labels that provenance.
Classic CAN, standard 11-bit IDs, 500 kbit/s, little-endian fields, maximum eight
payload bytes. `registry.py` is the immutable canonical identifier registry;
`protocol.py` holds pure receive layouts/scales. No sender from the supplier
monitor or command-retry logic is reproduced.

Canonical names match the supplier's `ID_*` constants. Compatibility aliases
remain importable, but are excluded from the registry/log names:

- `ID_JETSON_THR_ESTOP` → `ID_JETSON_THR_TSTOP` (0x000).
- `ID_ACO_PINGER` → `ID_ACO_AZIMUTH` (0x040).
- `ID_ACO_SNR` → `ID_ACO_MAGNITUDE` (0x041).

**TSTOP neutralizes thrusters only; servos can still move.** It is not a global
E-stop. 0x001 is leak, not E-stop; obsolete 0x501 is UNKNOWN. ID 0x042 remains
marked reserved in the original ID map even though the supplied v0.8 Python
contract defines a COMM receive layout. Decoding it grants no transmit rights.

## Supplied receive layouts

`H/h/I/B` below mean little-endian u16/i16/u32/u8. Sequence in IMU vector frames
is **at the end**, not the beginning. Timing has **no status field**.

| Canonical name (ID_ prefix omitted) | ID | DLC | Wire fields / decoded units | Expected Hz |
| --- | --- | --- | --- | --- |
| JETSON_THR_TSTOP | 0x000 | 1 | B; nonzero = stop thrusters | 10 |
| SNS_LEAK | 0x001 | 5 | BI: leak bool, tick_us | 1 |
| JETSON_THR_A / B | 0x010 / 011 | 8 | H3h: sequence, T1–3 / T4–6; 0.01 N/count | 50 each |
| JETSON_THR_C | 0x012 | 8 | H2hBB: sequence, T7–8, flags, version | 50 |
| JETSON_THR_SERVO | 0x013 | 8 | HHHBB: sequence, pulse1_us, pulse2_us, trigger flags, version | 50 |
| JETSON_ACO_CMD | 0x018 | 2 or 6 | BB: opcode, seq; B/reboot optionally adds I request ID | event |
| SNS_DEPTH | 0x020 | 6 | HI: mm (FFFF invalid → null), tick_us; depth_m | 50 |
| SNS_IMU_ACC | 0x021 | 8 | 3hH: ax/ay/az, sequence; 8192 LSB/g | 200 |
| SNS_IMU_GYR | 0x022 | 8 | 3hH: gx/gy/gz, sequence; 65.5 LSB/(deg/s) | 200 |
| SNS_MAG | 0x023 | 8 | 3hH: mx/my/mz, sequence; 0.25 mG/count | 50 |
| SNS_HALL | 0x024 | 6 | hI: field, tick_us; 0.0025 mT/count | 10 |
| SNS_IMU_TIME | 0x025 | 6 | IH: tick_us, sequence | 200 |
| ACO_AZIMUTH | 0x040 | 8 | HBBI: 0.1 degrees/count, status, ping_seq, tick_us | event |
| ACO_MAGNITUDE | 0x041 | 5 | IB: magnitude, ping_seq | event |
| ACO_COMM (reserved map entry) | 0x042 | 6 | BBI: bit, seq, tick_us | event |
| ACO_BEARING | 0x043 | 8 | IhBB: serial, psi, geometry, version; 0.01 degrees/count; -32768 unavailable | event |
| POWER_VI1 | 0x050 | 8 | HhHh: battery1 V/I, battery2 V/I | 20 |
| POWER_VI2 | 0x051 | 4 | Hh: main V/I | 20 |
| JETSON_HEARTBEAT | 0x070 | 4 | BBH: state, error, uptime_s | 10 |
| THR_HEARTBEAT | 0x071 | 4 or 8 | BBH; optional HBB: applied_seq, output flags, incomplete_sets | 10 |
| SNS_HEARTBEAT | 0x072 | 4 | BBH | 10 |
| ACO_HEARTBEAT | 0x073 | 4, 7 or 8 | BBH; optional BBB: last opcode, command seq, result | 10 |
| POWER_HEARTBEAT | 0x074 | 1 | FF = alive; other byte → alive=false | 20 |

Power scaling: unsigned voltage ×0.00125 V and signed current ×0.002 A.
Azimuth is 0° straight down, 90° horizontal; psi is 0° forward, positive toward
port, per supplied source, **not a TF transform or localization measurement**.
The decoder preserves unknown state/error/status/geometry/result values as
numbers rather than mapping them to OK or losing them.

### Explicit length/padding policy

The supplier helper uses minimum lengths; this receiver intentionally uses the
exact forms above. ACO heartbeat DLC 8 allows one uninterpreted trailing padding
byte after its complete seven-byte extension. No other padding is accepted.
Partial extensions (THR 5–7; ACO 5–6), truncated payloads, unrelated six-byte ACO
commands and classic payloads >8 bytes are decode errors, not partial success.
For ACO reboot, the legacy two-byte opcode/sequence is observable; six-byte form
additionally exposes request_id. No command is sent or acknowledged by this
receiver. Data length must match DLC. FD, RTR, extended and error frames are
always raw only, even if their low identifier matches a known signal.

### Heartbeat semantics versus liveness

Other-board monitoring covers 0x071–074, never our own 0x070. `state` at the
monitor level is **NEVER_SEEN / RECEIVING / TIMED_OUT**, independent of the
nested `decoded` payload state (BOOTING / OK / WARNING / FAULT or unknown number).
A syntactically valid classic frame with matching DLC 0–8 refreshes *receipt*
even when the semantic payload has the wrong length; it then has `decoded:null`
and `decode_error`, not invented health. Malformed DLC/type does not refresh
receipt. Thus RECEIVING with payload FAULT or Power alive=false is possible and
intentional. A BOOTING Acoustics board may simply be calibrating/waiting.

THR error bits are Jetson heartbeat lost (01), thrust stale (02), stopped due to
TSTOP/missing TSTOP/Jetson FAULT (04), version mismatch (08), no Power frames
(10), disarmed (20), servo frames stale (40). All seven are independently
reported in `problems`; numeric `error` retains unknown bits. Extended THR output
bits 0/1/2 report running/servo1/servo2, plus applied sequence and incomplete sets.
These reports are observations, not a verified hardware arm acknowledgement.

ACO error byte is a **numeric code**, not THR's bitmask: 3 ADC fault, 4 capture
fault, 5 CAN TX fail, 6 idle/waiting for g, 7 calibrated/waiting for r. Its
extension carries last_cmd, last_cmd_seq, and last_cmd_result (accepted/rejection/
no-change). An echoed command/result is distinct from completion of calibration
or transition to run; there is no local ACK/retry/actuation implementation.

Timeout defaults to 2 s, configurable globally (`heartbeat_timeout_s` or CLI
`--heartbeat-timeout`) and per other-board canonical name (`heartbeat_timeouts_s`).
It is a provisional receive-observation threshold, **not a firmware watchdog**.
The supplied expected Hz are displayed separately from entire-session observed
`(count-1)/(last-first)`; null until defined. Observed Hz does not decay while
idle: read `age_s`. `max_gap_s` includes recovery gaps; current age is separate.
Repeated bytes count. Receipt after timeout restores RECEIVING, never arms.

## Configuration and ROS publication

`config/bringup.yaml` equals runtime defaults: application RX-only, multipart IMU
publication **off**, known sensor IDs `[0x21, 0x22, 0x25]`, thrust IDs/limits null.
Pure scalar/heartbeat decoding and logging work regardless of the IMU toggle.
`heartbeat_layout_confirmed` is a legacy accepted flag that enables no sender.

`config/receive-v08.yaml` is the recommended explicit ROS receive configuration:
`sensor_protocol_confirmed:true` enables the **supplied contract**, not a claim
that running firmware was checked; `publish_can_scalars:true` enables optional
`/sensors/can` (`std_msgs/String`, JSON). Physical TX stays blocked. The standalone
CLI intentionally forces multipart IMU publication off even with this config;
its scalar decoding/dashboard/logging still operate. This avoids interpreting
CLI activity as ROS publication. To publish IMU, launch ROS with this config.

The ROS adapter publishes one `/sensors/imu` (`sensor_msgs/Imu`) per complete
forward sample. SI conversion uses 9.80665 m/s² per g and radians per second.
`imu_frame_id` is configurable (default imu_link). No axis sign guesses, TF,
pressure conversion, depth odometry or sensor fusion changes are made.
Orientation is unavailable (`orientation_covariance[0]=-1`), not measured
identity. Acceleration/gyro covariance zeros denote unknown covariance.

IMU parts are joined by u16 sequence with bounded pending capacity 32 and
first-part expiry 25 ms. Reordering is allowed; duplicate parts never replace
stored data; complete samples publish once. Half-range ordering rejects old/
replayed sequence values and counts gaps across wrap. Missing/expired parts
do not publish. Expiry is checked on incoming frames, so idle expired entries
may remain resident until another frame, but memory stays bounded. No automatic
reset/resync accepts a board reboot as fresh data: investigate, then explicitly
restart the disarmed receiver. u32 tick differences wrap correctly; zero,
backward or half-range jumps count as discontinuities. Wrap versus reboot is
ambiguous without a boot ID.

**MCU-to-host clock mapping is NOT implemented.** IMU header stamp is approximate
host system-wall readout time of the final part, possibly delayed by queues,
not synchronized acquisition time or ROS simulated time. Metadata topic
`/sensors/imu/can_metadata` preserves raw tick_us, sequence, gap, tick delta,
monotonic receipt and receive_wall_ns. No fabricated status field exists.
Correlate topics by the receipt stamp, not just arrival order. Optional
`/sensors/can` preserves decoded scalar units, raw bytes/flags, provenance,
MCU ticks if present, host wall/monotonic times and the approximate time label.
It does not invent pressure/depth poses or claim absolute acquisition freshness.

ROS status `/comms/can/status` is JSON. Eight existing Float64 force subscriptions
and arm/disarm Trigger services remain; arming is possible **only for explicitly
enabled in-memory virtual tests**. Config loads once; no runtime reconfiguration.

## Logging and bounded diagnostics

Every delivered frame is retained in the logging path, including unknown,
malformed, FD/RTR/extended/error frames. Unique UTC/UUID sessions contain
`rx.jsonl` with raw bytes, ID, DLC, flags, bus timestamp, host times,
message_name/team/reserved, decoded/decode_error and protocol_provenance.
Only classic standard data frames receive known names; malformed-length classic
frames may be named but not semantically decoded. Snapshot cache tracks only
known IDs (maximum registry size); arbitrary unknown traffic cannot grow it.
Per-poll decoded events are bounded by rx_batch_size. Latest receive age,
expected/observed Hz and decoded fields are exposed for received known IDs;
absence of a scalar row is **not** a health assessment.

Logging is best effort, not a flight recorder: bounded asynchronous queue,
nonblocking drop on full, queued/written/dropped/errors/shutdown_timeout counters
and last error. Shutdown drain waits at most two seconds. Driver/OS loss before
recv is unobservable here; no fsync/rotation/retention policy is provided. Monitor
storage and counters. Dashboard shows separate liveness and decoded status,
expected/observed rates and errors. TTY redraws; non-TTY appends without ANSI.

## Safety and remaining actuation gates

- Startup DISARMED; no automatic rearm/reconnect-to-armed behavior.
- Both safety state machine and transport independently block SocketCAN TX;
  YAML cannot override this. No heartbeat, servo, ACO or TSTOP sender exists.
- Virtual command tests require explicit enable_tx + protocol_confirmed, three
  distinct nonreserved thrust IDs, eight actual finite positive per-channel
  force limits, valid timing and virtual transport. Sensor/thrust ID collisions
  are rejected. Protocol version in C byte 7 is **8**, not the old proposal 1.
- Virtual force packing uses nearest-even centinewtons and supplier ±100 N
  protocol clipping. Actual configured force limits are independently enforced
  before packing, including quantization overshoot; the protocol cap is **not**
  an actual thruster rating or permission to choose 100 N limits.
- After arm, all eight channels need fresh updates; first-complete-vector
  deadline, per-channel freshness/skew and command period are enforced. Invalid
  commands, stale/skewed vectors and send/receive errors latch FAULT without
  retry/rearm. Float64 arrival timing does not prove coherent acquisition or
  prevent DDS backlog/replay. Python/ROS timing is not a hard real-time watchdog.
- Disarm/shutdown attempts at most one virtual zero vector per session; FAULT
  remains latched. Partial sends cannot be undone. Firmware atomic apply,
  independent expiry, actual output calibration/sign/order and hardware arm
  acknowledgement are not implemented/verified here. Zeros/process exit/
  heartbeat cessation are not a physical stop guarantee.

The supplied monitor **defaults to transmitting heartbeat and TSTOP**. Any
separately reviewed observer use of it requires `--no-tx`; maintain a single
control owner. This package never launches it. Do not automate the supplier's
powered bench sequence or raw-register setup as automatic bringup. Have an
independent de-energization procedure; TSTOP does not stop servos.

## Hardware-free verification

From the repository root (private venv, no global install):

```bash
python3 -m venv /path/to/private/hornet-can-venv
/path/to/private/hornet-can-venv/bin/pip install -e ./src/comms/hornet_can pytest
cd src/comms/hornet_can
/path/to/private/hornet-can-venv/bin/python -m pytest tests -q
/path/to/private/hornet-can-venv/bin/python -m hornet_can.virtual_smoke --samples 20
/path/to/private/hornet-can-venv/bin/python -m hornet_can.heartbeat_smoke
```

Smokes use **only python-can's in-process virtual backend**, unique bus names,
synthetic supplied-v0.8 fixtures and no physical-interface argument. IMU smoke
uses actual 0x021/022/025 layouts, reorder/duplicate/invalid frames, verifies
20 complete samples / 65 read-back JSONL records / zero receiver TX. Heartbeat
smoke verifies NEVER_SEEN→RECEIVING→TIMED_OUT→RECEIVING, semantic THR/ACO/Power
forms, 11 RX/read-back records (8 named, 3 UNKNOWN), six accepted other-board
receipts and zero receiver TX. Deterministic heartbeat receive times are
synthetic. Virtual tests do not establish physical arbitration, load, ACK,
wiring, MCU watchdog behavior, running firmware or sensor accuracy.

## Receive-only operator commands

On an **externally provisioned** classic 500-kbit/s can0, with actuator power
isolated and the hardware owner's review:

```bash
cd "$HOME/HornetXII_comms"
python3 -m venv "$HOME/.venvs/hornet-can"
"$HOME/.venvs/hornet-can/bin/python" -m pip install -e ./src/comms/hornet_can
"$HOME/.venvs/hornet-can/bin/python" -m hornet_can.cli \
  --interface socketcan --channel can0 --dashboard --heartbeat-timeout 2 \
  --seconds 30 --log-directory "$HOME/hornet-can-logs"
```

No root/network configuration or transmit bench commands are included. Hardware
owners must establish controller/transceiver/pinmux, safe voltage levels,
wiring/grounding/termination, power sequencing, permissions and whether actual
controller listen-only is required. Never attach logic pins to CAN-H/CAN-L.
CLI exits nonzero for receive/log errors; Ctrl-C gives bounded log shutdown.

ROS environment (not verified by pure Python tests):

```bash
# From workspace root, after sourcing the operator's ROS 2 Jazzy environment:
colcon build --packages-select hornet_can
source install/setup.bash
ros2 launch hornet_can bringup.launch.py \
  config_file:="$PWD/src/comms/hornet_can/config/receive-v08.yaml"
```

`config_file` is an application YAML path, not --params-file. ROS launch/colcon,
Jetson/physical CAN, actual firmware versions/rates, axis mounting/calibration,
MCU reset semantics and actuator response still need their real environments.
No physical access or ROS build is claimed by the virtual/unit verification.
