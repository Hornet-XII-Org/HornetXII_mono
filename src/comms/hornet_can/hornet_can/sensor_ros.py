"""Receive-only CAN sensor adapter. ROS imports stay optional for mapping tests."""
from copy import deepcopy

from .runtime import validate_config


def receive_config(config):
    """Enable the documented IMU codec, but disable every command TX gate."""
    cfg = deepcopy(config)
    cfg.update(enable_tx=False, protocol_confirmed=False,
               heartbeat_layout_confirmed=False, sensor_protocol_confirmed=True)
    return validate_config(cfg)


def populate_pressure(msg, pressure_pa, stamp, frame_id='pressure_sensor'):
    """Absolute pressure/reference in Pa; zero variance denotes unknown noise."""
    msg.header.stamp = stamp
    msg.header.frame_id = frame_id
    msg.fluid_pressure = float(pressure_pa)
    msg.variance = 0.0
    return msg


def populate_magnetic_field(msg, decoded, stamp, frame_id='mag_link'):
    """Map the v0.9 milligauss decoder to MagneticField's SI tesla units."""
    msg.header.stamp = stamp
    msg.header.frame_id = frame_id
    msg.magnetic_field.x = decoded['mx_mG'] * 1.0e-7
    msg.magnetic_field.y = decoded['my_mG'] * 1.0e-7
    msg.magnetic_field.z = decoded['mz_mG'] * 1.0e-7
    msg.magnetic_field_covariance = [0.0] * 9  # unknown, not measured zero noise
    return msg


