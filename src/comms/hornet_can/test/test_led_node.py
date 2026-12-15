"""Unit tests for the standalone Python LED decision logic."""
import importlib.util
from pathlib import Path


def _load_led_module():
    path = Path(__file__).resolve().parents[1] / 'scripts' / 'can_led_node.py'
    spec = importlib.util.spec_from_file_location('can_led_node', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_healthy_green_heartbeat():
    led = _load_led_module()
    status = {
        'bridge_healthy': True,
        'telemetry': {
            'leak_pa': 120000.0, 'leak_age_s': 0.1,
            'batt1_v': 16.0, 'batt2_v': 16.1, 'power_age_s': 0.1,
        },
    }
    assert [led.compute_led_color(status, 0.1, t) for t in (0.0, 0.5, 1.0, 1.5)] == [
        (0, 64, 0), (0, 0, 0), (0, 64, 0), (0, 0, 0)]


def test_waiting_or_fault_shows_amber():
    led = _load_led_module()
    assert led.compute_led_color(None, None, 0.0) == (64, 32, 0)
    assert led.compute_led_color(None, None, 0.5) == (0, 0, 0)
    unhealthy = {
        'bridge_healthy': False,
        'telemetry': {
            'leak_pa': 120000.0, 'leak_age_s': 0.1,
            'batt1_v': 16.0, 'batt2_v': 16.1, 'power_age_s': 0.1,
        },
    }
    assert led.compute_led_color(unhealthy, 0.1, 0.0) == (64, 32, 0)


def test_leak_and_battery_alarms_override_health():
    led = _load_led_module()
    both = {
        'bridge_healthy': True,
        'telemetry': {
            'leak_pa': 103000.0, 'leak_age_s': 0.1,
            'batt1_v': 14.0, 'batt2_v': 16.0, 'power_age_s': 0.1,
        },
    }
    assert [led.compute_led_color(both, 0.1, t) for t in (0.0, 0.5, 1.0, 1.5)] == [
        (64, 0, 0), (0, 0, 0), (0, 0, 64), (0, 0, 0)]
