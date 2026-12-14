"""Explicitly gated eight-thruster ROS adapter plus the sensor/LED publications.

Default is telemetry only. This executable does not launch a controller/mission,
arm automatically or configure a CAN interface. Never run a powered test dry.
"""


def create_node(**node_kwargs):
    from rclpy.clock import Clock, ClockType
    from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
    from std_msgs.msg import Float64
    from std_srvs.srv import Trigger
    from .sensor_ros import create_node as create_sensor_node
    from .vehicle_runtime import VehicleBridge

    def make_runtime(node, receive_cfg):
        options = {name: node.declare_parameter(name, False).value for name in (
            'enable_tx', 'enable_hardware', 'protocol_confirmed', 'mapping_confirmed')}
        values = {
            'voltage': node.declare_parameter('thruster_voltage_v', 0.0).value,
            'thrust_limits_n': node.declare_parameter('thrust_limits_n', [2.0] * 8).value,
            'thrust_signs': node.declare_parameter('thrust_signs', [1] * 8).value,
            'pwm_min_us': node.declare_parameter('pwm_min_us', 1400).value,
            'pwm_max_us': node.declare_parameter('pwm_max_us', 1600).value,
            'command_timeout_s': node.declare_parameter('command_timeout_s', .25).value,
            'max_skew_s': node.declare_parameter('max_skew_s', .05).value,
            'initial_command_timeout_s': node.declare_parameter('initial_command_timeout_s', 1.0).value,
            'max_active_s': node.declare_parameter('max_active_s', 60.0).value,
            'ignore_servo_stale': node.declare_parameter('ignore_servo_stale', False).value,
        }
        vehicle_config = None
        if options['enable_tx']:
            from .vehicle_control import VehicleConfig
            vehicle_config = VehicleConfig(**values)
        return VehicleBridge(receive_cfg, vehicle_config=vehicle_config, **options)

    def attach_commands(node):
        qos = QoSProfile(depth=1, durability=DurabilityPolicy.VOLATILE,
                         reliability=ReliabilityPolicy.RELIABLE)
        node.command_subscriptions = [node.create_subscription(
            Float64, f'/hornet/thruster{index + 1}/cmd_thrust',
            lambda message, info, channel=index: node.bridge.command(
                channel, message.data,
                received_timestamp_ns=info.get('received_timestamp')), qos)
            for index in range(8)]

        def arm(request, response):
            response.success, response.message = node.bridge.arm()
            return response

        def stop(request, response):
            node.bridge.stop()
            response.success = True
            response.message = 'stop latched; restart required; CAN neutral is not a physical stop guarantee'
            return response

        node.arm_service = node.create_service(Trigger, '/comms/can/arm', arm)
        node.stop_service = node.create_service(Trigger, '/comms/can/stop', stop)
        node.disarm_service = node.create_service(Trigger, '/comms/can/disarm', stop)
        vehicle_status = node.bridge.status()['vehicle']
        node.get_logger().info(
            'Vehicle startup ' + vehicle_status['state'] + '; configuration=' +
            str(vehicle_status['configuration']) +
            '; input Float64 newtons; explicit arm/neutral ACK and eight fresh channels required')
        previous = [None]

        def report_transition():
            status = node.bridge.status()['vehicle']
            current = (status['state'], status['reason'])
            if current != previous[0]:
                previous[0] = current
                message = 'vehicle ' + current[0] + ': ' + current[1]
                if current[0] == 'FAULT':
                    node.get_logger().error(message)
                else:
                    node.get_logger().info(message)

        node.vehicle_transition_timer = node.create_timer(
            .05, report_transition, clock=Clock(clock_type=ClockType.STEADY_TIME))

    return create_sensor_node(node_name='can_vehicle_bridge', runtime_factory=make_runtime,
                              configure_node=attach_commands, **node_kwargs)


def main(args=None):
    import rclpy
    from rclpy.executors import ExternalShutdownException, SingleThreadedExecutor

    rclpy.init(args=args)
    executor = SingleThreadedExecutor()
    node = None
    try:
        node = create_node()
        executor.add_node(node)
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if node is not None:
            node.destroy_node()
        executor.shutdown()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
