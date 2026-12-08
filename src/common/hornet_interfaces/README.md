# Shared interface package , no runtime node

`hornet_interfaces` uses ament_cmake/rosidl to generate three message types: `StereoObservation`, `ObjectPosition`, and `SourceSelection`. The calibration/depth packages otherwise use Python. The messages define typed contracts so members can work independently.

Build with `colcon` before using the generated Python imports. See [docs/interfaces.md](https://github.com/Hornet-XII-Org/Hornet-XII-PL/blob/main/docs/interfaces.md) in Hornet-XII-PL for exact field meaning, topic names, frames, QoS, timestamps, missing-data behavior and source handover. Review changes with every affected producer and consumer owner before merging. Do not change an input/output type in just one node.

Copied unchanged from Hornet-XII-PL (`hornet_interfaces/`, commit 72eb8f6) so mono packages, such as the simulator's fake object detector, can publish the same messages. Keep the `.msg` files identical in both repos until Hornet-XII-PL moves into mono.
