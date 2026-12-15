#!/usr/bin/env bash
# Foreground ROS launch for Hornet XII.
# - Use --control-only when hornet-bridge.service is already running in systemd.
# - Use --hardware [--led] to run bridge + localizer + PIDController together in foreground.
set -eo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
hardware=false
control_only=false
led=false
servo_advisory=true
dry_run=false
channel=can0
params="$HOME/hornet_vehicle.yaml"
explicit_params=false

usage() {
    printf '%s\n' \
        'Usage: ./bringup.sh [--control-only | --hardware] [--params FILE] [--channel can0]' \
        '                    [--led] [--strict-servo] [--dry-run]' \
        '' \
        'Starts localizer + PIDController (and CAN bridge unless --control-only).' \
        '  --control-only  Use with systemd hornet-bridge.service already running (no second bridge).' \
        '  --hardware      Run foreground C++ CAN bridge with TX enabled (boots DISARMED; NEVER arms).' \
        '  --led           Launch standalone Python SPI LED node (with foreground bridge).' \
        '  --strict-servo  Treat THR servo-stale bit 0x40 as fatal (default: thruster-only advisory).' \
        '  --dry-run       Print launch command without sourcing ROS or starting nodes.' \
        '' \
        'Default (no flags): receive-only foreground bridge + localizer + PIDController.' \
        'Keep keyboard teleop in a separate terminal. Ctrl+C stops the stack.'
}
while (($#)); do
    case "$1" in
        --hardware) hardware=true; shift ;;
        --control-only) control_only=true; shift ;;
        --led) led=true; shift ;;
        --ignore-servo-stale) servo_advisory=true; shift ;;
        --strict-servo) servo_advisory=false; shift ;;
        --dry-run) dry_run=true; shift ;;
        --params|--channel)
            if (($# < 2)) || [[ -z "$2" || "$2" == --* ]]; then
                printf 'Missing value for %s\n' "$1" >&2; exit 2
            fi
            if [[ "$1" == --params ]]; then params="$2"; explicit_params=true; else channel="$2"; fi
            shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
done
if [[ "$hardware" == true && "$control_only" == true ]]; then
    printf 'Cannot combine --hardware and --control-only\n' >&2; exit 2
fi
if [[ ! -r "$params" ]]; then
    if [[ "$hardware" == true || "$explicit_params" == true ]]; then
        printf 'Vehicle YAML not readable: %s\n' "$params" >&2
        printf 'Copy and review %s first; voltage/signs/limits must match your vehicle.\n' \
            "$ROOT/src/comms/hornet_can/config/vehicle.yaml" >&2
        exit 2
    fi
    params="$ROOT/src/comms/hornet_can/config/vehicle.yaml"
fi
params="$(cd -- "$(dirname -- "$params")" && pwd)/$(basename -- "$params")"
include_bridge=true
if [[ "$control_only" == true ]]; then
    include_bridge=false
fi
command=(ros2 launch "$ROOT/src/bringup/vehicle_stack.launch.py"
    "params_file:=$params" "channel:=$channel"
    "include_bridge:=$include_bridge"
    "enable_tx:=$hardware"
    "led_enabled:=$led" "ignore_servo_stale:=$servo_advisory")
if [[ "$dry_run" == true ]]; then
    printf '%q ' "${command[@]}"; printf '\n'; exit 0
fi
ros_setup="/opt/ros/${ROS_DISTRO:-jazzy}/setup.bash"
if [[ -r "$ros_setup" ]]; then
    source "$ros_setup"
fi
if [[ ! -r "$ROOT/install/setup.bash" ]]; then
    printf 'Build this checkout first:\n  cd %q\n' "$ROOT" >&2
    printf '  source %q\n  colcon build --symlink-install --packages-up-to hornet_can hornet_localization auv_controls\n' "$ros_setup" >&2
    exit 2
fi
source "$ROOT/install/setup.bash"
if ! command -v ros2 >/dev/null; then
    printf 'ros2 not found. Install/source the ROS distribution used to build this checkout.\n' >&2
    exit 2
fi
if [[ "$control_only" == true ]]; then
    printf 'Starting localizer + controller (connecting to running hornet-bridge.service). Ctrl+C stops both.\n'
else
    printf 'Starting bridge + localizer + controller. Boots DISARMED (no auto-arm). Ctrl+C stops all.\n'
fi
exec "${command[@]}"
