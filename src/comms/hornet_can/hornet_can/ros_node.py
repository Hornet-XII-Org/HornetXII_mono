"""ROS 2 adapter. Imports remain optional for standalone core tests."""
import json
import time
from .runtime import Bridge, load_config


def populate_imu(msg, sample, stamp, frame_id='imu_link'):
    msg.header.stamp = stamp
    msg.header.frame_id = frame_id
    msg.orientation.x = msg.orientation.y = msg.orientation.z = 0.0
    msg.orientation.w = 1.0
    msg.orientation_covariance = [-1.0] + [0.0]*8  # orientation unavailable, NOT identity measurement
    msg.linear_acceleration_covariance = [0.0]*9  # unknown covariance per message convention
    msg.angular_velocity_covariance = [0.0]*9
    for name, values in (('linear_acceleration', sample['acceleration']),
                         ('angular_velocity', sample['angular_velocity'])):
        vector = getattr(msg, name)
        vector.x, vector.y, vector.z = values
    return msg


def sample_metadata(sample):
    return json.dumps({**sample, 'header_time_source': 'host_system_receive_approximate'}, allow_nan=False)


def scalar_metadata(event):
    return json.dumps({**event, 'header_time_source': 'host_system_receive_approximate'}, allow_nan=False)


def main(args=None):
    import rclpy
    from rclpy.node import Node
    from rclpy.time import Time
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import Imu
    from std_msgs.msg import Float64, String
    from std_srvs.srv import Trigger

    class CanNode(Node):
        def __init__(self):
            super().__init__('hornet_can')
            path = self.declare_parameter('config_file', '').value
            self.bridge = Bridge(load_config(path or None))
            self.imu_pub = self.create_publisher(Imu, '/sensors/imu', qos_profile_sensor_data)
            self.meta_pub = self.create_publisher(String, '/sensors/imu/can_metadata', qos_profile_sensor_data)
            self.scalar_pub = (self.create_publisher(String, '/sensors/can', qos_profile_sensor_data)
                               if self.bridge.config['publish_can_scalars'] else None)
            self.status_pub = self.create_publisher(String, '/comms/can/status', 1)
            self.subscriptions_keepalive = [
                self.create_subscription(Float64, f'/hornet/thruster{i+1}/cmd_thrust',
                    lambda msg, index=i: self.bridge.safety.update(index, msg.data, time.monotonic()), 1)
                for i in range(8)]
            self.arm_service = self.create_service(Trigger, '/comms/can/arm', self.arm)
            self.disarm_service = self.create_service(Trigger, '/comms/can/disarm', self.disarm)
            self.poll_timer = self.create_timer(.001, self.poll)
            self.status_timer = self.create_timer(1., self.report)
            self.get_logger().info('Physical TX unsupported; startup DISARMED; raw log: ' + str(self.bridge.log.path))

        def arm(self, request, response):
            response.success = self.bridge.safety.arm(time.monotonic())
            response.message = (self.bridge.safety.reason if response.success else
                                'Arm rejected: TX gates, virtual-only policy, or latched FAULT')
            return response

        def disarm(self, request, response):
            self.bridge.safety.disarm()
            response.success = self.bridge.safety.state != 'ARMED'
            response.message = self.bridge.safety.reason + '; neutral PWM is not a physical stop guarantee'
            return response

        def poll(self):
            for sample in self.bridge.poll():
                stamp = Time(nanoseconds=sample['receive_wall_ns']).to_msg()
                self.imu_pub.publish(populate_imu(Imu(), sample, stamp, self.bridge.config['imu_frame_id']))
                self.meta_pub.publish(String(data=sample_metadata(sample)))
            if self.scalar_pub is not None:
                for event in self.bridge.decoded_events:
                    self.scalar_pub.publish(String(data=scalar_metadata(event)))

        def report(self):
            status = self.bridge.status()
            self.status_pub.publish(String(data=json.dumps(status)))
            if status['log'].get('errors', 0) or status['log'].get('dropped', 0) or status['state'] == 'FAULT':
                self.get_logger().warning(json.dumps(status))

    rclpy.init(args=args)
    node = None
    try:
        node = CanNode()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.bridge.close()
            node.get_logger().info(json.dumps(node.bridge.status()))
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
