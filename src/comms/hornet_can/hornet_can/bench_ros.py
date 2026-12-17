"""Opt-in single/group thruster ROS adapter. ROS imports are lazy; bridge unchanged."""
import argparse
import json
import time
from .bench import BenchConfig


def parse_config(argv=None):
    parser = argparse.ArgumentParser(description='ISOLATED THRUSTER BENCH; independent PDB kill required')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--thruster', type=int, choices=range(1, 9), default=None,
                           help='startup-only single wire channel 1..8 (default 3)')
    selection.add_argument('--thrusters', type=int, nargs='+',
                           help='startup-only group of 2..4 distinct wire channels 1..8; shared scalar command')
    parser.add_argument('--interface', choices=('virtual', 'socketcan'), default='virtual')
    parser.add_argument('--channel', default='hornet-t3-bench')
    parser.add_argument('--enable-hardware', action='store_true', help='explicit physical TX confirmation; NEVER default')
    parser.add_argument('--voltage', type=float, required=True, help='explicit measured/selected static supply table V')
    parser.add_argument('--input-mode', choices=('newtons', 'pwm'), default='newtons')
    parser.add_argument('--max-n', type=float, default=2.)
    parser.add_argument('--max-pwm-offset', type=int, default=100)
    parser.add_argument('--max-active-s', type=float, default=2.)
    parser.add_argument('--log-directory', default='~/.ros/hornet_can/bench')
    args = parser.parse_args(argv)
    # Default applied after parsing: some argparse versions (e.g. Python 3.12.3)
    # skip the mutex check when the passed value is the default object (int 3).
    if args.thruster is None:
        args.thruster = 3
    try:
        return BenchConfig(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))


def create_node(config, *, runtime=None):
    """Factory for real rclpy nodes; runtime injection is for virtual integration.

    Use a SingleThreadedExecutor only. No TX worker survives blocked callbacks.
    Commands have no acquisition stamp: freshness is callback monotonic receipt.
    """
    from rclpy.node import Node
    from rclpy.clock import Clock, ClockType
    from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
    from std_msgs.msg import Float64, UInt16, String
    from std_srvs.srv import Trigger
    from .bench_runtime import BenchRuntime

    class CanBenchNode(Node):
        def __init__(self):
            super().__init__('can_bench')
            self.runtime = runtime if runtime is not None else BenchRuntime(config)
            try:
                self.status_pub = self.create_publisher(String, '/comms/bench/status', 1)
                # VOLATILE + depth one prevents retained/backlogged pre-arm input replay.
                qos = QoSProfile(depth=1, durability=DurabilityPolicy.VOLATILE,
                                 reliability=ReliabilityPolicy.RELIABLE)
                if config.thrusters is not None:
                    topic, kind = (('/comms/bench/group/cmd_thrust', Float64)
                                   if config.input_mode == 'newtons' else
                                   ('/comms/bench/group/pwm_us', UInt16))
                else:
                    topic, kind = ((f'/hornet/thruster{config.thruster}/cmd_thrust', Float64)
                                   if config.input_mode == 'newtons' else
                                   (f'/comms/bench/thruster{config.thruster}/pwm_us', UInt16))
                self.command_sub = self.create_subscription(kind, topic, self._command, qos)
                self.arm_srv = self.create_service(Trigger, '/comms/bench/arm', self._arm)
                self.stop_srv = self.create_service(Trigger, '/comms/bench/stop', self._stop)
                self.disarm_srv = self.create_service(Trigger, '/comms/bench/disarm', self._stop)
                # Always wall/steady timers: /clock pauses must not keep stale output running.
                steady = Clock(clock_type=ClockType.STEADY_TIME)
                self.control_timer = self.create_timer(.005, self.runtime.step, clock=steady)
                self.status_timer = self.create_timer(.2, self._status, clock=steady)
            except Exception:
                self.runtime.close()
                super().destroy_node()
                raise

        def _command(self, msg):
            self.runtime.controller.command(msg.data, time.monotonic())

        def _arm(self, request, response):
            response.success, response.message = self.runtime.controller.arm(time.monotonic())
            return response

        def _stop(self, request, response):
            self.runtime.controller.stop(time.monotonic())
            response.success, response.message = True, self.runtime.controller.reason
            return response

        def _status(self):
            self.status_pub.publish(String(data=json.dumps(self.runtime.status(), allow_nan=False)))

        def destroy_node(self):
            self.control_timer.cancel()
            self.status_timer.cancel()
            try:
                self.runtime.close()
            finally:
                super().destroy_node()
            return True

    return CanBenchNode()


def main(argv=None):
    # Reject unsafe configuration BEFORE importing ROS or constructing transport.
    config = parse_config(argv)
    import rclpy
    from rclpy.executors import SingleThreadedExecutor
    rclpy.init(args=[])
    node = None
    executor = SingleThreadedExecutor()
    try:
        node = create_node(config)
        executor.add_node(node)
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        executor.shutdown(timeout_sec=.2)
        if rclpy.ok():
            rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
