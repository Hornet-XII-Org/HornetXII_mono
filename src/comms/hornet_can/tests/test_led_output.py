"""A blocked optional LED backend must never block the CAN control executor."""
import importlib
import importlib.util
from threading import Event
import time

import pytest


def output_type():
    assert importlib.util.find_spec('hornet_can.led_output'), 'nonblocking LED output missing'
    return importlib.import_module('hornet_can.led_output').LedOutput


def test_blocked_spi_is_off_executor_and_shutdown_is_bounded():
    entered, release, finished = Event(), Event(), Event()

    class BlockingLed:
        def __init__(self, pixel_count):
            assert pixel_count == 30

        def set_color(self, color):
            entered.set()
            release.wait(timeout=5)

        def close(self):
            finished.set()

    led = output_type()(BlockingLed, pixel_count=30)
    try:
        led.set_color((64, 0, 0))
        assert entered.wait(timeout=1)
        started = time.monotonic()
        for _ in range(1000):
            led.set_color((0, 0, 64))
        led.close()
        assert time.monotonic() - started < .5
        assert 'stalled' in led.error
    finally:
        release.set()
        led.close()
    assert finished.wait(timeout=1)


@pytest.mark.parametrize('stage', ['constructor', 'write'])
@pytest.mark.parametrize('exception_type', [RuntimeError, Exception])
def test_messageless_failure_rejects_further_colors(stage, exception_type):
    finished = Event()

    class FailingLed:
        def __init__(self, pixel_count):
            if stage == 'constructor':
                raise exception_type()

        def set_color(self, color):
            raise exception_type('')

        def close(self):
            finished.set()

    led = output_type()(FailingLed)
    try:
        assert led.ready.wait(timeout=1)
        if stage == 'write':
            led.set_color((64, 0, 0))
            assert finished.wait(timeout=1)
        assert led.error == exception_type.__name__
        with pytest.raises(RuntimeError, match=exception_type.__name__):
            led.set_color((0, 0, 64))
    finally:
        led.close()


@pytest.mark.parametrize('stage', ['constructor', 'cleanup'])
def test_stalled_startup_or_cleanup_never_blocks_caller(stage):
    from threading import get_ident

    entered, release, finished = Event(), Event(), Event()
    caller = get_ident()
    worker_ids = []

    class BlockingLed:
        def __init__(self, pixel_count):
            worker_ids.append(get_ident())
            if stage == 'constructor':
                entered.set()
                release.wait(timeout=5)

        def set_color(self, color):
            worker_ids.append(get_ident())

        def close(self):
            worker_ids.append(get_ident())
            if stage == 'cleanup':
                entered.set()
                release.wait(timeout=5)
            finished.set()

    started = time.monotonic()
    led = output_type()(BlockingLed)
    try:
        assert time.monotonic() - started < .5
        if stage == 'constructor':
            assert entered.wait(timeout=1)
            assert not led.ready.is_set()
        else:
            assert led.ready.wait(timeout=1)
            led.close(wait=False)
            assert entered.wait(timeout=1)
        started = time.monotonic()
        if stage == 'constructor':
            led.set_color((64, 0, 0))
        led.close(wait=False)
        led.close()
        assert time.monotonic() - started < .5
        assert 'stalled' in led.error
    finally:
        release.set()
        led.close()
    assert finished.wait(timeout=1)
    assert worker_ids and all(identity != caller for identity in worker_ids)
    assert len(set(worker_ids)) == 1


def test_messageless_cleanup_failure_is_observable():
    class FailingCleanup:
        def __init__(self, pixel_count):
            pass

        def close(self):
            raise RuntimeError()

    led = output_type()(FailingCleanup)
    assert led.ready.wait(timeout=1)
    led.close()
    assert led.error == 'RuntimeError'


def test_driver_initialization_failure_is_observable_without_hardware():
    def fail(pixel_count):
        raise RuntimeError('fake SPI init failed')

    led = output_type()(fail)
    try:
        assert led.ready.wait(timeout=1)
        assert 'SPI init failed' in led.error
        with pytest.raises(RuntimeError, match='SPI init failed'):
            led.set_color((64, 0, 0))
    finally:
        led.close()
