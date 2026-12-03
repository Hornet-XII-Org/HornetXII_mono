# Hornet XII thruster layout (for controls)

Status: **sim placeholder, pending mech confirmation** (2026-12-03).
Source of truth in code: `hornet_sim/config/hornet_params.yaml` (`thrusters:`).

## Reference frame: `base_link`

- Origin: SolidWorks **Coordinate System1** in `assembly_software_test.SLDASM`,
  within ~1 mm of the hull's centre in x/y; about 10 mm below the main plate.
  Centre of mass is at (-0.001, 0.000, +0.008) m, i.e. almost on the origin.
- Axes (ROS convention, right-handed): **+x forward, +y left, +z up**.
- Units: metres. Angles: radians.
- NOT the SolidWorks model origin (Y-up, ~7 cm lower). Measure with the Measure
  tool's coordinate-system dropdown set to Coordinate System1.

## Thrusters (Blue Robotics T200, numbering from the team's top-view picture)

`dir` = unit direction of the force **on the robot** for a **positive** command.

| # | Location | x (m) | y (m) | z (m) | dir x | dir y | dir z | Positive command pushes robot |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 1 | front-right, horizontal | +0.249 | −0.127 | −0.010 | +0.707 | +0.707 | 0 | forward + left |
| 2 | front-left, horizontal  | +0.249 | +0.125 | −0.012 | +0.707 | −0.707 | 0 | forward + right |
| 3 | rear-right, horizontal  | −0.251 | −0.128 | −0.012 | −0.707 | +0.707 | 0 | back + left |
| 4 | rear-left, horizontal   | −0.251 | +0.125 | −0.010 | −0.707 | −0.707 | 0 | back + right |
| 5 | front-right, vertical   | +0.148 | −0.161 | +0.138 | 0 | 0 | −1 | down |
| 6 | front-left, vertical    | +0.153 | +0.158 | +0.138 | 0 | 0 | −1 | down |
| 7 | rear-right, vertical    | −0.155 | −0.161 | +0.138 | 0 | 0 | −1 | down |
| 8 | rear-left, vertical     | −0.150 | +0.158 | +0.138 | 0 | 0 | −1 | down |

How these were obtained: positions are thruster centres found from the CAD mesh
(±1 cm); directions from the team's force-arrow drawing (horizontal) and
"vertical thrusters push down on positive" (vertical). All 8 verified in Gazebo by
firing each one alone and checking the direction of motion and of rotation.

Thrust limits in the sim: **+44 N / −34 N** per thruster (T200 at 14 V, linearly
interpolated from the spec's 12 V and 16 V values; elect to confirm from the
Blue Robotics performance data).

## Thruster allocation matrix (TAM)

Column i = [ d_i ; r_i × d_i ], rows = [Fx, Fy, Fz, Mx, My, Mz] in base_link,
moments about the base_link origin. `wrench = TAM · thrust` (thrust in N).

```
        T1       T2       T3       T4       T5       T6       T7       T8
Fx   0.7071   0.7071  -0.7071  -0.7071   0        0        0        0
Fy   0.7071  -0.7071   0.7071  -0.7071   0        0        0        0
Fz   0        0        0        0       -1       -1       -1       -1
Mx   0.0071  -0.0085   0.0085  -0.0071   0.161   -0.158    0.161   -0.158
My  -0.0071  -0.0085   0.0085   0.0071   0.148    0.153   -0.155   -0.150
Mz   0.2659  -0.2645  -0.2680   0.2659   0        0        0        0
```

Rank 6: all six degrees of freedom are controllable.

Moore-Penrose pseudo-inverse (8×6), `thrust = pinv · wrench_desired`, the
minimum-total-squared-thrust solution (no saturation handling):

```
        Fx       Fy       Fz       Mx       My       Mz
T1   0.3524   0.3547   0        0        0        0.9391
T2   0.3547  -0.3547   0        0        0       -0.9403
T3  -0.3524   0.3524   0        0        0       -0.9403
T4  -0.3547  -0.3524   0        0        0        0.9391
T5   0.0197  -0.0192  -0.2493   1.5933   1.6502   0
T6   0.0166   0.0153  -0.2540  -1.5415   1.6502   0
T7  -0.0166  -0.0153  -0.2460   1.5415  -1.6502   0
T8  -0.0197   0.0192  -0.2507  -1.5933  -1.6502   0
```

Notes for the controller:
- Sim topics: `/hornet/thruster1/cmd_thrust` … `thruster8` (`std_msgs/Float64`, newtons).
  Ground truth: `/model/hornet/odometry`.
- Horizontal thrusters sit ~1 cm below the origin, so they make tiny roll/pitch
  moments (the ±0.007 terms); the vertical thrusters cancel them.
- Robot is ~1.7 N positively buoyant in the sim (floats up slowly).
- Recompute both matrices if mech changes any position: they are generated from
  the YAML table above.
