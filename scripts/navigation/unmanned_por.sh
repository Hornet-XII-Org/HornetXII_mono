#!/usr/bin/env bash
# Start the unmanned POR run on the Jetson inside tmux, so it keeps running after the
# tether (and with it the SSH session) is unplugged.
#
#   ssh hornetxii@<robot-ip>
#   ~/HornetXII_mono/scripts/navigation/unmanned_por.sh [unmanned_por.py options]
#   ...unplug the tether during the countdown...
#   after surfacing, reconnect:  tmux attach -t unmanned
#
# tmux session "unmanned", one window each:
#   control  ./bringup.sh (localization + PIDController), unless already running
#   bag      ros2 bag record of the run, stopped automatically when the mission ends
#   mission  unmanned_por.py, which also writes mission.log (Ctrl+C here aborts and disarms)
# Each window drops to a shell when its program ends, so its output stays readable.
# Everything is saved in ~/por_runs/<date_time>/. Needs hornet-bridge.service running.
set -eo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
SESSION=unmanned

if tmux has-session -t "$SESSION" 2>/dev/null; then
    printf 'tmux session "%s" already exists. Look at it: tmux attach -t %s\n' "$SESSION" "$SESSION" >&2
    printf 'End it first (stops the control stack it started): tmux kill-session -t %s\n' "$SESSION" >&2
    exit 1
fi

source "/opt/ros/${ROS_DISTRO:-jazzy}/setup.bash"
source "$ROOT/install/setup.bash"
ENV_CMD="source /opt/ros/${ROS_DISTRO:-jazzy}/setup.bash && source '$ROOT/install/setup.bash'"

RUN_DIR="$HOME/por_runs/$(date +%Y%m%d_%H%M%S)"
mkdir -p "$RUN_DIR"
printf -v MISSION_ARGS '%q ' "$@"

tmux new-session -d -s "$SESSION" -n shell
tmux set-option -t "$SESSION" default-shell /bin/bash  # window commands use `source`

if ros2 node list 2>/dev/null | grep -qx '/PIDController'; then
    printf 'PIDController already running: not starting a second control stack.\n'
else
    tmux new-window -t "$SESSION" -n control \
        "$ENV_CMD && '$ROOT/bringup.sh' 2>&1 | tee '$RUN_DIR/control.log'; exec bash"
fi

TOPICS=(/localization/odometry /reference /cmd_vel /comms/can/status /rosout
        /sensors/depth /sensors/depth/surface_pressure /sensors/magnetic_field /sensors/imu
        /sensors/imu_i2c)
for i in 1 2 3 4 5 6 7 8; do TOPICS+=("/hornet/thruster$i/cmd_thrust"); done
tmux new-window -t "$SESSION" -n bag \
    "$ENV_CMD && ros2 bag record -s mcap -o '$RUN_DIR/bag' ${TOPICS[*]} 2>&1 | tee '$RUN_DIR/bag.log'; exec bash"

tmux new-window -t "$SESSION" -n mission \
    "$ENV_CMD && python3 -u '$ROOT/scripts/navigation/unmanned_por.py' --log '$RUN_DIR/mission.log' $MISSION_ARGS;
     sleep 3; tmux send-keys -t '$SESSION:bag' C-c; echo; echo 'Bag stopped. Files: $RUN_DIR'; exec bash"

printf 'Started in tmux session "%s". Logs and bag: %s\n' "$SESSION" "$RUN_DIR"
printf 'Watch the countdown, unplug the tether, then later: tmux attach -t %s\n' "$SESSION"
if [[ -t 1 && -z "$TMUX" ]]; then
    exec tmux attach -t "$SESSION:mission"
fi
