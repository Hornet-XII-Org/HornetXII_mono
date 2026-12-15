# Vehicle bringup

## 1. Build on the Jetson

```bash
cd "$HOME/HornetXII_mono"
source /opt/ros/jazzy/setup.bash
colcon build --symlink-install --packages-up-to hornet_can hornet_localization auv_controls
```

Copy the vehicle config once and verify `thrust_signs` and `thruster_voltage_v` for your hull:

```bash
cp -n src/comms/hornet_can/config/vehicle.yaml "$HOME/hornet_vehicle.yaml"
```

## 2. Recommended workflow: systemd bridge + control-only bringup

With `hornet-bridge.service` running in the background (see [systemd/README.md](systemd/README.md)), start only localization + `PIDController`:

```bash
./bringup.sh --control-only
```

Then in a second terminal, arm and run keyboard teleop (or `POR.py`):

```bash
source /opt/ros/jazzy/setup.bash
source "$HOME/HornetXII_mono/install/setup.bash"

# Check status (ready_to_arm: true, state: DISARMED)
ros2 topic echo /comms/can/status std_msgs/msg/String --once --full-length

# Arm thrusters (neutral handshake)
ros2 service call /comms/can/arm std_srvs/srv/Trigger '{}'

# Run teleop
ros2 run teleop_twist_keyboard teleop_twist_keyboard

# Disarm (re-armable without restarting the service!)
ros2 service call /comms/can/disarm std_srvs/srv/Trigger '{}'
```

## 3. Alternative: all-in-one foreground bringup

If you stopped `hornet-bridge.service` and want everything in one foreground terminal:

```bash
sudo systemctl stop hornet-bridge.service
./bringup.sh --hardware --led
```

Default `./bringup.sh` (with no flags) runs in **receive-only** mode (`enable_tx:=false`).
