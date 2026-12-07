# HornetXII monorepo

This repo holds all the modules for the HornetXII AUV, running on the Jetson Orin + Ubuntu 24.04 + ROS 2 Jazzy.

## Modules

```
bringup - deployment and launch-related code for AUV
common - shared code between modules, e.g. custom message types, shared libraries
comms - comms-related packages, e.g. CAN driver, SocketCAN dependencies
control - control-related packages, e.g. thruster control, actuator control
navigation - navigation-related packages, e.g. path planner, mission-related code
pnl - perception and localization-related packages, e.g. filter, pose estimation, VIO
```

## Getting started

Ubuntu 24.04 with ROS 2 Jazzy and Gazebo Harmonic is the reference development environment. Commands in this section assume that ROS 2 Jazzy is already installed.

### Install DAVE and workspace dependencies

Follow the [DAVE native installation manual](https://dave-ros2.notion.site/Native-Local-Installation-Manual-7c6d7be83a4947d28ae3e3eb6b7de5ee) for the Ubuntu host dependencies. When the manual reaches **Get source codes**, initialize this repository's DAVE submodule at the recorded commit, `d2121a5b4457361e60106aaa029b0a448977d70e`, instead of cloning DAVE's moving development branch:

```bash
cd ~/HornetXII_mono
git submodule update --init --recursive --checkout
```

Continue the DAVE manual after its source-code step, using `~/HornetXII_mono` as the ROS workspace. Then install dependencies declared by all packages in this workspace:

```bash
cd ~/HornetXII_mono

source /opt/ros/jazzy/setup.bash

# Run `sudo rosdep init` once per machine if rosdep is not initialized yet.
rosdep update
rosdep install --from-paths src --ignore-src --rosdistro jazzy -r -y

# This runtime controller is not yet declared by a workspace package.
sudo apt install ros-jazzy-pid-controller
```

The pinned DAVE revision is intentional: newer DAVE development has moved beyond this repo's tested ROS 2 Jazzy setup. DAVE's full installation script is intended for Ubuntu 24.04 and installs substantially more than this workspace's basic simulation needs.

### Build

Always run `colcon` from the repository root. This places `build/`, `install/`, and `log/` next to `src/`.

The following command deliberately uses Ubuntu's system Python. Use it even if Conda is your default Python, because ROS 2 Jazzy's Ubuntu packages are built for `/usr/bin/python3`:

```bash
cd ~/HornetXII_mono
source /opt/ros/jazzy/setup.bash

colcon build --symlink-install \
  --cmake-args -DPython_EXECUTABLE=/usr/bin/python3 -DPython3_EXECUTABLE=/usr/bin/python3

source install/setup.bash
```

`--cmake-clean-cache` is useful for the first build and after packages are moved. It may be omitted for normal incremental builds.

Every new terminal must source both environments before using the workspace:

```bash
source /opt/ros/jazzy/setup.bash
source ~/HornetXII_mono/install/setup.bash
```

### Run the basic simulation

Start the DAVE world and spawn the test vehicle:

```bash
ros2 launch auv_sims test_sim.launch.py
```

In another sourced terminal, start the current thruster controller:

```bash
ros2 run controller_manager spawner pid_controller
```

Gazebo may take longer on its first run while it downloads Fuel models.

### Run Hornet qualification practice

Start the controller and automatic mission in a sourced terminal first:

```bash
ros2 launch auv_navigation qualification.launch.py autostart:=true
```

It waits for odometry. In another sourced terminal, start a fresh simulation:

```bash
ros2 launch sauvc_world sauvc.launch.py mode:=qualification robot:=hornet
```

Starting in this order avoids leaving the buoyant vehicle drifting without
control while waiting. A robot that already drifted outside the practice bounds
must be reset before a new attempt.

This uses Hornet's eight thrusters and `/model/hornet/odometry` ground truth.
The mission crosses the gate, turns 180 degrees beyond it, crosses back and
holds underwater. Do not start another PID controller or keyboard teleop.
The course and robot are selected explicitly because the general simulation
launch defaults to the finals layout and BlueROV model.

The gate's pose and opening dimensions are read from the same field/model files
as the simulator. See the [navigation guide](src/navigation/README.md) for build,
start/cancel, diagnostics, geometry assumptions and isolated physics checks.
The pool is 50 x 25 m with 1.28 m shallow and 2.0 m deep sections. IMU data is
available for P&L, but this mission uses ground truth instead of localization.

The pool uses Singapore Polytechnic inspired pale ceramic tiles and navy lane
markings. Tile sizes and marking spacing are visual estimates; photographic
sources, assumptions, and asset regeneration instructions are in
[`REFERENCES.md`](src/simulation/sauvc_world/models/pool/REFERENCES.md).
