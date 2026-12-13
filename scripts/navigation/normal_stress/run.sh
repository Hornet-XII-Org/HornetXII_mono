#!/usr/bin/env bash
set -eo pipefail
cd "$(dirname "$0")/../../.."
: "${DISPLAY:?Start this from your Ubuntu desktop terminal with Gazebo display access}"
export GZ_PARTITION="hornet_survey_$(date +%s)_$$"
export ROS_DOMAIN_ID=$((150 + RANDOM % 30))
export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST
export TZ=Asia/Ho_Chi_Minh
out=build/normal-run/survey-$(date +%Y%m%d-%H%M%S)-$$
mkdir -p "$out/ros"
echo "$ROS_DOMAIN_ID" > "$out/domain"
echo "Logs and figures: $PWD/$out"
exec nice -n 5 ../hornet-ros --underlay bash -ec '
  cd /workspace/HornetXII_mono
  source install/setup.bash
  export SURVEY_RELIABLE="$2"
  echo "$2" > "$1/reliable"
  export OPENBLAS_NUM_THREADS=1 LP_NUM_THREADS=4 ROS_LOG_DIR=$PWD/$1/ros MPLCONFIGDIR=$PWD/$1/mpl
  if [[ -r /dev/dri/renderD129 && $(cat /sys/class/drm/renderD129/device/vendor) == 0x8086 ]]; then
    export DRI_PRIME=pci-0000_00_02_0
  fi
  cp install/hornet_sim/share/hornet_sim/config/hornet_params.yaml "$1/"
  bash scripts/navigation/normal_stress/bag.sh "$1" >"$1/recorder.log" 2>&1 &
  recorder=$!
  cleanup() {
    touch "$1/stop-recording"
    wait "$recorder" || echo "Check $1/recorder.log for bag status."
  }
  trap "cleanup $1" EXIT
  python3 -u scripts/navigation/normal_stress/survey.py "$1" --require-bag
' survey "$out" "${SURVEY_RELIABLE:-true}"
