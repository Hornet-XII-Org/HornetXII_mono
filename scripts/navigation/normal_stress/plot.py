"""Plot a recorded survey. Preserve ESKF heading, integrate only body vx, vy and yaw."""
from pathlib import Path
import sys
import json
import csv

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from scipy.integrate import cumulative_trapezoid
from scipy.spatial.transform import Rotation, Slerp

NAVY, ORANGE, GRAY, SLATE = '#10192f', '#da5c06', '#89939e', '#354e63'
COLORS = ['#2150d4', '#d9302c', '#029371']
plt.rcParams.update({'font.size': 12, 'legend.fontsize': 10, 'axes.axisbelow': True,
                     'axes.labelsize': 13, 'axes.linewidth': .9})


def integrate(t, v, yaw, origin):
    if np.any(np.diff(t) <= 0):
        raise ValueError('Non-increasing timestamp')
    c, s = np.cos(yaw), np.sin(yaw)
    world = np.column_stack([c*v[:, 0]-s*v[:, 1], s*v[:, 0]+c*v[:, 1]])
    return origin+cumulative_trapezoid(world, t, initial=0, axis=0)


def rms(x):
    return np.sqrt(np.mean(x*x, axis=0))


def read(folder, name, n):
    a = np.loadtxt(folder/(name+'.csv'), delimiter=',', skiprows=1,
                   usecols=range(n), ndmin=2)
    if len(a) < 2 or not np.isfinite(a[:, :11]).all():
        raise ValueError(f'Invalid or missing {name} samples')
    if np.any(np.diff(a[:, 0]) < 0):
        raise ValueError(f'{name} timestamps went backwards')
    return a[np.r_[np.diff(a[:, 0]) > 0, True]]


def interp(t, a, cols):
    return np.column_stack([np.interp(t, a[:, 0], a[:, i]) for i in cols])


def continuous(q):
    sign = np.where((q[1:]*q[:-1]).sum(axis=1) < 0, -1., 1.)
    return q*np.r_[1., np.cumprod(sign)][:, None]


def grid(ax):
    ax.grid(color='#d6d9dc', alpha=.86, ls='--', lw=.85)


def pair(ax, t, real, estimate, dashed=False):
    ax.plot(t, real, color=NAVY, lw=2.7, label='Gazebo truth')
    ax.plot(t, estimate, color=ORANGE, lw=1.8, ls='--' if dashed else '-',
            label='Quaternion ESKF')


def legend(ax, n=3):
    ax.margins(y=.2)
    ax.legend(loc='lower right', ncol=n, framealpha=.93, columnspacing=1.5)


