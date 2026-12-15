# hornet_can — v0.9 receive-first bringup + isolated single/group thruster bench

**The default receiver/bridge still blocks physical TX, including heartbeat and
TSTOP. Separate `can_bench` and `can_vehicle_bridge` entry points permit only
explicitly opted-in physical TX. See `BENCH.md` for the bounded bench path and
[VEHICLE.md](VEHICLE.md) for the stopped-by-default eight-channel vehicle path.**
Neither path is an emergency stop or permission to energize actuators. The application
never configures pinmux, bitrate, network interfaces or root privileges. An
active SocketCAN controller may still ACK received traffic: application RX-only
is **not** hardware listen-only.

## Advisory LEDs and opt-in vehicle TX

The leak pressure revision (0x001, uint16 centi-kPa + uint32 tick) feeds advisory
red flashing below 114 kPa; either battery below 14.8 V feeds blue. Both alternate
red/off/blue/off. Healthy operation flashes green; unknown data or bridge faults
flash amber when no leak/battery alarm is active. Green does not mean armed.
SPI is separately opt-in and runs off the CAN executor.
`can_sensor_bridge` remains receive-only; `can_vehicle_bridge` adds eight distinct
Float64-newton inputs, neutral ACK arming, freshness/feedback guards and CAN output,
with TX disabled by default. No controller or mission is launched automatically.
See [VEHICLE.md](VEHICLE.md) for configuration, safety gates and verification limits.

## Typed receive-only sensor bridge

For receive-only CAN-to-ROS sensor topics, see [SENSORS.md](SENSORS.md).
`ros2 launch hornet_can sensors.launch.py` starts only `can_sensor_bridge`:
assembled raw IMU, MagneticField in tesla, absolute FluidPressure and a separate
same-stamp surface-reference FluidPressure. No thruster subscriptions or arm
services are created; TX gates are forced off. The existing `can_bridge`, CLI,
bench sender and their conservative defaults remain unchanged.
This package has no dependency on temporary localization, mission or controller
code. Consumer-specific wiring belongs in the corresponding integration branch.

## Provenance and scope

The isolated bench accepts startup-only `--thruster N`, exact integer **1..8**,
default **3** for compatibility. It subscribes only to the selected channel and
chosen input mode: `/hornet/thruster{N}/cmd_thrust` (newtons) or
`/comms/bench/thruster{N}/pwm_us` (`--input-mode pwm`). All seven other outputs
remain 1500 µs, including on faults. No runtime selector or all-thruster enable
exists: **stop the old publisher first, then the node before changing N**, then repeat the
neutral/arm/READY handshake. Status reports `selected_thruster` and
`pwm_selected_us`; legacy `pwm_t3_us` is 1500 unless T3 is selected.

Explicit `--thrusters 1 2 3 4` instead selects a frozen group of 2..4 distinct
wire channels from 1..8. It uses **one CAN owner and one shared scalar publisher**
on `/comms/bench/group/cmd_thrust` (Float64 newtons) or, with `--input-mode pwm`,
`/comms/bench/group/pwm_us` (UInt16 microseconds). T5..T8 remain neutral for this
first-four mask. Single/group flags are mutually exclusive; a singleton group
is rejected. Individual topics and inactive-mode input are ignored in group
mode. No four-node workaround, all-channel option or live mask changes exist.
Status adds `selected_thrusters` and truthful eight-element `per_channel_pwm_us`;
`selected_thruster` is null for groups. Stop the old publisher **first**, stop
the node, restart with a new mask and repeat the neutral/arm/READY handshake.
The default 2 s first-nonneutral absolute pulse and shared deadline/fault stop
apply to the whole group; all eight neutralize with TSTOP/ARM=0 on stop/fault.
Limits remain 2 N **per selected thruster** and 1400–1600 µs, **not an aggregate
power limit**. Verify fixture/supply/electrical safety and independent PDB kill
with Elec before powered group operation. Directions/motor numbering require
physical verification; no forward-swimming claim is made. `BENCH.md` contains
exact first-four 1600 µs and 1 N command examples and restart instructions.

Numbering means **wire labels only**: 1/2/3 → A (0x010), 4/5/6 → B (0x011),
7/8 → C (0x012); it does not prove physical connector/motor numbering or signs.
`BENCH.md` includes the full byte mapping and a channel-4-only installation and
operator example (`--thruster 4`, publish only to the corresponding channel-4
topic after READY). Voltage selection and static limits are unchanged.

