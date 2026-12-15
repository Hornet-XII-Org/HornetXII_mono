#!/usr/bin/env python3
"""Standalone advisory SPI NeoPixel LED monitor driven by /comms/can/status.

Runs completely decoupled from the C++ CAN bridge so SPI driver failures or
stalls can never affect CAN control or thruster safety.

Color semantics (0.5 s per phase):
  - Red / Off:              Leak pressure (0x001) < leak_threshold_kpa (default 114 kPa)
  - Blue / Off:             Either battery (0x050) < battery_threshold_v (default 14.8 V)
  - Red / Off / Blue / Off: Both leak and battery alarms active simultaneously
  - Green / Off:            Bridge healthy + fresh valid leak & battery telemetry, no alarms
  - Amber / Off:            Waiting for bridge/telemetry, stale readings, or bridge fault
"""

import json
import math
import time


def compute_led_color(status_msg, status_age_s, now_s, *,
                      leak_threshold_pa=114000.0,
                      battery_threshold_v=14.8,
                      stale_after_s=2.0,
                      half_period_s=0.5):
    """Pure decision function: returns an (R, G, B) tuple in 0..64."""
    leak_alarm = None
    battery_alarm = None
    bridge_healthy = False

    if (isinstance(status_msg, dict) and status_age_s is not None
            and 0.0 <= status_age_s <= stale_after_s):
        bridge_healthy = bool(status_msg.get('bridge_healthy', False))
        tel = status_msg.get('telemetry') or {}

        leak_pa = tel.get('leak_pa')
        leak_age = tel.get('leak_age_s')
        if (isinstance(leak_pa, (int, float)) and math.isfinite(leak_pa) and leak_pa >= 0.0
                and isinstance(leak_age, (int, float)) and math.isfinite(leak_age)
                and 0.0 <= (leak_age + status_age_s) <= stale_after_s):
            leak_alarm = leak_pa < leak_threshold_pa

        b1 = tel.get('batt1_v')
        b2 = tel.get('batt2_v')
        pwr_age = tel.get('power_age_s')
        if (isinstance(pwr_age, (int, float)) and math.isfinite(pwr_age)
                and 0.0 <= (pwr_age + status_age_s) <= stale_after_s):
            valid = [v for v in (b1, b2)
                     if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0.0]
            if any(v < battery_threshold_v for v in valid):
                battery_alarm = True
            elif len(valid) == 2:
                battery_alarm = False

    slots = 4 if (leak_alarm and battery_alarm) else 2
    phase = int((now_s % (half_period_s * slots)) / half_period_s)
    if phase % 2 == 1:
        return (0, 0, 0)
    if leak_alarm and (not battery_alarm or phase == 0):
        return (64, 0, 0)
    if battery_alarm:
        return (0, 0, 64)
    if bridge_healthy and leak_alarm is False and battery_alarm is False:
        return (0, 64, 0)
    return (64, 32, 0)


class SpiLedStrip:
    """Thin wrapper over adafruit neopixel_spi (GRB, 30 pixels default)."""

    def __init__(self, pixel_count=30):
        import board
        import neopixel_spi

        self._spi = board.SPI()
        self._pixels = neopixel_spi.NeoPixel_SPI(
            self._spi, pixel_count, pixel_order=neopixel_spi.GRB, auto_write=False)
        self._last = None

    def set_color(self, rgb):
        color = tuple(rgb)
        if color != self._last:
            self._pixels.fill(color)
            self._pixels.show()
            self._last = color

    def close(self):
        try:
            self._pixels.fill((0, 0, 0))
            self._pixels.show()
        except Exception:
            pass
        for res in (self._pixels, self._spi):
            try:
                deinit = getattr(res, 'deinit', None)
                if callable(deinit):
                    deinit()
            except Exception:
                pass


def main(args=None):
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from rclpy.node import Node
    from std_msgs.msg import String

    class CanLedNode(Node):
        def __init__(self):
            super().__init__('can_led_node')
            self.pixel_count = int(self.declare_parameter('led_pixel_count', 30).value)
            self.leak_threshold_pa = float(self.declare_parameter('leak_threshold_kpa', 114.0).value) * 1000.0
            self.battery_threshold_v = float(self.declare_parameter('battery_threshold_v', 14.8).value)
            self.stale_after_s = float(self.declare_parameter('stale_after_s', 2.0).value)

            self._latest_status = None
            self._latest_rx_s = None
            self._strip = None

            try:
                self._strip = SpiLedStrip(self.pixel_count)
                self.get_logger().info(
                    f'SPI LED strip ready ({self.pixel_count} pixels; '
                    f'leak<{self.leak_threshold_pa/1000:.1f} kPa, batt<{self.battery_threshold_v:.1f} V)')
            except Exception as exc:
                self.get_logger().error(f'SPI LED driver unavailable; LED node staying idle: {exc}')

            self.create_subscription(String, '/comms/can/status', self._on_status, 1)
            self.create_timer(0.1, self._tick)

        def _on_status(self, msg):
            try:
                self._latest_status = json.loads(msg.data)
                self._latest_rx_s = time.monotonic()
            except Exception:
                pass

        def _tick(self):
            if self._strip is None:
                return
            now = time.monotonic()
            age = None if self._latest_rx_s is None else (now - self._latest_rx_s)
            color = compute_led_color(
                self._latest_status, age, now,
                leak_threshold_pa=self.leak_threshold_pa,
                battery_threshold_v=self.battery_threshold_v,
                stale_after_s=self.stale_after_s)
            try:
                self._strip.set_color(color)
            except Exception as exc:
                self.get_logger().error(f'SPI LED write failed; disabling strip: {exc}')
                self._strip.close()
                self._strip = None

        def destroy_node(self):
            if self._strip is not None:
                self._strip.close()
                self._strip = None
            return super().destroy_node()

    rclpy.init(args=args)
    node = CanLedNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
