#!/usr/bin/env python3
"""Exercise OpenCV decoding and tracking with a temporary deterministic sequence."""
from pathlib import Path
import subprocess
import sys
import tempfile

import cv2
import numpy as np


def generate(output):
    width, height, frames = 640, 360, 90
    rng = np.random.default_rng(721)
    texture = np.full((height + 48, width + 2 * frames, 3), (78, 52, 26), np.uint8)
    for y in range(0, texture.shape[0], 48):
        for x in range(0, texture.shape[1], 48):
            cv2.rectangle(texture, (x, y), (x + 44, y + 44), (133, 100, 55), -1)
    for x, y, radius, shade in rng.integers(
            [0, 0, 2, 45], [texture.shape[1], texture.shape[0], 7, 246], (350, 4)):
        cv2.circle(texture, (int(x), int(y)), int(radius), (int(shade),) * 3, -1)
    writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*'MJPG'),
                             30.0, (width, height))
    if not writer.isOpened():
        raise RuntimeError('OpenCV needs a working MJPEG/AVI writer for the tracker test')
    try:
        for i in range(frames):
            y = int(21 + 12 * np.sin(i * 0.09))
            writer.write(texture[y:y + height, 2 * i:2 * i + width].copy())
    finally:
        writer.release()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='flow-tracker-') as directory:
        sequence = Path(directory) / 'sequence.avi'
        generate(sequence)
        subprocess.run([sys.argv[1], str(sequence)], check=True)
