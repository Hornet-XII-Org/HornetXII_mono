# hornet_can

Lightweight C++ (`rclcpp`) SocketCAN-to-ROS 2 bridge + standalone Python SPI LED node for Hornet XII.

## Architecture

| Component | File | Purpose |
|---|---|---|
| Protocol codec | `include/hornet_can/protocol.hpp`, `src/protocol.cpp` | Classic CAN v0.9 + updated `0x024` MPRLS pressure encode/decode |
| T200 thrust map | `include/hornet_can/thrust_map.hpp`, `src/thrust_map.cpp` | Blue Robotics 10–20 V CSV Newtons → PWM lookup (clamps cleanly) |
| IMU assembler | `include/hornet_can/imu_assembler.hpp`, `src/imu_assembler.cpp` | Joins 200 Hz `0x021` + `0x022` + `0x025` by `uint16` sequence |
| Control state machine | `include/hornet_can/controller.hpp`, `src/controller.cpp` | Recoverable 5-state arm/disarm/watchdog controller |
| SocketCAN wrapper | `include/hornet_can/socketcan.hpp`, `src/socketcan.cpp` | Native Linux `PF_CAN` / `poll()` RX + TX |
| ROS 2 bridge node | `src/can_bridge_node.cpp` | Dedicated RX thread + 50 Hz TX timer + ROS pubs/subs/services |
| LED monitor (Python) | `scripts/can_led_node.py` | Standalone SPI NeoPixel monitor subscribing to `/comms/can/status` |

## Supported CAN IDs

| ID | Direction | Layout | ROS 2 Output / Use |
|---|---|---|---|
| `0x000` | TX (10 Hz) | `uint8 stop` | Thruster TSTOP |
| `0x001` | RX (50 Hz) | `uint16 centi-kPa`, `uint32 t_us` | Leak telemetry & red LED alarm (`< 114 kPa`) |
| `0x010`–`0x012` | TX (50 Hz) | `uint16 seq`, 8× `uint16 pwm_us`, `uint8 arm`, `uint8 ver=9` | Thruster PWM commands |
| `0x013` | TX (50 Hz) | `uint16 seq`, reserved, `uint8 flags`, `uint8 ver=9` | Servo command frame |
| `0x020` | RX (50 Hz) | `uint16 pressure`, `uint16 atm`, `uint32 t_us` | `/sensors/depth`, `/sensors/depth/surface_pressure` |
| `0x021`/`0x022`/`0x025` | RX (200 Hz) | Accel + Gyro + IMU time (`seq`) | `/sensors/imu` |
| `0x023` | RX (50 Hz) | `int16 x,y,z`, `uint16 seq` (`0.025 µT/LSB`) | `/sensors/magnetic_field` |
| `0x024` | RX (50 Hz) | `uint16 centi-kPa`, `uint32 t_us` (MPRLS pressure) | `/sensors/mprls` |
| `0x050`/`0x051` | RX (20 Hz) | Battery & main V/I | Power telemetry & blue LED alarm (`< 14.8 V`) |
| `0x070` | TX (10 Hz) | `uint8 state`, `uint8 err`, `uint16 uptime_s` | Jetson heartbeat |
| `0x071` | RX (10 Hz) | 8-byte thruster MCU heartbeat & `applied_seq` | Handshake & health monitoring |
| `0x072` | RX (10 Hz) | 4-byte sensor MCU heartbeat | Sensor board diagnostics |

## State Machine & Fault Recovery

- **Startup**: Always boots `DISARMED` (`TSTOP=1`, `arm=0`, `1500 µs`). Never auto-arms. Waits patiently if CAN or the thruster MCU isn't powered yet.
- **Arming**: `ros2 service call /comms/can/arm std_srvs/srv/Trigger '{}'` executes the v0.9 neutral handshake (`DISARMED` → `ARMING_HOLD` → `ARMING_RELEASE` → `ARMED`).
- **Disarming**: `/comms/can/disarm` or `/comms/can/stop` returns immediately to `DISARMED` and is **re-armable without restarting the node or systemd service**.
- **Stale commands while `ARMED`**: Any thruster channel without a fresh command within `command_timeout_s` (default `0.5 s`) drops smoothly to `1500 µs` neutral without faulting the bridge.
- **Hardware faults (e.g. kill switch pulled)**: Immediately enters `FAULT` (`TSTOP=1`, `arm=0`, `1500 µs`). Once clean `0x71` heartbeats return for `fault_recovery_s` (default `0.5 s`), automatically recovers `FAULT` → `DISARMED` (never auto-arms; explicit `/comms/can/arm` still required).

## Build & Run

```bash
colcon build --symlink-install --packages-up-to hornet_can hornet_localization auv_controls
source install/setup.bash

# Receive-only sensors:
ros2 launch hornet_can sensors.launch.py channel:=can0

# Full vehicle bridge + LEDs (starts DISARMED):
ros2 launch hornet_can vehicle.launch.py params_file:=$HOME/hornet_vehicle.yaml enable_tx:=true led_enabled:=true
```
