# Isolated single-thruster bench — deliberate physical-TX exception

`can_bench` / `python -m hornet_can.bench_ros` is a **separate** sender, not a flag
that unlocks the original `Safety`, `Bridge`, receiver, or whole-vehicle bridge.
Default transport is in-process `virtual`. Actual SocketCAN TX requires **both**
`--interface socketcan` and `--enable-hardware`. Configuration is CLI-only and
validated before bus open. No script here configures CAN, pinmux, root, network,
bitrate, automatic bus restart or power. No supplier helper is executed.

**This can spin the selected thruster. Only that thruster may be physically connected. Have a dedicated PDB
kill operator and an independent de-energization procedure.** Secure the vehicle,
clear people/propellers, follow the hardware owner's suitable wet-test/ESC
procedure, verify termination, supplied voltage, power availability and the
flashed v0.9 firmware first. Do not dry-run a thruster based on these instructions.
Software TSTOP, neutral frames, shutdown, loss of heartbeat and a successful CAN
`send()` are **not guarantees of a physical stop or receipt/application**.
A busy/broken bus, blocked interpreter, SIGKILL, kernel scheduling or MCU fault
can prevent stop delivery. Python/ROS is not hard real time. The independent
MCU watchdogs and PDB kill must be verified separately by the hardware owner.

## Sender ownership and contract

Stop the supplier electrical monitor/default senders, `aco_cmd`, any old bench
sender, and **controller/teleop publishers** before running this isolated test.
The supplier monitor sends heartbeat/TSTOP by default. For battery monitoring,
its `--no-tx` option is mandatory; verify it is truly RX-only. This package never
launches that monitor. A truly **RX-only**
dashboard may remain. The bench acquires a nonblocking exclusive per-interface,
per-channel `flock` under `~/.cache/hornet_can/locks` **before opening CAN**. This
only excludes instances of this tool using the same user/lock location, not
other users/tools, network publishers or firmware. Any received 0x000, 0x070,
0x010–013 or 0x018 latches external-transmitter FAULT; own reception is disabled.
Detection occurs only after traffic is delivered to this process. There is no
bus-wide ownership protocol or DDS authorization. ROS services are not secure
hardware interlocks.

The source is the supplied `HORNET_CAN_Software_Notes_v0.9.pdf`, read in full;
SHA-256 `8a20854f58d93ddab37282cf94a0c916ab365cba62cf9cd199c58651fd5644df`.
This is a contract, not detection/proof of running firmware:

- Standard 11-bit classic CAN, little endian; never FD/extended/RTR TX.
- 0x010 A: seq,T1,T2,T3 (`4H`); 0x011 B: seq,T4,T5,T6 (`4H`).
- 0x012 C: seq,T7,T8,ARM,version=9 (`3HBB`).
- 0x013: same seq, reserved=0, reserved=0, flags=0, version=9. **Servo trigger
  false; hinge STOP always. No servo command API or movement controls.**
- All four stream at nominal 50 Hz, monotonically wrapping uint16 sequence.
  **The seven unselected channels are hardcoded 1500 µs in every state/frame,
  including every stop/fault.** There are
  no other-thruster subscriptions and no user-supplied eight-value vector.
- 0x000 TSTOP: one byte boolean; 1 stops thrusters, 0 releases, nominal 10 Hz.
  0x070 heartbeat: `<BBH`, state 1 OK / 3 FAULT, error 0 / 1 respectively,
  elapsed monotonic seconds **saturated at 65535**, nominal 10 Hz. State changes
  trigger these slow frames immediately in addition to the normal cadence.
- One synchronous I/O owner. Each `bus.send` has 3 ms timeout. The complete
  batch is budgeted below **25 ms** (stricter than the supplier A/B/C 30 ms).
  Batch overrun/exception aborts the unsent suffix, latches fault and never
  retries recursively. No BCM/TX worker, no scheduler catch-up bursts.
- A later ordinary deadline makes a fresh bounded neutral/stop attempt after
  transport error. There is no automatic reopen/rearm. CAN error frames, RX/TX
  exceptions and a control scheduler gap over 60 ms latch FAULT.

