#!/usr/bin/env bash
# Hardware TX starts STOPPED with neutral commands; never automatically arm.
set -eo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
params="${HORNET_PARAMS_FILE:-$HOME/hornet_vehicle.yaml}"

if [[ ! -r "$params" ]]; then
    printf 'Vehicle YAML not readable: %s\n' "$params" >&2
    exit 2
fi
command=(ros2 launch hornet_can vehicle.launch.py
    "params_file:=$params" "channel:=${CAN_CHANNEL:-can0}"
    enable_tx:=true enable_hardware:=true led_enabled:=true)
if [[ "${1:-}" == --dry-run && $# == 1 ]]; then
    printf '%q ' "${command[@]}"; printf '\n'; exit 0
fi
if (($#)); then
    printf 'Usage: start-bridge.sh [--dry-run]\n' >&2; exit 2
fi
source "/opt/ros/${ROS_DISTRO:-jazzy}/setup.bash"
source "$ROOT/install/setup.bash"
exec "${command[@]}"