The base contract is the user-supplied `HORNET_CAN_Software_Notes_v0.9.pdf`
(10 Dec 2026), read in full. Its SHA-256 is:

```text
8a20854f58d93ddab37282cf94a0c916ab365cba62cf9cd199c58651fd5644df
```

The current `/home/km/jetson/hornet_protocol.py` was re-read as a v0.9 PWM
packer reference (SHA-256
`03944c4bf2ce6942f545ce75d121ab522fda845790b584a37dbe01a7dcea3d70`).
Its leak decoder returns raw numeric counts, while its depth decoder still uses
the obsolete millimetre layout; do not reuse that depth decoding. The bridge uses
the separately confirmed pressure layouts below. Earlier signed-centinewton
actuator layouts are not auto-detected. Supplier files, PDF and source CSVs were
not modified or executed; no PDF is redistributed.

The user-confirmed SNS_DEPTH pressure revision below supersedes the PDF's
depth-in-millimetres layout. The subsequently supplied SNS_LEAK protocol photo
supersedes its boolean leak layout: standard ID 0x001, exact DLC 6, little-endian
uint16 centi-kPa followed by uint32 acquisition microseconds, at 50 Hz. Raw
0..65534 converts to Pa by multiplying by 10. Reserved raw 65535 is withheld as
`pressure_pa=None`; its specific firmware invalid/error meaning is unconfirmed.
Neither pressure revision is claimed to come from the v0.9 PDF. Other layouts
are unchanged; the newer MCU sketch alone does not establish their byte packing
without its `Hornet_CAN.h`.

This establishes a **supplied software contract, not the version flashed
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
contract defines a COMM receive layout, omitted by the v0.9 notes. That RX-only
legacy extension is retained explicitly; decoding it grants no transmit rights.

## Supplied receive layouts

`H/h/I/B` below mean little-endian u16/i16/u32/u8. Sequence in IMU vector frames
is **at the end**, not the beginning. Timing has **no status field**.

| Canonical name (ID_ prefix omitted) | ID | DLC | Wire fields / decoded units | Expected Hz |
| --- | --- | --- | --- | --- |
| JETSON_THR_TSTOP | 0x000 | 1 | B; nonzero = stop thrusters | 10 |
| SNS_LEAK | 0x001 | 6 | HI: uint16 centi-kPa (10 Pa/count), uint32 tick_us; pressure_pa, t_us; reserved FFFF withheld as None | 50 |
| JETSON_THR_A / B | 0x010 / 011 | 8 | H3H: sequence, T1–3 / T4–6 PWM microseconds, unsigned | 50 each |
| JETSON_THR_C | 0x012 | 8 | H2HBB: sequence, T7–8 PWM microseconds, ARM bit0, version=9 | 50 |
| JETSON_THR_SERVO | 0x013 | 8 | HHHBB: sequence, reserved=0, reserved=0, servo flags, version=9 | 50 |
| JETSON_ACO_CMD | 0x018 | 2 or 6 | BB: opcode, seq; B/reboot optionally adds I request ID | event |
| SNS_DEPTH | 0x020 | 8 | HHI: absolute pressure, fixed startup baseline (both uint16 centi-kPa = 10 Pa/count), tick_us; pressure_pa, surface_pressure_pa, relative_pressure_pa | 50 |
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
**Acoustics psi sign and magnitude scale remain provisional** in v0.9; no
conversion to SNR or localization claims are made.
The decoder preserves unknown state/error/status/geometry/result values as
numbers rather than mapping them to OK or losing them.

### SNS_DEPTH pressure revision (user-confirmed)

ID **0x020**, standard classic CAN, exact DLC **8**, little-endian:

| Bytes | Type | Meaning |
| --- | --- | --- |
| B0–1 | uint16 | Direct absolute pressure measurement, centi-kPa (0.01 kPa/count) |
| B2–3 | uint16 | Fixed atmospheric baseline measured during the first five seconds at startup, same units |
| B4–7 | uint32 | Sensor timestamp in microseconds, unchanged |

Both pressure counts are multiplied by **10** to expose integer Pascals:
`pressure_pa` (absolute), `surface_pressure_pa` (baseline), and
`relative_pressure_pa = pressure_pa - surface_pressure_pa`. Relative pressure
is derived, not a third wire field, and remains signed (no zero-clamping).
The receiver uses the baseline in each sample rather than assuming standard
atmospheric pressure or caching a baseline across MCU restarts.

