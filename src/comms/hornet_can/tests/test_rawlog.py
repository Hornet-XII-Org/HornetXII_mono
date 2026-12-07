import importlib.util
import importlib
import json
import threading


def logmodule():
    assert importlib.util.find_spec('hornet_can.rawlog'), 'logger implementation missing'
    return importlib.import_module('hornet_can.rawlog')


def test_session_jsonl_includes_unknown_and_malformed_frames(tmp_path):
    m = logmodule()
    log = m.SessionLog(tmp_path, capacity=4)
    for record in ({'id': 0x777, 'data': 'dead'}, {'id': 0x301, 'data': '00', 'dlc': 8}):
        log.record(record)
    log.close()
    lines = [json.loads(x) for x in log.path.read_text().splitlines()]
    assert [r['id'] for r in lines] == [0x777, 0x301]
    assert log.counters['written'] == 2
    assert log.counters['dropped'] == 0
    other = m.SessionLog(tmp_path)
    other.close()
    assert other.path != log.path


def test_bounded_queue_drops_and_disk_errors_observable(tmp_path):
    m = logmodule()
    started, release = threading.Event(), threading.Event()
    def broken_writer(record):
        started.set()
        release.wait(2)
        raise OSError('disk full')
    log = m.SessionLog(tmp_path, capacity=1, writer=broken_writer)
    log.record({'n': 1})
    assert started.wait(1)
    log.record({'n': 2})
    log.record({'n': 3})
    assert log.counters['dropped'] == 1
    release.set()
    log.close()
    assert log.counters['errors'] == 2
    assert 'disk full' in log.last_error


def test_shutdown_timeout_is_observable_while_writer_is_held(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def held_writer(record):
        started.set()
        release.wait()

    log = logmodule().SessionLog(tmp_path, writer=held_writer)
    real_join = log.thread.join
    join_timeouts = []

    def short_join(timeout=None):
        join_timeouts.append(timeout)
        assert timeout is not None and 0 < timeout <= 2
        real_join(timeout=.01)  # Exercise timeout branch without a two-second stall.

    monkeypatch.setattr(log.thread, 'join', short_join)
    try:
        log.record({'n': 1})
        assert started.wait(1)
        log.close()
        assert join_timeouts == [2]
        assert log.thread.is_alive() and not release.is_set()
        assert log.counters['shutdown_timeout'] == 1
        assert 'shutdown timed out' in log.last_error
    finally:
        release.set()  # Release only after the timeout assertions, including on failure.
        log.stop.set()
        real_join(timeout=1)
    assert not log.thread.is_alive()
    assert log.stream.closed
    assert log.counters['written'] == 1
