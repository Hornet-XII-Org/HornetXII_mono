#!/usr/bin/env bash
# Join the running survey's ROS domain from a second desktop terminal.
set -eo pipefail
cd "$(dirname "$0")/../../.."
out=$(ls -dt build/normal-run/survey-* | head -1)
pid=$(sed -n 's/^.*PIDController-1.*started with pid \[\([0-9]*\)\].*/\1/p' "$out/launch.log" | head -1)
domain=$(python3 - "$pid" "$out" <<'PY'
from pathlib import Path
import sys
for p in [Path('/proc')/sys.argv[1], *Path('/proc').glob('[0-9]*')]:
    try:
        cmd = (p/'cmdline').read_bytes().split(b'\0')
        if not (any(x.endswith(b'/PIDController') for x in cmd) or
                (sys.argv[2].encode() in cmd and any(x.endswith(b'/survey.py') for x in cmd))):
            continue
        env = (p/'environ').read_bytes().split(b'\0')
        if any(x.startswith(b'GZ_PARTITION=hornet_survey_') for x in env):
            for item in env:
                if item.startswith(b'ROS_DOMAIN_ID='):
                    print(int(item.split(b'=')[1]))
                    sys.exit()
    except OSError:
        continue
raise SystemExit('No running survey found')
PY
)
export ROS_DOMAIN_ID="$domain" ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST
echo "Recording survey in ROS domain $domain to $PWD/$out"
exec ../hornet-ros --underlay bash -ec '
    cd /workspace/HornetXII_mono
    source install/setup.bash
    export ROS_LOG_DIR=$PWD/$1/ros
    bash scripts/navigation/normal_stress/bag.sh "$1"
' record "$out"