Receiver invalid-value policy follows the proposed pressure contract: **0xFFFF**
means unavailable independently for each pressure. An unavailable field becomes
JSON `null`; relative pressure is `null` if either input is unavailable. Firmware
must emit an unavailable baseline until startup calibration finishes and mark
invalid/out-of-range measurements unavailable rather than wrapping. This sentinel
policy still needs confirmation against the MCU packer; no firmware capture or
flashed-board compatibility is claimed. Zero is not treated as an invalid marker.

The old six-byte millimetre packet is now a decode error, not auto-detected or
accepted as padding. The old decoded `depth_m` field is removed. Update firmware
and software together; unrelated CAN layouts and all TX guards are unchanged.
Pressure data reaches the existing dashboard, status snapshots, raw JSONL records,
and optional `/sensors/can` JSON publisher (`publish_can_scalars: true`). The
separate `can_sensor_bridge` entry point now supplies typed pressure/reference
and magnetometer topics; see [SENSORS.md](SENSORS.md) for setup and topic
inspection. MCU ticks remain unsynchronized with Jetson time.

Synthetic example: `69 2b 94 27 78 56 34 12` decodes to absolute **111130 Pa**,
baseline **101320 Pa**, relative **9810 Pa**, and tick **0x12345678**.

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

`config/receive-v09.yaml` is the recommended explicit ROS receive configuration:
`receive-v08.yaml` remains a deprecated filename alias with unchanged sensor
settings; it does **not** select a legacy actuator decoder.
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

## T200 static lookup and safe preview

`hornet_can.thrust_map.T200ThrustMap` is a non-ROS, standard-library-only mapper.
The six Blue Robotics public T200 performance CSVs (September 2019; 10/12/14/
16/18/20 V, 201 rows each) are included unchanged under `hornet_can/data/t200`.
`provenance.json` records attribution, exact original filenames and SHA-256s;
loading verifies the selected CSV hash. Wheel-installed resources are accessed
with `importlib.resources`, never absolute user paths. Force (Kg f) is multiplied
by **9.80665 N/kgf**. This is an approximate static open-water model, **not a
vehicle-calibrated thrust guarantee** (installation, ESCs, flow and supply droop
can differ).

Select `thruster_voltage_v` explicitly from **10,12,14,16,18,20**. No voltage
interpolation, extrapolation, live telemetry fallback or main/battery→thruster
supply association is implemented. A null voltage is fine for receive-only
startup but prevents virtual arm. Actual `thrust_limits_n` are also required for
arm; nulls are **not** inferred from vendor maxima. `thrust_signs` applies once
between controller forces and lookup; verify physical sign/order separately.

Forward and reverse curves are inverted independently. Moving away from 1500,
a cumulative maximum of force magnitude regularizes the small measurement
reversals. Duplicate-force plateaus use the nearest-neutral edge. Exact ±0 N
always maps to **1500 µs**. Nonzero requests interpolate from their direction's
last zero-force/deadband edge to the first positive magnitude, not through
neutral. This intentionally creates a pulse discontinuity around zero; integer
quantization toward neutral can leave tiny requests at the zero-force edge.
The model is piecewise linear between measurements; no polynomial overshoot.

The default PWM envelope is **1400–1600 µs**, the PDF's bench `--limit 100`,
not ±100 N. `pwm_min_us` / `pwm_max_us` may be explicitly widened within
1100–1900 in virtual/offline tests only. Nonfinite inputs and requests beyond
the selected table/PWM envelope are **rejected**, not silently saturated.
`MappingResult` reports requested N, applied/model PWM µs, voltage and
`saturated=false`; a rejected request produces no result. A 25 N request is not
1600 µs and fails with the default bench envelope.

Offline preview (does not import CAN, open any bus, or require ROS):

```bash
# After installing the package in the private environment below:
/path/to/private/hornet-can-venv/bin/python -m hornet_can.thrust_map \
  --voltage 16 --force -1 0 1
```

JSON reports requested N, applied PWM µs, voltage, PWM limits, rejection policy
and source provenance. Any number of forces is allowed for standalone analysis;
the safety/encoder path still requires exactly eight. This CLI has **no CAN
interface option** and sends nothing. It is not an actuator command recipe.

The virtual bridge exposes the same mapping under `status()['mapping']` and
ROS `/comms/can/status` JSON (no third-party interface package): requested and
signed N, eight PWM values, source/voltage, limits and validity. Fault/disarm
invalidates it and reports eight 1500 µs, not a held stale preview. These are
software outputs, not measured ESC pulse feedback. The existing receive-only
`--dashboard` below still shows named RX frames/decoded PWM units and heartbeat
health; no controller or simulator units were changed. ROS execution is untested.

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

