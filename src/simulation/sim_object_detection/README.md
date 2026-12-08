# sim_object_detection

Fake object detection for the SAUVC simulation. The sim already knows where every
prop is and where the robot is, so this node publishes the detections a real camera
pipeline would, without running a model. Navigation and mission code can be written
and tested against it now, then run unchanged on the vehicle once the real
detector publishes the same topics.

**Simulation only.** It reads Gazebo ground-truth odometry.

## Output

Same contract as the real perception pipeline (Hornet-XII-PL `docs/interfaces.md`):

| | |
|---|---|
| Topic | `/objects/<object_type>/position` (realistic mode: bottom-camera hits on `/bottom/objects/<object_type>/position`) |
| Type | `hornet_interfaces/msg/ObjectPosition` |
| Frame | `map` (the Gazebo world frame in the sim) |
| Stamp | the odometry measurement time |
| `source` | `sim_ground_truth` |
| QoS | reliable, volatile, depth 10 |

- **Object types:** `gate`, `orange_flare`, `yellow_flare`, `red_flare`, `blue_flare`, `red_drum`, `blue_drum` (the same names as `hornet_depth`).
- **One message per detected instance per update**, so subscribers must look at `instance_id` (`red_drum_01`, `red_drum_02`, ...).
- **Nothing is published** for an object that isn't detected.
- **The reported point** is the object's centre; for gates, the centre of the opening.

## Run

Build (from the repo root):

```bash
colcon build --symlink-install --packages-up-to sim_object_detection
source install/setup.bash
```

Start it with the pool sim:

```bash
ros2 launch sauvc_world sauvc.launch.py robot:=hornet fake_detection:=true
ros2 launch sauvc_world sauvc.launch.py robot:=hornet mode:=qualification fake_detection:=true
```

Or start it on its own next to a sim that is already running:

```bash
ros2 launch sim_object_detection fake_detection.launch.py mode:=finals
ros2 launch sim_object_detection fake_detection.launch.py odom_topic:=/model/bluerov2/odometry
```

Check the output:

```bash
ros2 topic echo /objects/gate/position
ros2 topic echo /objects/red_drum/position
```

## Perfect vs realistic

Settings are in [`config/fake_detector.yaml`](config/fake_detector.yaml).

- **`realistic: false` (default).** Perfect ground truth: every prop, every update (10 Hz), exact position, covariance `stddev_base_m²`.
- **`realistic: true`** (or `realistic:=true` on the launch). Closer to a real camera:
  - Only props inside a camera's field of view and range are reported.
  - Front camera: 30° down. Bottom camera: straight down. The mounts are taken from mech's URDF.
  - Position noise is Gaussian with σ = `stddev_base_m + stddev_per_m × range`, and the covariance is set to match.
  - Each visible prop is missed with probability `dropout_prob`.
  - Not modelled: occlusion, the water's effect on visibility, false positives.

The camera FOVs and ranges are placeholders until the cameras are chosen and the pool visibility has been measured.

## Where the prop positions come from

[`sauvc_world/config/field_objects.yaml`](../sauvc_world/config/field_objects.yaml)
is the single list of props. `sauvc.launch.py` spawns them from it and this node
reports them from it, so edit positions there. Each entry's `object_type`,
`instance_id` and `center` are what the detector uses; props without an
`object_type` (the target mat) are spawned but never detected.

## Tests

```bash
colcon test --packages-select sim_object_detection && colcon test-result --verbose
# or, without colcon: cd src/simulation/sim_object_detection && python3 -m pytest test
```

The geometry, FOV, noise and YAML loading live in `sim_object_detection/detector.py`
with no ROS imports, so the tests run without a sim.
