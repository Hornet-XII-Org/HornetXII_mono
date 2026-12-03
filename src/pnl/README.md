# Perception and Localization

This directory contains filtering, pose-estimation, perception and VIO
packages.

## Packages

- [`hornet_localization`](hornet_localization/README.md) provides the current
  IMU-to-odometry ROS 2 interface and its automated tests. It was migrated
  from `Hornet-XII-PL` after that repository's localization PR was merged.

The current localization estimator is an experimental IMU-only baseline. It
is useful for interface and simulator integration, but it is not a stable
absolute-position source. The team plans to replace or fuse this baseline
with the EKF implementation before relying on it on the vehicle.
