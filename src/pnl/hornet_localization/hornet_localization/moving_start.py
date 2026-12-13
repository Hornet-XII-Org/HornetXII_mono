"""Fixed-window tilt smoothing and joint relative heading initialization."""
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import math
from time import monotonic

import numpy as np

from .ekf_estimator import quat_mul, quat_to_rot, rotvec_to_quat, skew, wrap_angle


def rotation_error(q, target):
    delta = quat_mul(q * [-1., -1., -1., 1.], target)
    if delta[3] < 0:
        delta = -delta
    norm = np.linalg.norm(delta[:3])
    return delta[:3] * (2 * math.atan2(norm, delta[3]) / norm if norm else 2.)


def state(e):
    return np.concatenate((e.p, e.v, e.q, e.bg, e.ba))


def smooth_tilt(records):
    """RTS backward pass in local right-error coordinates, evaluated at aid times."""
    smoothed = records[-1][1]
    result = {}
    for i in range(len(records)-1, -1, -1):
        t, filtered, cov, _, _, _ = records[i]
        if i+1 < len(records):
            _, _, _, predicted, prior, transition = records[i+1]
            residual = smoothed-predicted
            error = np.concatenate((residual[:6], rotation_error(predicted[6:10], smoothed[6:10]),
                                    residual[10:]))
            delta = cov @ transition.T @ np.linalg.solve(prior, error)
            smoothed = filtered.copy()
            smoothed[:6] += delta[:6]
            smoothed[6:10] = quat_mul(filtered[6:10], rotvec_to_quat(delta[6:9]))
            smoothed[10:] += delta[9:]
        result[t] = smoothed[6:10]
    return result


def timeline(times, inputs, events):
    # Match FusionHistory's piecewise-linear IMU interpolation at split points.
    j = 0
    for i in range(1, len(times)):
        t0, t1 = times[i-1], times[i]
        while j < len(events) and events[j][0] < t1:
            t = events[j][0]
            f = (t-t0)/(t1-t0)
            yield t, (1-f)*inputs[i-1]+f*inputs[i], events[j]
            j += 1
        yield t1, inputs[i], None
        while j < len(events) and events[j][0] == t1:
            yield t1, inputs[i], events[j]
            j += 1


def run_pass(e, times, inputs, events, fields=None, accepted_flow=None):
    records = [(times[0], state(e), e.P, None, None, None)]
    for t, (a, w), event in timeline(times, inputs, events):
        if t > e._last_imu_sec:
            transition = e._propagate(t-e._last_imu_sec, a, w)
            e._prev_accel, e._prev_gyro, e._last_imu_sec = a, w, t
            if fields is None:
                records.append([t, None, None, state(e), e.P, transition])
        if event:
            _, sensor, args = event
            if sensor != 'mag':
                accepted = getattr(e, 'update_'+sensor)(t, *args)
                if sensor == 'flow' and accepted and accepted_flow is not None:
                    accepted_flow.append(t)
            elif fields is not None and t in fields:
                # Linearize at the smoothed attitude, transport to current nominal.
                q, angle, row = fields[t]
                H = np.zeros((1, 15))
                H[0, 6:9] = row
                innovation = wrap_angle(e._ref_mag_yaw_rad-angle-row @ rotation_error(q, e.q))
                e._apply_update(H, np.array([innovation]), np.array([[e._mag_yaw_var]]),
                                magnetic=True)
                e._last_mag_seen = e._last_mag_sec = t
        if fields is None:
            records[-1][1:3] = state(e), e.P
    return records