## Limits and units

`--thruster N` selects exactly one wire channel, an integer **1..8**, once at
startup. Omit it for the backward-compatible **3**. The frozen configuration has
no live selector parameter/service and there is no all-thruster enable. To change
selection, **stop the node AND stop the old publisher**, confirm propulsion is
safe, then restart with the new selector and repeat the entire neutral/arm/READY
handshake. Never leave the previous publisher running.

These numbers are **v0.9 wire labels, not proven physical motor/connector numbers
or vehicle directions/signs**. Verify the selected wiring and direction with the
hardware owner; software selection does not establish either. Byte offsets below
are zero-based within each eight-byte payload (bytes 0–1 are the sequence):

| Selector | Wire label | CAN part / ID | PWM byte offsets |
| --- | --- | --- | --- |
| 1 | T1 | A / 0x010 | 2–3 |
| 2 | T2 | A / 0x010 | 4–5 |
| 3 (default) | T3 | A / 0x010 | 6–7 |
| 4 | T4 | B / 0x011 | 2–3 |
| 5 | T5 | B / 0x011 | 4–5 |
| 6 | T6 | B / 0x011 | 6–7 |
| 7 | T7 | C / 0x012 | 2–3 |
| 8 | T8 | C / 0x012 | 4–5 |

Default input is **newtons**, `std_msgs/msg/Float64`, subscribed **only** on
`/hornet/thruster{N}/cmd_thrust` for the selected N (default
`/hornet/thruster3/cmd_thrust`). Select an explicit static supply table with
`--voltage 16` (supported tables: 10,12,14,16,18,20 V); supply is **never inferred**
from Power or other telemetry. `--max-n` defaults to 2 N and can only be lowered
(positive, hard maximum 2 N). All requested forces must also fit the lookup's
PWM envelope. At 16 V, **1 N maps to 1544 µs**, not 1600 N or 1 µs. This is the
existing manufacturer T200 static feedforward model, not measured thrust or
vehicle calibration. Zero maps to 1500 µs. Nonfinite, out-of-range and
unmappable inputs fault rather than silently clipping.

The hard bench envelope is **1400–1600 µs**. `--max-pwm-offset` defaults to 100 µs,
may be reduced to 1..100, and can never widen it. `--max-active-s` defaults to
2 s; positive values up to **5 s** are accepted. The first nonneutral input starts
a single absolute deadline; zero messages/new updates cannot extend or restart
it. Expiry latches FAULT and neutral/stop even if the publisher continues.

An optional **explicit, mutually exclusive** `--input-mode pwm` subscribes only
to `/comms/bench/thruster{N}/pwm_us` for the selected N,
`std_msgs/msg/UInt16`, in microseconds. The
newtons topic then has no bench subscriber; there is no automatic PWM fallback.
Voltage remains mandatory for operator clarity. The 1600 µs supplier-style
pulse is bounded by the same duration, feedback, timeout, mask and arm handshake.

## State machine and feedback

Startup is `STOPPED` / ARM=0 / TSTOP=true / all neutral / servo STOP / HB state 1.
Warnings while STOPPED **do not mean healthy/armed**. Arming uses
`/comms/bench/arm` (`std_srvs/srv/Trigger`); success means **request accepted**,
not that the MCU is ready and not permission to publish until status is READY.

1. Fresh exact 8-byte standard classic 0x071 must report known state 1/2, no
   prohibited bits, and an applied sequence matching a **recent actually sent
   disarmed neutral vector** in bounded 64-record history. An arbitrary applied
   sequence or stale heartbeat is insufficient.
2. `ARMING`: neutral ARM=1, TSTOP=true. Await a fresh matching **ARMING neutral**
   sequence with stopped bit 04 set and disarmed bit 20 clear (deadline 750 ms).
3. `RELEASING`: neutral ARM=1, TSTOP=false. Await a fresh matching **RELEASING
   neutral** sequence with error 0, including stopped bit cleared (750 ms).
4. `READY`: neutral ARM=1, TSTOP=false. Only now manually publish a **new** input.
   Inputs received by callbacks before READY are ignored and never queued by
   the application. Arm clears all saved input/timestamps. No old thrust resumes.
