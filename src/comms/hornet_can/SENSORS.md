# Receive-only CAN → ROS sensors

`can_sensor_bridge` is a separate telemetry-only entry point. It has no thruster
subscriptions, arm services, CAN heartbeat sender or CAN transmit path enabled.
It does not launch the controller/POR mission, configure CAN, write pinmux or
change propulsion power. Keep propulsion physically isolated for out-of-water
checks and stop other transmitters. An active CAN controller can still ACK;
application receive-only is not controller listen-only.

## Build on the Jetson

From the actual checkout root, with ROS 2 Jazzy dependencies installed:

```bash
cd "$HOME/HornetXII_mono"
source /opt/ros/jazzy/setup.bash
colcon build --packages-select hornet_can --symlink-install
source install/setup.bash
```

Run the hardware owner's reviewed `~/jetson/can_setup.sh` once before opening
CAN, with propulsion isolated and no actuator process running. It must bring up
the correct interface/bitrate (the documented contract is can0, 500 kbit/s).
Do not rerun interface setup while another CAN node is active.

Start **only** the new bridge:

```bash
ros2 launch hornet_can sensors.launch.py channel:=can0
```

Equivalent direct invocation:

```bash
ros2 run hornet_can can_sensor_bridge --ros-args -p channel:=can0
```

Do not run the older `can_bridge` simultaneously: both can publish the same
IMU/status topics. Multiple receive-only dashboards do not themselves transmit,
but extra receivers do not establish exclusive ownership of any actuator sender.

## Published topics

All sensor messages use sensor-data QoS (best effort, volatile). Header stamps
are approximate **host system receive time**, not synchronized MCU acquisition
time. Raw ticks/sequences/bytes and decode errors remain in JSONL; accepted
individual frames also appear in `/sensors/can` JSON.

| Topic | ROS type | Source / units |
| --- | --- | --- |
| `/sensors/imu` | `sensor_msgs/msg/Imu` | 0x021 + 0x022 + 0x025, same sequence; m/s² and rad/s |
| `/sensors/magnetic_field` | `sensor_msgs/msg/MagneticField` | 0x023; raw signed counts / 4 = milligauss; multiply by 1e-7 for tesla |
| `/sensors/depth` | `sensor_msgs/msg/FluidPressure` | 0x020 B0–1, direct **absolute** pressure; centi-kPa × 10 = Pa |
| `/sensors/depth/surface_pressure` | `sensor_msgs/msg/FluidPressure` | 0x020 B2–3, fixed startup atmospheric reference, same Pa units |
| `/sensors/imu/can_metadata` | `std_msgs/msg/String` | assembled IMU sequence/tick/gap and receive-time metadata |
| `/sensors/can` | `std_msgs/msg/String` | decoded per-frame JSON, original bytes, provenance and timing |
| `/comms/can/status` | `std_msgs/msg/String` | receive/error/log/publication counts and current I/O fault state |

Pressure messages are published as a pair with **identical stamps** only when
both counts are available and both converted pressures are positive. A 0xFFFF
field is unavailable under the proposed pressure contract; zero references are
also withheld as uncalibrated/unusable. Confirm the MCU's invalid/calibrating
encoding with electrical. Negative **relative** pressure is not clamped: the two
absolute messages can have measurement < baseline. No fixed 101325 Pa offset is
substituted. An invalid baseline never reuses the previous baseline. Covariance
is unknown (zero arrays / zero pressure variance); raw IMU orientation is marked
unavailable, not fabricated. Zero magnetic vectors are withheld, not converted
to an arbitrary heading. Partial/duplicate/expired IMU sets are not published.

Default frame labels are `imu_link`, `mag_link`, and `pressure_sensor`; override
`imu_frame_id`, `mag_frame_id`, and `pressure_frame_id` as startup parameters or
launch arguments. Labels do **not** rotate axes or apply magnetic calibration.
This bridge does not publish TF or derive attitude/depth/odometry. Verify the
MCU scales, axes and real board firmware; matching IDs alone are insufficient.

The node explicitly enables the documented IMU multipart codec. Optional
`config_file` uses the existing application YAML format, not ROS parameter YAML.
Transport/frame launch arguments override that file; all TX gates are forced off
regardless of file settings. Parameters are startup-only. An interface receive
error is latched and reported; after repairing the link restart the receiver.
There is no automatic reconnect or stale-sample republishing.

## Inspect without running controls

```bash
ros2 topic echo /sensors/depth sensor_msgs/msg/FluidPressure --qos-reliability best_effort --once
ros2 topic echo /sensors/depth/surface_pressure sensor_msgs/msg/FluidPressure --qos-reliability best_effort --once
ros2 topic echo /sensors/magnetic_field sensor_msgs/msg/MagneticField --qos-reliability best_effort --once
ros2 topic echo /sensors/imu sensor_msgs/msg/Imu --qos-reliability best_effort --once
ros2 topic echo /comms/can/status std_msgs/msg/String --once --full-length
```

## Optional advisory LEDs

`ros2 launch hornet_can sensors.launch.py led_enabled:=true` enables the same
30-pixel GRB SPI output as the supplied Jetson LED code, without enabling CAN TX.
Leak pressure below 114 kPa flashes red; either battery below 14.8 V flashes blue;
both alternate. With no alarms, fresh valid leak/power data and a healthy receiver
produce a green/off heartbeat; missing/stale data or I/O faults produce amber/off.
Normal shutdown attempts to turn LEDs off. A frozen last colour is not proof of
a live process. See [VEHICLE.md](VEHICLE.md) for optional driver dependencies,
unknown/stale telemetry semantics and the separate explicitly gated vehicle sender.
Stop other SPI writers before enabling LEDs. Hardware output has not been tested.

## Downstream consumers

This bridge does not include or depend on a localization implementation, mission
script, controller changes or demo launch files. Consume the typed sensor topics
from a separate localization/integration package. Preserve the provided measured
and surface-reference pressure stamps when deriving depth; do not substitute a
fixed atmosphere for the measured baseline. Matching frame labels do not confirm
physical mounting or perform a TF rotation.

## Verification boundaries

Unit fixtures and real ROS integration use synthetic traffic confined to
python-can's in-memory `virtual` backend. They exercise publication, malformed
frame rejection, IMU assembly, calibration reference propagation, logging and
zero receiver transmissions. The `virtual` backend is process-local; separate
`cansend`/ROS processes cannot use it as a shared bus. Physical SocketCAN, MCU
firmware/scales, electrical ACK, real sensor axes and pool performance still
require checks on the Jetson/vehicle. No test here energizes a thruster.