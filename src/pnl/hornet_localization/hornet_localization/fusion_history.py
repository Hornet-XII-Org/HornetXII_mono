"""Bounded, IMU-clocked replay of asynchronous aiding measurements."""

from bisect import bisect_left, bisect_right
from copy import copy, deepcopy
import math

import numpy as np


class FusionHistory:
    """Keep the published filter at the newest IMU epoch.

    IMU samples are ordered by the mounting compensator. Aiding callbacks only
    enqueue. On the next IMU, rewind once to just before the earliest late
    measurement and replay in (time, sensor) order. Interpolate IMU readings
    at split points without counting them as new stationary samples.
    """

    def __init__(self, ekf, horizon_sec=0.25):
        if not math.isfinite(horizon_sec) or horizon_sec <= 0:
            raise ValueError('Invalid replay horizon')
        self.ekf = ekf
        self.horizon = horizon_sec
        self.dropped = 0
        self.resets = 0
        self._clear()

    def _clear(self):
        self.times = []
        self.inputs = []
        self.states = []
        self.events = []
        self.accepted_flow = []
        self.trimmed_during_startup = False
        self.keys = []
        self.dirty = math.inf
        self.initial = deepcopy(self.ekf.__dict__)

    @property
    def epoch(self):
        return self.resets

    def reset(self):
        self.ekf.reset()
        self._clear()
        self.resets += 1

    def enqueue(self, sensor, t, *args):
        if sensor not in ('depth', 'flow', 'mag'):
            raise ValueError('Unknown aiding sensor')
        key = (t, sensor)
        i = bisect_left(self.keys, key)
        if (not math.isfinite(t) or len(self.keys) >= (4096 if self.ekf.startup_status == "collecting" else 512)
                or (i < len(self.keys) and self.keys[i] == key)
                or (self.times and (t < self.times[0] or abs(t-self.times[-1]) > self.horizon))
                or (self.initial is None and t == self.times[0])):
            self.dropped += 1
            return False
        self.keys.insert(i, key)
        self.events.insert(i, args)
        self.dirty = min(self.dirty, t)
        return True

    def predict_imu(self, t, a, w):
        if not math.isfinite(t) or not np.isfinite((*a, *w)).all():
            return False
        if self.times:
            if t <= self.times[-1]:
                return False
            if t - self.times[-1] > self.ekf._max_dt_sec:
                self.reset()
        if not self.times:
            # No inertial coverage before the first sample.
            keep = [(k, v) for k, v in zip(self.keys, self.events)
                    if t <= k[0] <= t + self.horizon]
            self.dropped += len(self.keys) - len(keep)
            self.keys = [k for k, _ in keep]
            self.events = [v for _, v in keep]
        start = bisect_left(self.times, self.dirty)
        if start < len(self.times):
            state = self.states[start-1] if start else self.initial
            self.ekf.__dict__.update(deepcopy(state))
            del self.states[start:]
        self.times.append(t)
        self.inputs.append((a, w))
        self._replay(start)
        return True

    def handoff(self, corrected, validate=None):
        """Replay into a private tail. A failed validation leaves the pilot intact."""
        cut = bisect_left(self.times, corrected._last_imu_sec)
        if cut == len(self.times) or self.times[cut] != corrected._last_imu_sec:
            return 'solver exceeded history'
        tail = copy(self)
        tail.ekf = deepcopy(corrected)
        tail.times, tail.inputs = self.times[cut:], self.inputs[cut:]
        tail.states = [deepcopy(tail.ekf.__dict__)]
        tail.initial = None
        j = bisect_right(self.keys, tail.times[0], key=lambda k: k[0])
        tail.keys, tail.events = self.keys[j:], self.events[j:]
        tail.accepted_flow = []
        tail._replay(1)
        reason = validate(tail.ekf) if validate else ''
        if reason:
            return reason
        # Retain the node's reference to the live estimator.
        self.ekf.__dict__.update(tail.ekf.__dict__)
        tail.ekf = self.ekf
        self.__dict__.update(tail.__dict__)
        return ''

    def _apply(self, j):
        stamp, sensor = self.keys[j]
        accepted = getattr(self.ekf, 'update_' + sensor)(stamp, *self.events[j])
        if accepted and sensor == 'flow':
            self.accepted_flow.append(stamp)

    def _replay(self, start):
        j = bisect_right(self.keys, self.times[start-1], key=lambda k: k[0]) if start else 0
        if start:
            del self.accepted_flow[bisect_right(self.accepted_flow, self.times[start-1]):]
        else:
            self.accepted_flow.clear()
        for i in range(start, len(self.times)):
            end = self.times[i]
            accel, gyro = self.inputs[i]
            while j < len(self.keys) and self.keys[j][0] < end:
                stamp, sensor = self.keys[j]
                if stamp > self.ekf._last_imu_sec:
                    start_time = self.times[i-1]
                    fraction = (stamp - start_time) / (end - start_time)
                    a0, w0 = self.inputs[i-1]
                    a_mid = (1-fraction)*np.asarray(a0) + fraction*np.asarray(accel)
                    w_mid = (1-fraction)*np.asarray(w0) + fraction*np.asarray(gyro)
                    self.ekf._propagate(stamp-self.ekf._last_imu_sec, a_mid, w_mid)
                    self.ekf._last_imu_sec = stamp
                self._apply(j)
                j += 1
            self.ekf.predict_imu(end, accel, gyro)
            while j < len(self.keys) and self.keys[j][0] == end:
                self._apply(j)
                j += 1
            self.states.append(deepcopy(self.ekf.__dict__))
        self.dirty = math.inf
        # Retain one left interpolation endpoint and a hard memory bound.
        collecting = self.ekf.startup_status == 'collecting'
        window, cap = (10., 3000) if collecting else (self.horizon, 256)
        n = max(0, bisect_left(self.times, self.times[-1]-window)-1, len(self.times)-cap)
        if n:
            # states[n] is the full propagated posterior (including all
            # cross-covariances); never create a new yaw/position prior here.
            self.trimmed_during_startup |= collecting
            del self.accepted_flow[:bisect_right(self.accepted_flow, self.times[n])]
            self.initial = None
            del self.times[:n], self.inputs[:n], self.states[:n]
            j = bisect_right(self.keys, self.times[0], key=lambda k: k[0])
            del self.keys[:j], self.events[:j]
        return True