5. First nonneutral input enters `RUNNING`. Input receipt must continue within
   250 ms and the finite-pulse deadline is absolute. Ctrl-C on the publisher
   therefore causes command-timeout FAULT, not an automatic return to READY.

THR heartbeat has 500 ms freshness limit and initial no-board grace of 3 s.
Fault/unknown state, version bit 08, lost Power bit 10, reserved error bits,
unexpected staleness while active, servo-motion/reserved output flags or reported
thrusters running while stop is asserted, malformed length/type,
and detected MCU reboot latch fault. STOPPED permits expected stopped 04 and
disarmed 20; startup stale bits 01/02/40 are allowed only during the first 3 s
until clean feedback arrives, and always block arm. READY/RUNNING require no
error bits. Applied-sequence **forward progress** must occur within 300 ms in
READY/RUNNING; repeated fresh heartbeats with a stalled applied sequence do not
keep running. Recent ACK matching is capped at 500 ms. Uptime decreases fault,
except a tightly bounded 65530..65535→0..5 wrap compatibility window; a reboot
exactly in that window is inherently ambiguous without a boot identifier.
The 0x071 heartbeat has no protocol-version field. A matching applied sequence
and absence of version-mismatch error 08 do not positively identify the flashed
firmware; the hardware owner must verify that separately.

Any fault, stop, input timeout, feedback loss or MCU return requires deliberate
**process restart**. No reset/release-old-command service exists. Stop/disarm
Trigger services `/comms/bench/stop` and `/comms/bench/disarm` latch STOPPED,
neutral, ARM=0 and TSTOP=true; a pre-existing FAULT stays FAULT/HB state 3.
A returning board/automatic CAN restart can never resume motion. Exit attempts
three neutral/stop batches separated by 20 ms, then closes CAN and bounded log
drain; failed individual frames are not retried. This remains best effort.

Freshness is **callback host-monotonic receipt**, not acquisition time: Float64
has no timestamp. Subscription is volatile/depth 1, but DDS delays/replay or a
still-running external publisher cannot be authenticated or reliably dated.
**Stop all controller/teleop publishers and only start the manual publisher after
READY.** Run this node with its supplied SingleThreadedExecutor, not a custom
multithreaded executor. Timers use a steady clock, not ROS `/clock`.

## Operator installation and explicitly powered invocation

These are **manual operator commands**, not executed by tests. CAN must already
be provisioned by the hardware owner at 500 kbit/s with the appropriate access.
From the Orin checkout, using the system Python matching ROS 2 Jazzy:

```bash
cd "$HOME/HornetXII_comms"
source /opt/ros/jazzy/setup.bash
/usr/bin/python3 -m venv --system-site-packages "$HOME/.venvs/hornet-bench"
"$HOME/.venvs/hornet-bench/bin/python" -m pip install -e ./src/comms/hornet_can
"$HOME/.venvs/hornet-bench/bin/python" -c 'import rclpy, can; import hornet_can.bench_ros'
"$HOME/.venvs/hornet-bench/bin/python" -m hornet_can.bench_ros --help

# Start ONLY after independent PDB kill/operator and safe environment are ready.
# Example: wire channel 4 ONLY, signed NEWTONS, 2 N cap, 2 s finite pulse.
# --thruster 4 does not enable any other publisher/channel; seven outputs stay neutral.
"$HOME/.venvs/hornet-bench/bin/python" -m hornet_can.bench_ros \
  --interface socketcan --enable-hardware --channel can0 \
  --thruster 4 --voltage 16 --max-n 2 --max-active-s 2 \
  --log-directory "$HOME/hornet-can-bench-logs"
```

In another Jazzy-sourced shell, first inspect status and wait for fresh neutral
ACK / expected stopped-disarmed feedback with no prohibited errors:

