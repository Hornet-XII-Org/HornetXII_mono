"""Single-slot advisory LED worker. It never owns or transmits on CAN.

SPI driver imports, startup and writes occur off the ROS control executor. A
stalled kernel/driver can leave a daemon LED thread behind, but cannot keep the
vehicle command scheduler alive or block its stop/exit path.
"""
from threading import Event, Lock, Thread


class LedOutput:
    def __init__(self, factory, pixel_count=30):
        self.ready = Event()
        self._wake = Event()
        self._stop = Event()
        self._lock = Lock()
        self._pending = None
        self._error = ''
        self._closed = False
        self._thread = Thread(target=self._run, args=(factory, pixel_count),
                              name='hornet-advisory-led', daemon=True)
        self._thread.start()

    @property
    def error(self):
        with self._lock:
            return self._error

    def set_color(self, color):
        if (not isinstance(color, (tuple, list)) or len(color) != 3 or
                any(type(value) is not int or not 0 <= value <= 64 for value in color)):
            raise ValueError('RGB requires three integer channels in 0..64')
        with self._lock:
            if self._error:
                raise RuntimeError(self._error)
            if self._closed:
                raise RuntimeError('LED output closed')
            self._pending = tuple(color)  # replace, never accumulate a stale flash queue
        self._wake.set()

    def _run(self, factory, pixel_count):
        backend = None
        try:
            backend = factory(pixel_count=pixel_count)
            self.ready.set()
            while not self._stop.is_set():
                self._wake.wait()
                self._wake.clear()
                if self._stop.is_set():
                    break
                with self._lock:
                    color = self._pending
                if color is not None:
                    backend.set_color(color)
        except Exception as exc:
            with self._lock:
                self._error = str(exc) or type(exc).__name__
        finally:
            self.ready.set()
            if backend is not None:
                try:
                    backend.close()
                except Exception as exc:
                    with self._lock:
                        self._error = self._error or str(exc) or type(exc).__name__

    def close(self, *, wait=True):
        with self._lock:
            self._closed = True
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=.1 if wait else 0.0)
        if wait and self._thread.is_alive():
            with self._lock:
                self._error = self._error or 'LED backend stalled; daemon cleanup incomplete'
