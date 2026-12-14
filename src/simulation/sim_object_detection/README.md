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
ros2 launch sauvc_world sauvc.launch.py robot:=hornet mode:=arena fake_detection:=true
```

`mode:=arena` is the 2027 arena with qualification and finals together: the finals
props plus three qualification gates. The gates are all `gate`; tell them apart by
`instance_id` (`gate_01` is the finals gate, `qualification_gate_01..03` the
qualification ones). The Surfacing Square is in the world but is not reported, since
the detection contract has no class for it yet.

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

## Stereo mode: realistic front-camera depth

`stereo:=true` tests PL's real stereo depth code (`pnl/depth_estimation`, `hornet_depth`)
in the sim, without needing a trained detector:

```
prop + robot ground truth ──▶ fake_detector: project into the left & right front cameras,
                              add pixel noise ──/front/detections/<type> (StereoObservation)──▶
                              depth_estimation_node: triangulate ──▶ /objects/<type>/position
```

```bash
ros2 launch sauvc_world sauvc.launch.py robot:=hornet mode:=qualification fake_detection:=true stereo:=true
# or next to a running sim:
ros2 launch sim_object_detection fake_detection.launch.py mode:=qualification stereo:=true
ros2 topic echo /objects/gate/position          # now from hornet_depth, source: object_detection
ros2 topic echo /perception/selection/gate      # why a position was or wasn't published
```

- **Implies realistic mode.** The stereo pair replaces the `front` camera; the bottom camera works as before.
- **Error grows with range, like real stereo.** With 1 px centre noise, measured over 500 samples each:

  | Range | Position error (RMS) | σ reported by the depth node |
  |---|---|---|
  | 1.2 m | 0.02 m | 0.02 m |
  | 2.3 m | 0.10 m | 0.10 m |
  | 3.5 m | 0.24 m | 0.24 m |
  | 5.8 m | 0.73 m | 0.71 m |
  | 9.2 m | 1.79 m | 1.96 m |

  The depth node withholds positions with σ above `max_position_stddev_m` (0.5 m in
  `hornet_depth/config/depth.yaml`), so **props further than about 5 m are not reported**.
- **One calibration for both sides.** The fake detector projects with, and the depth node
  triangulates with, the same files: `hornet_front_camera/config/sim/{left,right}.yaml`.
  They are the ideal pinhole model of the Gazebo cameras (640×480, 1.05 rad FOV, 0.12 m
  baseline from mech's URDF). A test checks them against the URDF.
- **TF.** The fake detector broadcasts `map → sim_front_left_rect_optical_frame` from ground
  truth at each observation's stamp. It is a separate branch of the TF tree, so it does not
  conflict with localization's `odom → base_link`.
- **Settings** are under `stereo_rig` in [`config/fake_detector.yaml`](config/fake_detector.yaml):
  `pixel_stddev_px`, ranges, and `sources` (add `color_threshold` to exercise the depth node's
  near/far source switching).
- Not modelled: detector bias (box centre ≠ object centre), wrong left/right matches,
  occlusion, false positives, and pose error (the TF is ground truth).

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
with no ROS imports, so the tests run without a sim. `test/test_stereo.py` round-trips
fake stereo pixels through `hornet_depth`'s actual triangulation.
