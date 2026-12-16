#!/usr/bin/env bash
# Starts localizer (bad_localization) + PIDController against the running hornet-bridge.service.
# Never starts a second CAN bridge or LED node, and never auto-arms.
set -eo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
dry_run=false
params="$HOME/hornet_vehicle.yaml"
explicit_params=false

usage() {
    printf '%s\n' \
        'Usage: ./bringup.sh [--params FILE] [--dry-run]' \
        '' \
        'Starts bad_localization + PIDController for use with hornet-bridge.service.' \
        'Never launches a second CAN bridge or auto-arms.' \
        '  --params FILE  Vehicle YAML used to cap PIDController force limit (default: ~/hornet_vehicle.yaml).' \
        '  --dry-run      Print launch command without sourcing ROS or starting nodes.' \
        '' \
        'Keep keyboard teleop in a separate terminal. Ctrl+C stops both nodes.'
}
while (($#)); do
    case "$1" in
        --dry-run) dry_run=true; shift ;;
        --params)
            if (($# < 2)) || [[ -z "$2" || "$2" == --* ]]; then
                printf 'Missing value for --params\n' >&2; exit 2
            fi
            params="$2"; explicit_params=true; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
done
if [[ ! -r "$params" ]]; then
    if [[ "$explicit_params" == true ]]; then
        printf 'Vehicle YAML not readable: %s\n' "$params" >&2
        exit 2
    fi
    params="$ROOT/src/comms/hornet_can/config/vehicle.yaml"
fi
params="$(cd -- "$(dirname -- "$params")" && pwd)/$(basename -- "$params")"
command=(ros2 launch "$ROOT/src/bringup/vehicle_stack.launch.py" "params_file:=$params")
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
printf 'Starting localizer + controller (uses running hornet-bridge.service). Ctrl+C stops both.\n'
exec "${command[@]}"