def magnetic_inliers(events, attitudes, e, span):
    samples = []
    for t, sensor, args in events:
        if sensor != 'mag':
            continue
        q = attitudes[t]
        r = quat_to_rot(q)
        m = r @ args[0]
        norm = np.linalg.norm(m)
        horizontal = np.linalg.norm(m[:2])
        if not (1e-5 <= norm <= 1e-4 and horizontal > .2*norm):
            continue
        angle = math.atan2(m[1], m[0])
        row = np.array([m[1], -m[0], 0.]) @ skew(m) @ r / horizontal**2
        samples.append((t, angle, norm, math.atan2(m[2], horizontal), q, row))
    minimum = max(e._mag_ready_samples, 12)
    if len(samples) < minimum:
        return None
    ts, angles, norms, dips = np.array([x[:4] for x in samples]).T
    # Circular centering across the +/-pi boundary, then robust detrending.
    centre = np.angle(np.mean(np.exp(1j*angles)))
    y = np.angle(np.exp(1j*(angles-centre)))
    valid = ((abs(norms/np.median(norms)-1) < e._mag_norm_tol) &
             (abs(dips-np.median(dips)) < e._mag_gate))
    x = ts-ts[0]
    mask = valid & (abs(y-np.median(y)) < e._mag_gate)
    for _ in range(3):
        if mask.sum() < minimum or np.ptp(x[mask]) < span:
            return None
        rate, offset = np.polyfit(x[mask], y[mask], 1)
        residual = y-offset-rate*x
        mask = valid & (abs(residual) < min(e._mag_gate, 3*math.sqrt(e._mag_yaw_var)))
    if (mask.sum() < max(minimum, .8*len(samples)) or np.ptp(x[mask]) < span or
            abs(rate) > 5*math.sqrt(e._bg_init_var) or
            np.std(residual[mask]) > 2*math.sqrt(e._mag_yaw_var)):
        return None
    e._mag_norm = float(np.median(norms[mask]))
    e._mag_dip = float(np.median(dips[mask]))
    # The detrended fit is a linearization seed only. Marginalize an unknown
    # field direction with a diffuse prior, rather than treating it as north.
    e._ref_mag_yaw_rad = wrap_angle(centre+offset)
    e.reference_cov = np.zeros(16)
    e.reference_cov[15] = math.pi**2
    return {s[0]: (s[4], s[1], s[5]) for s, keep in zip(samples, mask) if keep}


def flow_window(stamps, after, end, streak, span):
    """The last contiguous accepted run, excluding the anchor and any reset."""
    stop = bisect_right(stamps, end)
    if not stop or end - stamps[stop-1] > .25:
        return False
    last = stamps[stop-1]
    for j in range(stop-1, -1, -1):
        if stamps[j] <= after or (j+1 < stop and stamps[j+1]-stamps[j] > .25):
            break
        if stop-j >= streak and last-stamps[j] >= span-1.e-9:
            return True
    return False


def readiness_error(e, streak):
    """Check the full joint posterior, never just the 15-state marginal."""
    t = e._last_imu_sec
    if e.position_degraded or max(e.P[0, 0], e.P[1, 1]) > .25:
        return 'degraded pre-lock XY position'
    if (not e._mag_active or e._last_mag_sec is None or t-e._last_mag_sec > .5
            or e._ref_mag_yaw_rad is None or not math.isfinite(e._ref_mag_yaw_rad)):
        return 'magnetometer'
    if e._last_flow_sec is None or t-e._last_flow_sec > .25 or e.flow_streak < streak:
        return 'fresh accepted flow streak'
    if not e._hold_z and (e._last_depth_sec is None or t-e._last_depth_sec > .3):
        return 'depth'
    if e.reference_cov is None or not np.isfinite(state(e)).all():
        return 'invalid state or magnetic reference'
    joint = np.empty((16, 16))
    joint[:15, :15] = e.P
    joint[15, :] = joint[:, 15] = e.reference_cov
    if (not np.isfinite(joint).all() or not np.allclose(joint, joint.T, atol=1e-12)
            or np.linalg.eigvalsh(joint)[0] <= 0):
        return 'joint covariance'
    if max(e.P[6, 6], e.P[7, 7]) > math.radians(3)**2:
        return 'tilt uncertainty'
    if e.P[8, 8] > math.radians(3)**2:
        return 'heading uncertainty'
    if e.P[11, 11] >= .5*e._bg_init_var:
        return 'yaw-bias uncertainty'
    return ''


def solve_window(anchor, times, inputs, events, span, streak=6, flow_span=1., reset=-math.inf):
    started = monotonic()
    inputs = np.asarray(inputs)
    # Discard the pilot posterior. Re-run from the same original prior so
    # accelerations enter as dynamics only and no measurement is counted twice.
    records = run_pass(deepcopy(anchor), times, inputs, events)
    fields = magnetic_inliers(events, smooth_tilt(records), anchor, span)
    if not fields or times[-1]-max(fields) > .25:
        return None, 'insufficient consistent magnetic span', monotonic()-started
    anchor._mag_locked = True
    accepted = []
    run_pass(anchor, times, inputs, events, fields, accepted)
    reason = readiness_error(anchor, streak)
    if not flow_window(accepted, max(times[0], reset), times[-1], streak, flow_span):
        reason = 'flow span in startup window'
    if reason:
        return None, reason, monotonic()-started
    anchor.startup_status = 'ready'
    return anchor, 'ready', monotonic()-started


