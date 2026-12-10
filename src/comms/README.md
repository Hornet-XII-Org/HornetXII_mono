# Comms

[`hornet_can`](hornet_can/README.md) is the receive-first ROS 2 Jazzy CAN
bringup package with a confirmed CAN identifier registry, named asynchronous raw
JSONL logging, a receive-only heartbeat dashboard, standalone codec/safety tests,
and in-memory python-can codec and heartbeat smoke demos (no hardware required).

Default: SocketCAN `can0`, **all application TX off**, proposed sensor/thrust
codec ID selections left null (the monitoring registry is complete).
Physical TX is intentionally unsupported, even with config flags
set; no E-stop payload is guessed. Read the package's confirmed/proposed
protocol table, timing limitations and electrical/firmware checklist before
connecting hardware. The application never provisions network interfaces.