def create_node(*, runtime_factory=None, configure_node=None, led_factory=None,
                node_name='can_sensor_bridge', **node_kwargs):
    """Construct sensor publications; default factory is strictly telemetry-only.

    Only the separate vehicle entry point injects its explicitly gated runtime
    and command services. Startup parameters select transport/frames. The receive/log runtime
    retains every delivered frame; this adapter only publishes validated samples.
    """
    import json
    import time
    from collections import Counter
    from rclpy.clock import Clock, ClockType
    from rclpy.node import Node
    from rclpy.qos import qos_profile_sensor_data
    from rclpy.time import Time
    from sensor_msgs.msg import FluidPressure, Imu, MagneticField
    from std_msgs.msg import String
    from .ros_node import populate_imu, sample_metadata, scalar_metadata
    from .runtime import Bridge, load_config
    from .alarms import AlarmState, SpiLed
    from .led_output import LedOutput

    class CanSensorNode(Node):
        def __init__(self):
            super().__init__(node_name, start_parameter_services=False, **node_kwargs)
            self.bridge = None
            self.led = None
            self.led_error = ''
            try:
                path = self.declare_parameter('config_file', '').value
                cfg = load_config(path or None)
                for key in ('interface', 'channel', 'log_directory', 'imu_frame_id'):
                    cfg[key] = self.declare_parameter(key, cfg[key]).value
                self.mag_frame = self.declare_parameter('mag_frame_id', 'mag_link').value
                self.pressure_frame = self.declare_parameter('pressure_frame_id', 'pressure_sensor').value
                for frame in (self.mag_frame, self.pressure_frame):
                    if not isinstance(frame, str) or not frame.strip():
                        raise ValueError('sensor frame IDs must be nonempty strings')
                self.alarms = AlarmState(
                    leak_threshold_pa=self.declare_parameter('leak_threshold_kpa', 114.0).value * 1000.0,
                    battery_threshold_v=self.declare_parameter('battery_threshold_v', 14.8).value)
                self.led_enabled = self.declare_parameter('led_enabled', False).value
                pixel_count = self.declare_parameter('led_pixel_count', 30).value
                if type(self.led_enabled) is not bool or type(pixel_count) is not int or not 1 <= pixel_count <= 1024:
                    raise ValueError('LED enable must be boolean; pixel count must be 1..1024')
                self.bridge = (runtime_factory(self, receive_config(cfg))
                               if runtime_factory else Bridge(receive_config(cfg)))
                if self.led_enabled:
                    try:
                        self.led = LedOutput(led_factory or SpiLed, pixel_count=pixel_count)
                    except Exception as exc:
                        self.led_error = str(exc)
                        self.get_logger().error('LED unavailable; CAN continues: ' + self.led_error)
                self.sensor_counts = Counter()
                self.reported_io_fault = False
                qos = qos_profile_sensor_data
                self.imu_pub = self.create_publisher(Imu, '/sensors/imu', qos)
                self.imu_meta_pub = self.create_publisher(String, '/sensors/imu/can_metadata', qos)
                self.mag_pub = self.create_publisher(MagneticField, '/sensors/magnetic_field', qos)
                self.pressure_pub = self.create_publisher(FluidPressure, '/sensors/depth', qos)
                self.surface_pub = self.create_publisher(
                    FluidPressure, '/sensors/depth/surface_pressure', qos)
                self.scalar_pub = self.create_publisher(String, '/sensors/can', qos)
                self.status_pub = self.create_publisher(String, '/comms/can/status', 1)
                if configure_node is not None:
                    configure_node(self)
                steady = Clock(clock_type=ClockType.STEADY_TIME)
                self.poll_timer = self.create_timer(.001, self.poll, clock=steady)
                self.status_timer = self.create_timer(1.0, self.report, clock=steady)
                self.alarm_timer = self.create_timer(.1, self.update_led, clock=steady)
                self.get_logger().info(
                    f"{'VEHICLE TX ENABLED; STARTUP STOPPED' if getattr(self.bridge, 'vehicle_tx_enabled', False) else 'RX ONLY'} "
                    f"{cfg['interface']}:{cfg['channel']}; raw IMU + magnetic field (T) + "
                    f"absolute/baseline pressure (Pa); approximate host receive stamps; "
                    f"no TF/axis remapping or magnetic calibration; raw log: {self.bridge.log.path}")
            except Exception:
                if self.bridge is not None:
                    self.bridge.close()
                if self.led is not None:
                    try:
                        self.led.close()
                    except Exception:
                        pass
                super().destroy_node()
                raise

        def poll(self):
            for sample in self.bridge.poll():
                stamp = Time(nanoseconds=sample['receive_wall_ns']).to_msg()
                self.imu_pub.publish(populate_imu(
                    Imu(), sample, stamp, self.bridge.config['imu_frame_id']))
                self.imu_meta_pub.publish(String(data=sample_metadata(sample)))
                self.sensor_counts['imu_published'] += 1
            for event in self.bridge.decoded_events:
                self.alarms.update(event['id'], event['decoded'], event['receive_monotonic'])
                self.scalar_pub.publish(String(data=scalar_metadata(event)))
                stamp = Time(nanoseconds=event['host_wall_ns']).to_msg()
                decoded = event['decoded']
                if event['id'] == 0x20:
                    pressure, surface = decoded['pressure_pa'], decoded['surface_pressure_pa']
                    # A missing/zero reference must not masquerade as calibrated depth.
                    if pressure is None or surface is None or pressure <= 0 or surface <= 0:
                        self.sensor_counts['pressure_pairs_rejected'] += 1
                        continue
                    self.pressure_pub.publish(populate_pressure(
                        FluidPressure(), pressure, stamp, self.pressure_frame))
                    self.surface_pub.publish(populate_pressure(
                        FluidPressure(), surface, stamp, self.pressure_frame))
                    self.sensor_counts['pressure_pairs_published'] += 1
                elif event['id'] == 0x23:
                    if not any(decoded[key] for key in ('mx_mG', 'my_mG', 'mz_mG')):
                        self.sensor_counts['zero_magnetic_fields_rejected'] += 1
                        continue
                    self.mag_pub.publish(populate_magnetic_field(
                        MagneticField(), decoded, stamp, self.mag_frame))
                    self.sensor_counts['magnetic_fields_published'] += 1
            if self.bridge.io_fault and not self.reported_io_fault:
                self.reported_io_fault = True
                self.get_logger().error(self.bridge.safety.reason + '; restart receiver after fixing CAN')

        def update_led(self):
            if self.led is None:
                return
            try:
                now = time.monotonic()
                self.led.set_color(self.alarms.color(
                    now, bridge_healthy=self.bridge.led_healthy(now)))
            except Exception as exc:
                self.led_error = str(exc)
                self.get_logger().error('LED write failed; CAN continues: ' + self.led_error)
                try:
                    self.led.close(wait=False)
                except Exception:
                    pass
                self.led = None

        def report(self):
            status = self.bridge.status()
            status['alarms'] = self.alarms.status(time.monotonic())
            status['led'] = {'enabled': self.led_enabled, 'error': self.led_error,
                             'bridge_healthy': self.bridge.led_healthy(time.monotonic())}
            status['sensor_publications'] = dict(self.sensor_counts)
            self.status_pub.publish(String(data=json.dumps(status, allow_nan=False)))

        def destroy_node(self):
            self.poll_timer.cancel()
            self.status_timer.cancel()
            self.alarm_timer.cancel()
            try:
                self.bridge.close()
            finally:
                if self.led is not None:
                    try:
                        self.led.close()
                    except Exception as exc:
                        self.led_error = str(exc)
                destroyed = super().destroy_node()
            return destroyed

    return CanSensorNode()


def main(args=None):
    import rclpy
    from rclpy.executors import ExternalShutdownException, SingleThreadedExecutor

    rclpy.init(args=args)
    node = None
    executor = SingleThreadedExecutor()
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