class MovingStart:
    """Only immutable history older than the delayed-update horizon enters a fit."""

    def __init__(self, span, streak, flow_span=1.):
        if not math.isfinite(span) or not 1 <= span <= 7 or streak < 2:
            raise ValueError('Invalid moving startup window')
        if not math.isfinite(flow_span) or not 0 < flow_span <= 7:
            raise ValueError('Invalid startup flow span')
        self.flow_span = flow_span
        self.span = span
        self.streak = streak
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='hornet-startup')
        self.reset()

    def reset(self):
        if getattr(self, 'future', None) is not None:
            self.future.cancel()
        self.future = None
        self.worker_epoch = None
        self.worker_reset = -math.inf
        self.retry = -math.inf
        self.reason = 'collecting'
        self.solve_seconds = self.catchup_seconds = 0.
        self.last_reset = -math.inf

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def missing(self, history):
        e = history.ekf
        t = history.times[-1]
        if e.position_degraded:
            return 'degraded pre-lock XY position; restart localization with flow available'
        if e._last_flow_sec is None or t-e._last_flow_sec > .25 or e.flow_streak < self.streak:
            return 'fresh accepted flow streak'
        if self.last_reset > -math.inf:
            if len(history.accepted_flow)-bisect_right(history.accepted_flow, self.last_reset) < self.streak:
                return 'flow recovery after tracker reset'
        if max(e.P[6, 6], e.P[7, 7]) > math.radians(3)**2:
            return 'tilt uncertainty'
        if not e._hold_z and (e._last_depth_sec is None or t-e._last_depth_sec > .3):
            return 'depth'
        return ''

    def poll(self, history):
        if self.future is not None and (self.worker_epoch != history.epoch
                                        or self.worker_reset != self.last_reset):
            self.future.cancel()
            self.future = None
            self.reason = 'startup epoch or tracker reset'
            self.retry = -math.inf
            return False
        if not history.times:
            return False
        t = history.times[-1]
        if self.future is not None:
            if not self.future.done():
                return False
            future, self.future = self.future, None
            corrected, reason, self.solve_seconds = future.result()
            self.reason = self.missing(history) or reason
            if corrected is None or self.reason != 'ready':
                self.retry = t+.25
                return False
            if corrected._last_imu_sec < history.times[0]:
                self.reason = 'solver exceeded history'
                return False
            start = monotonic()
            failure = history.handoff(corrected, lambda e: readiness_error(e, self.streak))
            self.catchup_seconds = monotonic()-start
            if failure:
                self.reason = failure
                self.retry = t+.25
                return False
            return True
        if t < self.retry:
            return False
        self.reason = self.missing(history)
        if self.reason:
            return False
        # enqueue() accepts a measurement exactly one horizon late.
        stop = bisect_left(history.times, t-history.horizon)-1
        if stop < 1 or history.times[stop]-history.times[0] < self.span:
            self.reason = 'collecting'
            return False
        end = history.times[stop]
        after = max(history.times[0], self.last_reset)
        if not flow_window(history.accepted_flow, after, end, self.streak, self.flow_span):
            self.reason = 'flow span in startup window'
            self.retry = t+.05
            return False
        times = history.times[:stop+1]
        events = [(ts, k, args) for (ts, k), args in zip(history.keys, history.events)
                  if times[0] < ts <= times[-1]]
        mag = [ts for ts, k, args in events if k == 'mag' and np.linalg.norm(args[0]) > 0]
        if len(mag) < 12 or mag[-1]-mag[0] < self.span or times[-1]-mag[-1] > .25:
            self.reason = 'magnetometer'
            self.retry = t+.1
            return False
        anchor = deepcopy(history.ekf)
        anchor.__dict__.update(deepcopy(history.states[0]))
        self.reason = 'smoothing'
        self.worker_epoch = history.epoch
        self.worker_reset = self.last_reset
        self.future = self.pool.submit(solve_window, anchor, times, history.inputs[:stop+1],
                                       events, self.span, self.streak, self.flow_span, self.last_reset)
        return False