```bash
source /opt/ros/jazzy/setup.bash
ros2 topic echo /comms/bench/status std_msgs/msg/String
# Separate shell: request accepted is ASYNCHRONOUS; WATCH status reach READY.
ros2 service call /comms/bench/arm std_srvs/srv/Trigger '{}'
# ONLY AFTER READY, start ONE publisher; 1.0 means NEWTONS:
ros2 topic pub --rate 50 /hornet/thruster4/cmd_thrust std_msgs/msg/Float64 '{data: 1.0}'
# Stops after at most 2 s from first nonneutral, or sooner on any failure.
# Ctrl-C the publisher; the bench will not automatically rearm.
ros2 service call /comms/bench/stop std_srvs/srv/Trigger '{}'
```

For a separate direct-PWM test, stop the node **and old publisher**, then restart
the node with the same physical opt-in and **keep `--thruster 4`, add
`--input-mode pwm --max-active-s 2`**. After arm and verified
READY, use **only**:

```bash
ros2 topic pub --rate 50 /comms/bench/thruster4/pwm_us std_msgs/msg/UInt16 '{data: 1600}'
```

Do **not** put 1600 on the Float64 thrust topic. Wrong/other-thruster topics
cannot alter the seven hardcoded neutral outputs, but leaving other publishers
running violates the isolated-test procedure.

## Status, logs and hardware-free verification

`/comms/bench/status` is String JSON at 5 Hz: state/reason/latch, requested N,
`selected_thruster`, generic `pwm_selected_us`, sent seq/ACK, heartbeat age/error,
remaining pulse time, TX counts,
maximum batch ms, physical opt-in, channel/mode/voltage and raw-log path/counters.
There is no unverified ARMED label. Software PWM is not measured ESC feedback.
The legacy `pwm_t3_us` field remains truthful: selected PWM only when N=3,
otherwise always 1500 µs; it never relabels another channel's pulse as T3.
The reused bounded asynchronous SessionLog retains **all delivered RX and all
attempted TX**, direction, bytes/flags, decoded status/error, times/provenance.
`send_error` distinguishes a failed TX attempt from an accepted local send;
TX counters count only successful local sends, not physical acknowledgements.
The historical filename `rx.jsonl` now contains both directions for bench runs.
Drops/errors are observable; disk retention/rotation and pre-recv losses are not
handled. A logger failure is reported, not a hard-real-time safety mechanism.

Hardware-free commands after installation:

```bash
cd "$HOME/HornetXII_comms/src/comms/hornet_can"
"$HOME/.venvs/hornet-bench/bin/python" -m pytest tests -q
"$HOME/.venvs/hornet-bench/bin/python" -m hornet_can.virtual_smoke --samples 20
"$HOME/.venvs/hornet-bench/bin/python" -m hornet_can.heartbeat_smoke
# Requires sourced Jazzy and real rclpy, but still CAN virtual ONLY:
"$HOME/.venvs/hornet-bench/bin/python" -m hornet_can.bench_ros_smoke \
  --thruster 4 --log-directory "$HOME/hornet-can-bench-simulation-logs"
```

The smoke uses real ROS publisher/subscriber, services, steady timers, node and
transport guard, and a same-process virtual CAN peer sending synthetic 0x071
at 10 Hz. It asserts pre-arm input rejection, neutral handshake, selected-only mapping,
all four command streams, heartbeat/TSTOP, and finite-duration stop. The
smoke accepts `--thruster 1..8` (default 3) and `--input-mode pwm`; optional ROS
pytest exercises 1,3,4,8 in both modes while publishing invalid commands on the
inactive mode topic and a different channel's same-mode topic. Subscription-only
checks cover all eight channels in both modes; status and legacy T3 fields are checked.
These inactive/wrong-topic messages must have no effect. The MCU
simulator **assumes Power available and correct v0.9**; it is never run on a
physical bus. Unit tests separately exercise deterministic deadlines, malformed
feedback, version/Power errors, reboot, missing/stalled ACKs, send/RX failures,
conflicts, exclusive lock, no recursive retry/catch-up and shutdown neutral.
Actual arbitration, physical ACK, watchdogs, pinmux, bus-off recovery, MCU ARM=0
applied-seq behavior, supply/sign/order/ESC calibration and powered stop must be
reviewed/verified on hardware separately. No colcon/Orin/hardware validation is
implied by a passing virtual ROS smoke.
