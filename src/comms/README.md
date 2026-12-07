# Comms

[`hornet_can`](hornet_can/README.md) is the receive-first ROS 2 Jazzy CAN
bringup skeleton with standalone codec/safety tests, asynchronous raw JSONL
logging, a receive/log CLI, and an in-memory python-can virtual smoke test.

Default: SocketCAN `can0`, **all application TX off**, unconfirmed sensor/thrust
IDs left null. Physical TX is intentionally unsupported, even with config flags
set; no E-stop payload is guessed. Read the package's confirmed/proposed
protocol table, timing limitations and electrical/firmware checklist before
connecting hardware. The application never provisions network interfaces.
