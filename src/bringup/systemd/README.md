# Jetson boot systemd service (C++ CAN bridge + Python LED monitor)

Units target user `hornetxii` with checkout `/home/hornetxii/HornetXII_mono` and ROS 2 Jazzy:

1. `hornet-can-setup.service`: root one-shot interface setup (`/usr/local/libexec/hornet-can-setup normal`).
2. `hornet-bridge.service`: runs `can_vehicle_bridge` (C++) + `can_led_node` (Python SPI NeoPixels) as `hornetxii`.
   - Always boots **DISARMED** (`TSTOP=1`, `arm=0`, `1500 µs`). Never auto-arms.
   - Waits cleanly if CAN or thruster MCU isn't powered yet (no boot-race crash).
   - Disarming (`/comms/can/disarm` or `/comms/can/stop`) returns to `DISARMED` and is **re-armable without restarting the service**.
   - Hardware faults (e.g. underwater kill switch cutting propulsion power) immediately enter `FAULT` (`TSTOP=1`, `arm=0`, `1500 µs`) and automatically recover to `DISARMED` once clean MCU heartbeats return — still requiring manual `/comms/can/arm`.
   - `Restart=on-failure` keeps monitoring and LEDs alive on unexpected crash (always restarting safely in `DISARMED`).

## Install / Update on the Jetson

```bash
cd "$HOME/HornetXII_mono"
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-up-to hornet_can hornet_localization auv_controls

# Ensure operator YAML exists (edit thrust_signs if needed)
cp -n src/comms/hornet_can/config/vehicle.yaml "$HOME/hornet_vehicle.yaml"

# Install CAN setup script (only needed once or when setup script changes)
CAN_SETUP="$HOME/jetson/can_setup.sh"
test -r "$CAN_SETUP" || exit 1
sudo install -D -o root -g root -m 0755 "$CAN_SETUP" /usr/local/libexec/hornet-can-setup

# Install and start systemd units
sudo install -o root -g root -m 0644 src/bringup/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hornet-bridge.service
```

Check logs:

```bash
systemctl status hornet-can-setup.service hornet-bridge.service
journalctl -u hornet-bridge.service -b -f
```

## Using teleop while the service is running

Leave `hornet-bridge.service` running and launch only localization + `PIDController`:

```bash
./bringup.sh --control-only
```

Then arm and drive from a second terminal:

```bash
ros2 service call /comms/can/arm std_srvs/srv/Trigger '{}'
ros2 run teleop_twist_keyboard teleop_twist_keyboard
```
