# Jetson boot hardware CAN bridge + LEDs

These units target the operator shown in the vehicle logs: `hornetxii`, with the
checkout at `/home/hornetxii/HornetXII_mono` and ROS Jazzy. Review those absolute
paths/User before installing on a different machine.

Boot order:

1. `hornet-can-setup.service`: root, one-shot hardware/interface setup. Runs a
   root-owned copy of the operator's reviewed CAN setup script with `normal`.
2. `hornet-bridge.service`: runs as `hornetxii`; publishes CAN sensor/status
   topics and drives the LEDs, with CAN TX/hardware enabled. Starts STOPPED:
   sends neutral thrust commands, TSTOP and heartbeats, not non-neutral thrust.
   No PID, localizer, teleop or automatic arming. Fresh neutral acknowledgement
   and a manual arm request are still required before motion commands can be accepted.

The service does not automatically restart after exit (`Restart=no`). This avoids
silently starting a new hardware-control session after a crash. Application faults
remain latched; inspect/fix the cause, then deliberately restart only this service.

LED status is automatic because this service enables LEDs: green/off heartbeat
means fresh, healthy leak/power telemetry and healthy bridge feedback; amber/off
means waiting, unavailable telemetry or a fault. Existing red leak / blue battery
alarm flashes override these indicators. Normal shutdown attempts to turn LEDs
off; a crash/SIGKILL may leave a static last colour. Green is not an armed indicator.

Do not use the whole `bringup.sh --hardware` as an automatically restarting boot
service. Keep powered testing deliberate and in the foreground.

## Install on the Jetson (not on the development laptop)

First stop all running bench/bringup/LED owners and independently inhibit
propulsion. Starting the CAN setup service resets the interface and writes
pinmux registers. Confirm the supplied script is the reviewed script for this
Jetson; do not run a different board's register setup.

Build/source `hornet_can` and verify that LED monitoring already works as
`hornetxii` without sudo. The service does not grant SPI/GPIO access: preserve the
working device permissions/udev rules for that user rather than running ROS as
root or making devices world-writable.

The reviewed `~/hornet_vehicle.yaml` must exist and contain the verified voltage,
mapping, limits and protocol/mapping confirmations. Hardware boot no longer falls
back to the unconfigured template. The bridge retains its normal validation gates.

The inspected development copy is named `~/jetson/can_setup.sh`. The user also
mentioned `setup_can.sh`; these are different names. Set `CAN_SETUP` to the
actual reviewed script on the Jetson, without renaming it by assumption:

```bash
cd "$HOME/HornetXII_mono"
CAN_SETUP="$HOME/jetson/can_setup.sh"
test -r "$CAN_SETUP" || exit 1
sudo install -D -o root -g root -m 0755 "$CAN_SETUP" /usr/local/libexec/hornet-can-setup
sudo install -o root -g root -m 0644 src/bringup/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hornet-bridge.service
```

If the actual filename is `setup_can.sh`, use that exact filename in `CAN_SETUP`
instead. The root service uses the installed copy, so later edits to the home
script do not silently change privileged boot behavior; reinstall it deliberately.
The setup script is not copied into this repository or executed by local tests.

`enable --now` starts the stopped hardware bridge now and after future boots. The dependency runs
CAN setup first, so no separate manual `sudo .../can_setup.sh` is needed each boot.
Only the bridge needs enabling. Setup remains active after successful completion;
restarting the bridge does not rerun/reset CAN. Never restart the setup unit while
actuators are operating. Stopping the bridge intentionally does not bring CAN down.

Verify on the actual Jetson:

```bash
systemctl status hornet-can-setup.service hornet-bridge.service
journalctl -u hornet-can-setup.service -b --no-pager
journalctl -u hornet-bridge.service -b -f
ip -details -statistics link show can0
```

Check the journal for LED errors as well as ROS process state. A running ROS
process is not proof that SPI/LED writes work or the control state is healthy.
Healthy STOPPED operation should keep neutral command acknowledgements advancing.
Missing MCU feedback or stale commands still cause the normal latched fault; if
boards power up too late for the startup grace, inspect status and deliberately
restart the bridge once they are ready. Do not disable watchdogs to hide that.

## Switch to the existing combined teleop workflow

The foreground bringup already owns the vehicle bridge and LEDs. Stop the boot
monitor before starting it; do not run two bridge/LED owners:

```bash
sudo systemctl stop hornet-bridge.service
./bringup.sh --hardware --led --ignore-servo-stale
```

Use the existing manual arming/teleop workflow. After stopping teleop and exiting
bringup with Ctrl+C, restore monitoring:

```bash
sudo systemctl start hornet-bridge.service
```

The service stays stopped until you start it again; it still starts at the next
boot while enabled. Do not rerun CAN setup just to switch to/from teleop. If you
instead leave this hardware bridge running, launch only the controller/localizer
and operator interface, not a second bridge. Prepare the all-channel command
stream with neutral intent before manual arming; do not arm a bridge alone and
then race its first-vector deadline to start a controller.

## ROS environment and configuration

By default, the wrapper requires `~/hornet_vehicle.yaml`. The optional `/etc/default/hornet-bridge`
can contain `ROS_DOMAIN_ID`, `RMW_IMPLEMENTATION`, `ROS_DISTRO`, `CAN_CHANNEL` or
an absolute `HORNET_PARAMS_FILE`. Use the same ROS domain/discovery settings in
operator terminals. This is a systemd EnvironmentFile, not a shell script: do not
put `source`, `export` or shell expansions there. Restart only the bridge after
changing it. Changing the CAN channel also requires a matching reviewed setup
script; the inspected setup script configures only `can0`.

If the previous `hornet-telemetry` name was installed, stop test motion and
disable that old service before enabling the renamed bridge. Copy any optional
environment settings to the new name without overwriting existing settings:

```bash
sudo systemctl disable --now hornet-telemetry.service
if [ -f /etc/default/hornet-telemetry ]; then
    sudo cp -n /etc/default/hornet-telemetry /etc/default/hornet-bridge
fi
sudo install -o root -g root -m 0644 src/bringup/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hornet-bridge.service
```

Do not restart the CAN setup service for this update. Reinstalling just the unit
without copying the renamed `start-bridge.sh` leaves the launch script missing.
Do not leave both old and new services enabled. On a fresh installation, use the
install section above rather than these migration steps.

To disable the boot bridge:

```bash
sudo systemctl disable --now hornet-bridge.service
```

## Local verification (no hardware)

```bash
bash -n src/bringup/systemd/start-bridge.sh
python3 src/bringup/test_boot_services.py -v
systemd-analyze verify src/bringup/systemd/hornet-can-setup.service src/bringup/systemd/hornet-bridge.service
```

Unit syntax/dependency and wrapper tests do not establish Jetson boot, register,
CAN, device-permission or LED behavior. Nothing is installed/enabled by these tests.
