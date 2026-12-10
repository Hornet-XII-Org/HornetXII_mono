"""Static T200 force inversion. Standard library only; never opens/imports CAN.

Directions are regularized independently with a cumulative-maximum magnitude
away from neutral. Equal-force plateaus invert to the nearest-neutral edge.
Exact zero is special: 1500, not the edge of the vendor's zero-force deadband.
Nonzero requests interpolate from that deadband edge, never across neutral.
"""
from dataclasses import asdict, dataclass
import csv
import hashlib
from importlib.resources import files
import io
import json
import math

KGF_TO_N = 9.80665


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class MappingResult:
    requested_n: float
    pwm_us: int
    voltage: float
    saturated: bool = False  # reject policy: no clipped result is ever returned


class T200ThrustMap:
    def __init__(self, voltage, pwm_min_us=1400, pwm_max_us=1600):
        if not _finite(voltage) or voltage not in (10, 12, 14, 16, 18, 20):
            raise ValueError('explicit table voltage required: 10,12,14,16,18,20 V; no extrapolation')
        if (type(pwm_min_us) is not int or type(pwm_max_us) is not int
                or not 1100 <= pwm_min_us <= 1500 <= pwm_max_us <= 1900):
            raise ValueError('PWM limits must contain neutral within 1100..1900')
        self.voltage = float(voltage)
        self.pwm_min_us, self.pwm_max_us = pwm_min_us, pwm_max_us
        directory = files('hornet_can').joinpath('data', 't200')
        manifest = json.loads(directory.joinpath('provenance.json').read_text())
        self.provenance = next(s for s in manifest['sources'] if s['voltage'] == voltage)
        raw = directory.joinpath(self.provenance['filename']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.provenance['sha256']:
            raise ValueError('T200 data hash mismatch')
        rows = list(csv.reader(io.StringIO(raw.decode())))
        samples = [(int(r[0]), float(r[5])*KGF_TO_N) for r in rows[1:]]
        if len(samples) != 201 or [p for p, f in samples] != list(range(1100,1901,4)):
            raise ValueError('unexpected T200 table grid')
        self.curves = {}
        for sign in (-1, 1):
            curve = sorted((abs(p-1500), max(0., sign*f)) for p,f in samples if sign*(p-1500) >= 0)
            regularized, peak = [], 0.
            for distance, force in curve:
                peak = max(peak, force)
                regularized.append((distance, peak))
            self.curves[sign] = regularized

    def map_force(self, force_n):
        if not _finite(force_n):
            raise ValueError('force must be finite newtons')
        if force_n == 0:
            return MappingResult(force_n, 1500, self.voltage)
        sign = 1 if force_n > 0 else -1
        curve = self.curves[sign]
        limit = self.pwm_max_us-1500 if sign > 0 else 1500-self.pwm_min_us
        # Interpolate force at the configured pulse boundary (also non-grid limits).
        left = curve[min(limit//4, 100)]
        right = curve[min(limit//4+1, 100)]
        max_force = left[1] if left[0] == right[0] else left[1]+(right[1]-left[1])*(limit-left[0])/4
        target = abs(force_n)
        if target > max_force:
            raise ValueError('force outside T200 table/configured PWM envelope (reject, no saturation)')
        for i, (distance, force) in enumerate(curve):
            if force >= target:
                previous_distance, previous_force = curve[i-1]
                pulse = previous_distance+(distance-previous_distance)*(target-previous_force)/(force-previous_force)
                # Quantize toward neutral; do not exceed the requested model force.
                pwm = 1500+sign*math.floor(pulse+1e-10)
                return MappingResult(force_n, pwm, self.voltage)
        raise ValueError('force outside table')


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Offline N to PWM preview only; no CAN or ROS')
    parser.add_argument('--voltage', type=float, required=True, help='explicit static thruster supply table V')
    parser.add_argument('--force', type=float, nargs='+', required=True, help='signed newtons')
    parser.add_argument('--pwm-min-us', type=int, default=1400)
    parser.add_argument('--pwm-max-us', type=int, default=1600)
    args = parser.parse_args(argv)
    try:
        mapper = T200ThrustMap(args.voltage, args.pwm_min_us, args.pwm_max_us)
        results = [asdict(mapper.map_force(v)) for v in args.force]
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(dict(requested_n=args.force, pwm_us=[r['pwm_us'] for r in results],
        voltage=mapper.voltage, pwm_limits_us=[mapper.pwm_min_us,mapper.pwm_max_us],
        saturated=False, policy='reject', provenance=mapper.provenance,
        model='vendor static open-water approximation; not vehicle calibrated', results=results), allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