## Original receiver/bridge safety and remaining whole-vehicle actuation gates

This section describes only the unchanged original `Safety`/`Bridge` path, not
`can_bench` (**BENCH.md**) or the new explicitly gated `can_vehicle_bridge`
(**VEHICLE.md**). Existing receiver commands/configs remain RX-only; enabling the
vehicle sender requires its separate entry point and opt-ins. The bench does not
use the original bridge's eight-channel subscriptions.

- Startup DISARMED; no automatic rearm/reconnect-to-armed behavior.
- Both safety state machine and transport independently block SocketCAN TX;
  YAML cannot override this. No heartbeat, servo, ACO or TSTOP sender exists.
- Virtual command tests require explicit enable_tx + protocol_confirmed, fixed
  A/B/C IDs `[0x10,0x11,0x12]`, eight actual finite positive per-channel force
  limits, eight signs ±1, explicit static thruster supply voltage, valid timing
  and virtual transport. Sensor/thrust ID collisions are rejected. Version is 9.
- Controller/simulation semantics remain **newtons**. The existing eight
  `/hornet/thruster{1..8}/cmd_thrust` Float64 subscriptions are unchanged.
  Safety checks channel force limits and fresh/coherent complete vectors before
  applying signs and the T200 lookup, then calling `encode_pwm`. No 1 N→1 µs
  shortcut exists. Mapping/envelope failure rejects the **whole** vector and
  latches FAULT rather than clipping an individual thruster.
- `encode_pwm(sequence, pwm_us, ids=..., armed=True)` requires eight Python
  integers (not floats/bools), each 1100–1900; it does not silently clamp.
  Disarmed output is eight **1500 µs**, ARM=0. `encode_forces` is a fail-closed
  migration stub raising ValueError and directing callers to explicit mapping;
  the old int16-newton wire behavior is gone.
- After arm, all eight channels need fresh updates; first-complete-vector
  deadline, per-channel freshness/skew and command period are enforced. Invalid
  commands, stale/skewed vectors and send/receive errors latch FAULT without
  retry/rearm. Float64 arrival timing does not prove coherent acquisition or
  prevent DDS backlog/replay. Python/ROS timing is not a hard real-time watchdog.
- Fault/disarm/shutdown attempts at most one virtual **neutral 1500 µs** vector
  per arm cycle; FAULT remains latched. A failed send is not retried, even for
  neutral. Diagnostics invalidate the old preview on fault/disarm instead of
  holding an apparently valid stale command. Partial sends cannot be undone.
  Neutral/process exit/heartbeat cessation are not a physical stop guarantee.
- Per v0.9, the MCU applies A/B/C atomically only for a matching sequence within
  30 ms. Hardware watchdogs neutralize thrusters after 2 s without heartbeat,
  TSTOP or complete commands; servo expiry is 100 ms. Heartbeat 0x070 is BBH at
  10 Hz (state 1 OK / 3 FAULT). TSTOP nonzero neutralizes **thrusters only**.
  These are supplied firmware requirements, not tested MCU behavior here.
- MCU outputs **resume automatically when frames return**. Software latching,
  reviewed stop ownership, fresh neutral-before-release sequencing, independent
  MCU watchdog verification, actual sign/order/voltage calibration, hardware arm
  acknowledgement and a single-owner sender are required for physical TX.
  The original `Safety`/`Bridge` path has **no heartbeat/TSTOP/servo sender**;
  the new separate vehicle path implements guarded streams as described in
  **VEHICLE.md**. Its existence does not verify MCU watchdogs or actuator readiness.
- The pure servo codec packs zero reserved words, a rising-edge servo1 trigger
  bit0 and held hinge state in bits1–2 (0 STOP / 1 CCW / 2 CW); 3 and other bits
  are rejected. It is not a pair of pulse-width fields and has no send path.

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
synthetic supplied-v0.9 fixtures and no physical-interface argument. IMU smoke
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

No root/network configuration or transmit bench commands are included in this
receive-only invocation. Hardware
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
  config_file:="$PWD/src/comms/hornet_can/config/receive-v09.yaml"
```

`config_file` is an application YAML path, not --params-file. ROS launch/colcon,
Jetson/physical CAN, actual firmware versions/rates, axis mounting/calibration,
MCU reset semantics and actuator response still need their real environments.
No physical access or ROS build is claimed by the virtual/unit verification.