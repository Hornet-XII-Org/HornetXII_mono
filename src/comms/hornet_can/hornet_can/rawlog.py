"""Best-effort bounded asynchronous raw JSONL logging, not a flight recorder."""
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from queue import Queue, Empty, Full
from threading import Event, Thread
from uuid import uuid4


class SessionLog:
    def __init__(self, directory, capacity=4096, writer=None):
        if type(capacity) is not int or capacity < 1:
            raise ValueError('positive log capacity required')
        run = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:12]
        self.path = Path(directory).expanduser() / run / 'rx.jsonl'
        self.path.parent.mkdir(parents=True, exist_ok=False)
        self.stream = self.path.open('x', encoding='utf8')
        self.writer = writer or self._write
        self.queue = Queue(maxsize=capacity)
        self.stop = Event()
        self.counters = Counter()
        self.last_error = ''
        self.thread = Thread(target=self._worker, name='hornet-rawlog', daemon=True)
        self.thread.start()

    def _write(self, record):
        self.stream.write(json.dumps(record, allow_nan=False) + '\n')
        self.stream.flush()

    def record(self, record):
        if self.stop.is_set():
            self.counters['dropped'] += 1
            return
        try:
            self.queue.put_nowait(dict(record))
            self.counters['queued'] += 1
        except Full:
            self.counters['dropped'] += 1

    def _worker(self):
        try:
            while not self.stop.is_set() or not self.queue.empty():
                try:
                    record = self.queue.get(timeout=.02)
                except Empty:
                    continue
                try:
                    self.writer(record)
                    self.counters['written'] += 1
                except Exception as exc:
                    self.counters['errors'] += 1
                    self.last_error = str(exc)
                finally:
                    self.queue.task_done()
        finally:
            try:
                self.stream.close()
            except Exception as exc:
                self.counters['errors'] += 1
                self.last_error = str(exc)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            self.counters['shutdown_timeout'] += 1
            self.last_error = 'logger shutdown timed out; records may be lost'
