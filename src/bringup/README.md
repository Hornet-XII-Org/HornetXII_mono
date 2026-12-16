# Vehicle bringup

- **`hornet-bridge.service`** owns the hardware layer (`can_vehicle_bridge` + `can_led_node`). See [systemd/README.md](systemd/README.md).
- **`./bringup.sh`** owns the control layer (`bad_localization` + `PIDController`) only — it never launches a second CAN bridge or auto-arms.

## 1. Build on the Jetson

```bash
cd "$HOME/HornetXII_mono"
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-up-to hornet_can hornet_localization auv_controls
```

## 2. Run control + teleop

With `hornet-bridge.service` running in systemd:

```bash
# Terminal 1: localization + PIDController
./bringup.sh
```

```bash
# Terminal 2: arm + teleop
source /opt/ros/jazzy/setup.bash
source "$HOME/HornetXII_mono/install/setup.bash"

ros2 topic echo /comms/can/status std_msgs/msg/String --once --full-length
ros2 service call /comms/can/arm std_srvs/srv/Trigger '{}'
ros2 run teleop_twist_keyboard teleop_twist_keyboard

# Disarm (re-armable without restarting the service)
ros2 service call /comms/can/disarm std_srvs/srv/Trigger '{}'
```
