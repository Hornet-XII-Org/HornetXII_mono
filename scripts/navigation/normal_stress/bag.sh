#!/usr/bin/env bash
set -eo pipefail
out=$1
bag=$out/raw-$(date +%s)
# Run the recorder in the foreground of a separate session, so Ctrl+C in
# the GUI launcher cannot interrupt MCAP finalization.
python3 -u - "$out" "$bag" <<'PY'
import signal
import subprocess
from pathlib import Path
import sys
import time

folder, bag = map(Path, sys.argv[1:])
stopping = False
def stop(*_):
    global stopping
    stopping = True
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, stop)
cmd = ['ros2', 'bag', 'record', '--all-topics', '--include-hidden-topics',
       '--use-sim-time', '--disable-keyboard-controls', '-s', 'mcap',
       '--storage-preset-profile', 'zstd_fast', '-b', '134217728', '-o', str(bag)]
process = subprocess.Popen(cmd, start_new_session=True)
try:
    while not stopping and not (folder/'finished').exists() and not (folder/'stop-recording').exists():
        if process.poll() is not None:
            raise RuntimeError(f'ROS bag stopped early ({process.returncode}). See recorder.log')
        time.sleep(.5)
finally:
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
        process.wait(timeout=60)
PY
ros2 bag info "$bag" | tee "$bag/info.txt"
python3 scripts/navigation/normal_stress/csv_replay.py "$bag" inventory