def main(folder):
    complete = (folder/'finished').exists()
    label = 'Hornet XII   |   Gazebo survey' if complete else 'Hornet XII   |   Partial Gazebo survey'
    g = read(folder, 'truth', 12)
    e = read(folder, 'eskf', 11)
    f = read(folder, 'flow', 12)
    b = read(folder, 'bias', 7)
    phases = np.loadtxt(folder/'truth.csv', delimiter=',', skiprows=1, usecols=12, dtype=str)
    if len(phases) != len(g):
        raise ValueError('Truth log changed during read. Retry with a snapshot.')
    # Start at the first moving phase, including the acceleration ramp.
    start = g[np.flatnonzero(phases != 'HOLD')[0], 0]
    e = e[(e[:, 0] >= start) & (e[:, 0] <= g[-1, 0])]
    t = e[:, 0]
    if len(t) < 2 or t[0]-start > .15 or g[-1, 0]-t[-1] > .25:
        raise ValueError('ESKF does not cover the course')
    if max(np.diff(t).max(), np.diff(g[:, 0]).max()) > .25:
        raise ValueError('Missing more than 250 ms of truth or ESKF. Cannot score continuous drift.')
    if complete and (folder/'survey.sdf').exists():
        # Interpolate the 50 m crossing, excluding the final braking tail.
        track = interp(t, g, (1, 2))
        arc = np.r_[0., np.cumsum(np.linalg.norm(np.diff(track, axis=0), axis=1))]
        if arc[-1] < 50.:
            raise ValueError('Recorded trajectory ended before 50 m')
        end = np.interp(50., arc, t)
        last = np.searchsorted(t, end)
        final = interp([end], e, range(e.shape[1]))
        final[0, 7:11] = Slerp(t[last-1:last+1], Rotation.from_quat(e[last-1:last+1, 7:11]))([end]).as_quat()[0]
        e = np.vstack((e[:last], final))
        t = e[:, 0]
    b = b[(b[:, 0] >= t[0]) & (b[:, 0] <= t[-1])]
    f = f[(f[:, 0] >= t[0]) & (f[:, 0] <= t[-1])]
    ts = t-t[0]
    gt = interp(t, g, range(1, 7))
    r = Slerp(g[:, 0], Rotation.from_quat(g[:, 7:11]))(t)
    re = Rotation.from_quat(e[:, 7:11])
    angles, est_angles = r.as_euler('xyz'), re.as_euler('xyz')
    delta = est_angles-angles
    rpy_err = np.degrees(np.arctan2(np.sin(delta), np.cos(delta)))
    geo = np.degrees((r.inv()*re).magnitude())
    rot_rmse = rms(rpy_err)
    # ENU, FLU. No use of reported odometry position, yaw re-zeroing or path fit.
    xy = integrate(t, e[:, 4:6], est_angles[:, 2], gt[0, :2])
    truth = gt[:, :2]
    drift = np.linalg.norm(xy-truth, axis=1)
    length = np.r_[0., np.cumsum(np.linalg.norm(np.diff(truth, axis=0), axis=1))]
    d = length[-1]
    if complete and (d < 50-1e-7 or phases[-1] != 'SETTLE'):
        raise ValueError('Incomplete course or less than 50 m of measured travel')
    planar = integrate(t, gt[:, 3:5], angles[:, 2], truth[0])
    plane_error = np.linalg.norm(planar-truth, axis=1)
    # Exact additive breakdown, changing velocities first and heading second.
    velocity_only = integrate(t, e[:, 4:6], angles[:, 2], truth[0])
    end_components = dict(planar=(planar[-1]-truth[-1]).tolist(),
                          velocity=(velocity_only[-1]-planar[-1]).tolist(),
                          yaw=(xy[-1]-velocity_only[-1]).tolist())
    v_err = rms(e[:, 4:6]-gt[:, 3:5])
    flow_err = rms(f[:, 4:6]-interp(f[:, 0], g, (4, 5)))
    height_err = f[:, 11]-np.interp(f[:, 0], g[:, 0], g[:, 3])-2
    h_rmse = rms(height_err[np.isfinite(height_err)])
    moving = np.hypot(gt[:, 3], gt[:, 4]) > .10
    slip = np.degrees(np.arctan2(gt[moving, 4], gt[moving, 3]))
    peaks = np.max(np.abs(np.degrees(angles[:, :2])), axis=0)
    summary = dict(complete=complete, start_s=t[0], duration_s=ts[-1], length_m=d,
                   final_drift_m=drift[-1], final_percent=100*drift[-1]/d,
                   end_components_xy_m=end_components,
                   peak_drift_m=drift.max(), peak_at_m=length[drift.argmax()],
                   xy_rmse_m=rms(drift), final_dx_dy_m=(xy[-1]-truth[-1]).tolist(),
                   truth_planar_final_m=plane_error[-1], truth_planar_peak_m=plane_error.max(),
                   eskf_vxy_rmse_mps=v_err.tolist(), flow_vxy_rmse_mps=flow_err.tolist(),
                   body_height_rmse_m=h_rmse, rotation_rmse_deg=rms(geo),
                   rpy_rmse_deg=rot_rmse.tolist(), yaw_mean_error_deg=rpy_err[:, 2].mean(),
                   peak_abs_roll_pitch_deg=peaks.tolist(), lateral_rms_mps=rms(gt[:, 4]),
                   abs_slip_p95_deg=np.percentile(abs(slip), 95), abs_slip_peak_deg=max(abs(slip)),
                   forward_percent=100*np.mean(gt[moving, 3] > 0),
                   max_gap_s=dict(eskf=max(np.diff(t)), truth=max(np.diff(g[:, 0])),
                                  flow=max(np.diff(np.r_[t[0], f[:, 0], t[-1]]))),
                   gyro_end_radps=b[-1, 1:4].tolist(), accel_end_mps2=b[-1, 4:].tolist())
    # Separate controller behaviour by manoeuvre. Use original, unmodified estimates.
    idx = np.searchsorted(g[:, 0], t, side='right')-1
    with (folder/'phases.csv').open('w') as stream:
        rows = csv.writer(stream)
        rows.writerow(['phase', 'start_s', 'end_s', 'distance_m', 'end_drift_m', 'peak_drift_m',
                       'vx_rmse_mps', 'vy_rmse_mps', 'yaw_rmse_deg', 'peak_roll_deg',
                       'peak_pitch_deg', 'peak_abs_sideslip_deg_above_0.1mps'])
        for name in dict.fromkeys(phases[idx]):
            j = np.flatnonzero(phases[idx] == name)
            end = min(j[-1]+1, len(t)-1)
            moving_j = j[moving[j]]
            beta = np.degrees(np.arctan2(gt[moving_j, 4], gt[moving_j, 3]))
            rows.writerow([name, ts[j[0]], ts[end], length[end]-length[j[0]], drift[end],
                           max(drift[j]), *rms(e[j, 4:6]-gt[j, 3:5]), rms(rpy_err[j, 2]),
                           *np.max(abs(np.degrees(angles[j, :2])), axis=0),
                           max(abs(beta)) if len(beta) else ''])
    # Gaps in published flow odometry can occur even while the IMU propagates.
    bounds = np.r_[t[0], f[:, 0], t[-1]]
    gaps = np.flatnonzero(np.diff(bounds) > .25+1e-8)
    max_change = 0.
    with (folder/'flow-gaps.csv').open('w') as stream:
        rows = csv.writer(stream)
        rows.writerow(['elapsed_start_s', 'elapsed_end_s', 'gap_s', 'start_error_m',
                       'end_error_m', 'change_in_error_vector_m'])
        for i in gaps:
            a, z = bounds[i:i+2]
            err = np.array([np.interp([a, z], t, axis) for axis in (xy-truth).T]).T
            change = np.linalg.norm(err[1]-err[0])
            max_change = max(max_change, change)
            rows.writerow([a-t[0], z-t[0], z-a, *np.linalg.norm(err, axis=1), change])
    summary.update(flow_gaps_over_250ms=len(gaps), max_gap_error_change_m=max_change,
                   flow_rate_hz=(len(f)-1)/(f[-1, 0]-f[0, 0]))
    print(json.dumps(summary, indent=2))
    (folder/'metrics.json').write_text(json.dumps(summary, indent=2)+'\n')
    np.savetxt(folder/'trajectory.csv', np.c_[ts, length, truth, xy, drift, plane_error],
               delimiter=',', fmt='%.9f', comments='',
               header='elapsed_s,distance_m,true_x,true_y,integrated_x,integrated_y,drift_m,truth_planar_error_m')
    changes = np.flatnonzero(np.r_[True, phases[1:] != phases[:-1]])
    events = [(max(g[i, 0]-t[0], 0.), phases[i]) for i in changes if phases[i] != 'HOLD']

    def panels(n, title, subtitle):
        fig, axes = plt.subplots(n, 1, figsize=(15, 3.25+2.05*n), sharex=True)
        h = fig.get_figheight()
        fig.subplots_adjust(top=1-1.30/h, bottom=.77/h, left=.085, right=.93, hspace=.11)
        fig.suptitle(f'{label}   |   {title}', y=1-.13/h, fontsize=16, weight='bold')
        fig.text(.5, 1-.64/h, subtitle, color=SLATE, ha='center', fontsize=11.7)
        for j, ax in enumerate(axes):
            grid(ax)
            ax.set_xlim(0, ts[-1])
            for k, (time, name) in enumerate(events):
                ax.axvline(time, color='#9da9b3', ls='--', lw=1., zorder=0)
                end = events[k+1][0] if k+1 < len(events) else ts[-1]
                if j == 0 and (end-time) > .055*ts[-1]:
                    ax.text((time+end)/2, 1.035, name, color=SLATE, fontsize=9.5, ha='center',
                            va='bottom', transform=ax.get_xaxis_transform())
        axes[-1].set_xlabel('Elapsed simulation time (s)')
        return fig, axes

    def save(fig, name):
        fig.savefig(folder/('Hornet-'+name+'.png'), dpi=170)
        plt.close(fig)

    fig, axes = panels(2, 'Body velocities vs. time',
                       f'ESKF RMSE    $v_x$ {v_err[0]:.4f} m/s     $v_y$ {v_err[1]:.4f} m/s'
                       f'     |     Height RMSE {h_rmse:.4f} m     |     {ts[-1]:.1f} s')
    for j, ax in enumerate(axes):
        for k, group in enumerate(np.split(f, np.flatnonzero(np.diff(f[:, 0]) > .2)+1)):
            ax.plot(group[:, 0]-t[0], group[:, j+4], ':', color=GRAY, lw=1.4,
                    label='Raw optical flow' if not k else None)
        pair(ax, ts, gt[:, j+3], e[:, j+4])
        ax.set_ylabel(['Forward $v_x$ (m/s)', 'Lateral $v_y$ (m/s)'][j])
        legend(ax)
    save(fig, 'velocities')
    q, qe = continuous(r.as_quat()), re.as_quat()
    qe[(q*qe).sum(axis=1) < 0] *= -1
    fig, axes = panels(4, 'Quaternion components vs. time',
                       f'Geodesic RMSE {rms(geo):.3f}°    |    Roll {rot_rmse[0]:.3f}°'
                       f'    Pitch {rot_rmse[1]:.3f}°    Yaw {rot_rmse[2]:.3f}°'
                       f'    (mean {rpy_err[:, 2].mean():+.3f}°)    |    Signs aligned')
    for j, ax in enumerate(axes):
        pair(ax, ts, q[:, j], qe[:, j], True)
        ax.set_ylabel('$q_'+ 'xyzw'[j]+'$')
    legend(axes[0])
    save(fig, 'quaternions')
    fig, axes = panels(2, 'Online IMU bias estimates',
                       f'15-state quaternion ESKF     |     Online gyro and accelerometer estimates     |     {ts[-1]:.1f} s')
    for j, ax in enumerate(axes):
        for k, color in enumerate(COLORS):
            y = b[:, 1+3*j+k]
            val = y if j else np.degrees(y)
            unit = f'{val[-1]:+.4g} m/s²' if j else f'{val[-1]:+.4g}°/s'
            ax.plot(b[:, 0]-t[0], val, color=color, lw=1.7, label=f'{"xyz"[k]}  (end {unit})')
        ax.axhline(0., color=GRAY, ls=':', lw=1.5)
        ax.set_ylabel(['Gyro bias (°/s)', 'Accel. bias (m/s²)'][j])
        ax.ticklabel_format(style='sci', scilimits=(-3, 3), axis='y', useMathText=True)
        legend(ax)
    right = axes[0].secondary_yaxis('right', functions=(np.radians, np.degrees))
    right.set_ylabel('Gyro bias (rad/s)', color=SLATE)
    right.tick_params(labelsize=9, colors=SLATE)
    right.ticklabel_format(style='sci', scilimits=(-3, 3), axis='y', useMathText=True)
    fig.subplots_adjust(right=.90)
    save(fig, 'bias')
    fig, axes = panels(3, 'Height and attitude',
                       f'Peak absolute roll {peaks[0]:.2f}°     |     Pitch {peaks[1]:.2f}°'
                       f'     |     95th percentile absolute sideslip {summary["abs_slip_p95_deg"]:.2f}° above 0.1 m/s')
    axes[0].plot(ts, gt[:, 2]+2, color=NAVY, lw=2.6, label='Gazebo truth')
    axes[0].plot(f[:, 0]-t[0], f[:, 11], '.', ms=2.3, color=ORANGE, label='Grid height at flow receipt')
    axes[0].set_ylabel('Floor clearance (m)')
    legend(axes[0])
    for j, ax in enumerate(axes[1:]):
        pair(ax, ts, np.degrees(angles[:, j]), np.degrees(est_angles[:, j]), True)
        ax.set_ylabel(['Roll (°)', 'Pitch (°)'][j])
    save(fig, 'height-attitude')
    fig, ax = plt.subplots(figsize=(14, 10))
    fig.subplots_adjust(top=.87, bottom=.085, left=.08, right=.975)
    fig.suptitle(f'{label}   |   2D XY trajectory', weight='bold', fontsize=18, y=.975)
    fig.text(.5, .927, f'Path {d:.2f} m   |   XY RMSE {rms(drift):.3f} m'
             f'   |   Final endpoint error {1000*drift[-1]:.2f} mm ({100*drift[-1]/d:.4f}%)',
             ha='center', weight='bold', fontsize=14)
    red = '#d2262c'
    ax.plot(*truth.T, color=NAVY, lw=3.2, label='Real trajectory (Gazebo truth)')
    ax.plot(*xy.T, color=red, lw=2.2, ls='--',
            label=r'Integrated trajectory (estimated $v_x$, $v_y$ and yaw)')
    ax.scatter(*truth[0], s=110, color='#278a44', label='Start', zorder=5)
    ax.scatter(*truth[-1], s=150, marker='X', color=NAVY, label='Real end', zorder=5)
    ax.scatter(*xy[-1], s=62, color=red, label='Integrated end', zorder=6)
    ax.set_aspect('equal', adjustable='datalim')
    ax.set(xlabel='World X (m)', ylabel='World Y (m)')
    ax.margins(x=.06, y=.23)
    ax.legend(loc='upper left', framealpha=.96)
    grid(ax)
    save(fig, 'trajectory')

    # Resolve centimetre offsets even when the 70 m tracks overlap visually.
    fig, (detail, residual) = plt.subplots(1, 2, figsize=(14, 5.65),
                                          gridspec_kw={'width_ratios': [1., 1.75]})
    fig.subplots_adjust(left=.075, right=.97, top=.775, bottom=.15, wspace=.24)
    fig.suptitle(f'{label}   |   Finish detail and signed position error',
                 y=.965, weight='bold', fontsize=16)
    dx, dy = 100*(xy[-1]-truth[-1])
    fig.text(.5, .86, f'Final estimated position relative to Gazebo    X {dx:+.2f} cm'
             f'     Y {dy:+.2f} cm     |     Separation {np.hypot(dx, dy):.2f} cm',
             color=SLATE, ha='center', fontsize=12)
    detail.set_aspect('equal', adjustable='box')
    radius = max(abs(dx), abs(dy), 1.)*.85
    detail.set(xlim=(dx/2-radius, dx/2+radius), ylim=(dy/2-radius, dy/2+radius),
               xlabel='X relative to actual finish (cm)', ylabel='Y relative to actual finish (cm)')
    detail.plot([0, dx], [0, dy], ':', color=GRAY, lw=1.5)
    detail.scatter(0, 0, color=NAVY, s=80, label='Actual finish')
    detail.scatter(dx, dy, color=ORANGE, s=95, marker='x', lw=3, label='Estimated finish')
    detail.legend(loc='upper center', ncol=2, columnspacing=1, fontsize=9)
    for i, c in enumerate(COLORS[:2]):
        residual.plot(length, 100*(xy-truth)[:, i], color=c, lw=1.8,
                      label='XY'[i]+' error')
    residual.axhline(0, color=GRAY, lw=1.)
    residual.set(xlabel='Gazebo ground track distance (m)', ylabel='Estimate minus truth (cm)',
                 xlim=(0, d))
    legend(residual)
    for a in (detail, residual):
        grid(a)
    save(fig, 'finish')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
