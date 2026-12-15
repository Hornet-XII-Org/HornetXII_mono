#!/usr/bin/env bash
# One foreground ROS launch owns the bridge, localizer and controller.
set -eo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
hardware=false
led=false
servo_advisory=false
dry_run=false
channel=can0
params="$HOME/hornet_vehicle.yaml"
explicit_params=false

usage() {
    printf '%s\n' \
        'Usage: ./bringup.sh [--hardware] [--params FILE] [--channel can0]' \
        '                    [--led] [--ignore-servo-stale] [--dry-run]' \
        '' \
        'Starts the vehicle bridge, physical-sensor localizer and PIDController.' \
        'Default: CAN receive-only. --hardware enables TX but NEVER arms.' \
        'Uses ~/hornet_vehicle.yaml if present, otherwise the safe repository template.' \
        'Hardware mode requires an existing, reviewed vehicle YAML.' \
        'Ctrl+C stops the whole launch. Keep keyboard teleop in a separate terminal.' \
        '--dry-run prints the command without sourcing ROS or starting anything.'
}
while (($#)); do
    case "$1" in
        --hardware) hardware=true; shift ;;
        --led) led=true; shift ;;
        --ignore-servo-stale) servo_advisory=true; shift ;;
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
if [[ ! -r "$params" ]]; then
    if [[ "$hardware" == true || "$explicit_params" == true ]]; then
        printf 'Vehicle YAML not readable: %s\n' "$params" >&2
        printf 'Copy and review %s first; voltage/mapping must match your vehicle.\n' \
            "$ROOT/src/comms/hornet_can/config/vehicle.yaml" >&2
        exit 2
    fi
    params="$ROOT/src/comms/hornet_can/config/vehicle.yaml"
fi
# Resolve operator paths before ROS launch changes directory.
params="$(cd -- "$(dirname -- "$params")" && pwd)/$(basename -- "$params")"
command=(ros2 launch "$ROOT/src/bringup/vehicle_stack.launch.py"
    "params_file:=$params" "channel:=$channel"
    "enable_tx:=$hardware" "enable_hardware:=$hardware"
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
printf 'Starting bridge + localizer + controller. No automatic arming. Ctrl+C stops all three.\n'
exec "${command[@]}"
