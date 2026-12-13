"""Forward survey in the deep section of the SAUVC pool, in world metres."""
import numpy as np
from scipy.integrate import cumulative_trapezoid

PHASES = ['WEAVE', 'LEFT 1', 'RETURN', 'RIGHT', 'S BENDS', 'LEFT 2', 'HOME']
EDGES = np.cumsum([0., 7., 7., 7., 7., 8., 7., 7.])
LENGTH = EDGES[-1]
STEP = 0.01
DISTANCE = np.linspace(0., LENGTH, int(LENGTH / STEP) + 1)


def smooth(u):
    u = np.clip(u, 0., 1.)
    return u**3 * (10 - 15*u + 6*u*u)


def path():
    yaw = np.zeros_like(DISTANCE)
    for i, turn in [(1, 1), (3, -1), (5, 1)]:
        u = (DISTANCE - EDGES[i]) / (EDGES[i+1] - EDGES[i])
        # Raised cosine curvature with a near-constant middle section.
        u = np.clip(u, 0., 1.)
        yaw += turn * np.pi * (u - np.sin(2*np.pi*u) / (2*np.pi))
    for i, amplitude, cycles in [(0, 19, 1), (2, -17, 1), (4, 15, 2), (6, -17, 1)]:
        u = np.clip((DISTANCE - EDGES[i]) / (EDGES[i+1] - EDGES[i]), 0., 1.)
        yaw += np.radians(amplitude) * np.sin(cycles * 2*np.pi*u) * smooth(u*6) * smooth((1-u)*6)
    xy = cumulative_trapezoid(np.column_stack((np.cos(yaw), np.sin(yaw))),
                              DISTANCE, initial=0., axis=0) + [0., -5.2]
    z = -0.81 + .105*np.sin(DISTANCE*.37) + .045*np.sin(DISTANCE*.85)
    curvature = np.gradient(yaw, DISTANCE)
    speed = (.345 + .038*np.sin(DISTANCE*.55)) / (1 + .75*abs(curvature))
    speed *= np.clip((LENGTH-DISTANCE) / .75, .12, 1.)
    return xy, z, yaw, curvature, speed


XY, Z, YAW, CURVATURE, SPEED = path()


def phase(s):
    return PHASES[min(len(PHASES)-1, np.searchsorted(EDGES[1:], s, side='right'))]
