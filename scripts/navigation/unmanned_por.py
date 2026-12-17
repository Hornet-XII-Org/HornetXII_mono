#!/usr/bin/env python3
"""Unmanned POR run for the SAUVC video: dive, swim straight, turn 180 clockwise,
swim back, surface. Runs on the Jetson with no tether and nobody at a keyboard.

Start it with unmanned_por.sh (inside tmux) so it keeps running when the tether
and SSH session are unplugged. Run it directly with --check to test everything
except arming.

Order of events:
  1. Preflight: localization fresh, PIDController up, CAN bridge DISARMED and ready.
  2. Countdown (--start-delay): unplug the tether, step back. Thrusters stay disarmed.
  3. Arm via /comms/can/arm and wait for ARMED.
  4. Mission. Every tick publishes /reference and /cmd_vel.
  5. Always (finish, abort, Ctrl+C, error): zero /cmd_vel, disarm, restore PID params.

Aborts (zero command + disarm, so the robot floats up): bridge leaves ARMED (the
kill switch puts it in FAULT), bridge status or localization goes stale, a stage
runs past its timeout, or the whole run passes --max-run.

While it runs, PIDController's xy_command_hold and reference_timeout are set so
that if this script dies the controller stops thrusting by itself: T1-T4 after
0.5 s without /cmd_vel, T5-T8 after 1 s without /reference.
"""
import argparse
import json
import math
import signal
import time
from pathlib import Path

import rclpy
from geometry_msgs.msg import Pose, Twist
from nav_msgs.msg import Odometry
from rcl_interfaces.msg import Parameter, ParameterType, ParameterValue
from rcl_interfaces.srv import GetParameters, SetParameters
from rclpy.qos import qos_profile_sensor_data
from rclpy.signals import SignalHandlerOptions
from std_msgs.msg import String
from std_srvs.srv import Trigger
import yaml

PID_NODE = '/PIDController'
FAILSAFE_PARAMS = {'xy_command_hold': 0.5, 'reference_timeout': 1.0}
ODOM_STALE_S = 0.5
STATUS_STALE_S = 2.0  # bridge status is published at 2 Hz
TICK_S = 0.05
# Mission defaults come from the same POR_script block POR.py reads, so tuning applies to both.
POR_PARAMS = Path(__file__).resolve().parents[2] / 'src/control/auv_controls/config/PIDController_params.yaml'


class Abort(Exception):
    pass


def wrap(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


def yaw_of(q):
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


def make_reference(z, yaw):
    pose = Pose()
    pose.position.z = z
    pose.orientation.z = math.sin(yaw / 2.0)
    pose.orientation.w = math.cos(yaw / 2.0)
    return pose


def make_twist(x=0.0, yaw_rate=0.0):
    twist = Twist()
    twist.linear.x = float(x)
    twist.angular.z = float(yaw_rate)
    return twist


class Mission:
    def __init__(self, args):
        self.args = args
        self.node = rclpy.create_node('unmanned_por')
        self.t0 = time.monotonic()
        self.odom = None
        self.odom_rx = None
        self.status = None
        self.status_rx = None
        self.armed = False
        self.saved_params = None
        self.stop_requested = None

        self.node.create_subscription(Odometry, '/localization/odometry', self.on_odom,
                                      qos_profile_sensor_data)
        self.node.create_subscription(String, '/comms/can/status', self.on_status, 1)
        self.ref_pub = self.node.create_publisher(Pose, '/reference', 10)
        self.cmd_pub = self.node.create_publisher(Twist, '/cmd_vel', 10)
        self.arm_cli = self.node.create_client(Trigger, '/comms/can/arm')
        self.disarm_cli = self.node.create_client(Trigger, '/comms/can/disarm')
        self.get_cli = self.node.create_client(GetParameters, f'{PID_NODE}/get_parameters')
        self.set_cli = self.node.create_client(SetParameters, f'{PID_NODE}/set_parameters')

    # ---------- helpers ----------
    def log(self, text):
        line = f'[{time.monotonic() - self.t0:6.1f}s] {text}'
        try:
            print(line, flush=True)
        except OSError:  # terminal gone: never let logging stop the disarm
            pass
        if self.args.log:
            with open(self.args.log, 'a', encoding='utf-8') as stream:
                stream.write(line + '\n')

    def on_odom(self, msg):
        self.odom = msg
        self.odom_rx = time.monotonic()

    def on_status(self, msg):
        try:
            self.status = json.loads(msg.data)
            self.status_rx = time.monotonic()
        except ValueError:
            pass

    def spin(self, seconds=TICK_S):
        rclpy.spin_once(self.node, timeout_sec=seconds)
        if self.stop_requested:
            raise Abort(f'stop requested ({self.stop_requested})')

    def call(self, client, request, timeout=3.0):
        if not client.wait_for_service(timeout_sec=timeout):
            return None
        future = client.call_async(request)
        end = time.monotonic() + timeout
        while not future.done() and time.monotonic() < end:
            rclpy.spin_once(self.node, timeout_sec=0.05)
        return future.result() if future.done() else None

    def odom_fresh(self):
        return self.odom_rx is not None and time.monotonic() - self.odom_rx < ODOM_STALE_S

    def status_fresh(self):
        return self.status_rx is not None and time.monotonic() - self.status_rx < STATUS_STALE_S

    def z(self):
        return self.odom.pose.pose.position.z

    def heading(self):
        return yaw_of(self.odom.pose.pose.orientation)

    def bridge_state(self):
        return self.status.get('state') if self.status else None

    def check_health(self):
        """Raise Abort if anything the run depends on is missing."""
        if not self.odom_fresh():
            raise Abort('localization /localization/odometry is stale')
        if self.args.sim or not self.armed:
            return
        if not self.status_fresh():
            raise Abort('CAN bridge status /comms/can/status is stale')
        if self.bridge_state() != 'ARMED':
            raise Abort(f'bridge left ARMED: state={self.bridge_state()} '
                        f'reason="{self.status.get("reason", "")}" (kill switch?)')

    def publish(self, z, yaw, x=0.0, yaw_rate=0.0):
        self.ref_pub.publish(make_reference(z, yaw))
        self.cmd_pub.publish(make_twist(x, yaw_rate))

    # ---------- PID failsafe parameters ----------
    def set_params(self, values):
        req = SetParameters.Request()
        for name, value in values.items():
            req.parameters.append(Parameter(name=name, value=ParameterValue(
                type=ParameterType.PARAMETER_DOUBLE, double_value=float(value))))
        res = self.call(self.set_cli, req)
        return res is not None and all(r.successful for r in res.results)

    def install_failsafes(self):
        req = GetParameters.Request(names=list(FAILSAFE_PARAMS))
        res = self.call(self.get_cli, req)
        if res is None or len(res.values) != len(FAILSAFE_PARAMS):
            raise Abort(f'cannot read {PID_NODE} parameters')
        self.saved_params = {n: v.double_value for n, v in zip(FAILSAFE_PARAMS, res.values)}
        if not self.set_params(FAILSAFE_PARAMS):
            raise Abort(f'cannot set {PID_NODE} failsafe parameters')
        self.log(f'PID failsafes on: {FAILSAFE_PARAMS} (were {self.saved_params})')

    # ---------- phases ----------
    def preflight(self):
        self.log('preflight: waiting for localization, PIDController'
                 + ('' if self.args.sim else ' and CAN bridge'))
        end = time.monotonic() + self.args.preflight_timeout
        problems = ['starting']
        while time.monotonic() < end:
            self.spin(0.1)
            problems = []
            if not self.odom_fresh():
                problems.append('no fresh /localization/odometry (is bringup.sh running?)')
            if not self.set_cli.service_is_ready():
                problems.append(f'{PID_NODE} not up')
            if not self.args.sim:
                if not self.status_fresh():
                    problems.append('no /comms/can/status (is hornet-bridge.service running?)')
                elif self.bridge_state() != 'DISARMED':
                    problems.append(f'bridge state {self.bridge_state()}, want DISARMED')
                elif not self.status.get('ready_to_arm'):
                    problems.append(f'bridge not ready_to_arm: "{self.status.get("reason", "")}"')
            if not problems:
                break
        if problems:
            raise Abort('preflight failed: ' + '; '.join(problems))
        line = f'preflight OK: depth z={self.z():+.2f} m, heading={math.degrees(self.heading()):+.0f} deg'
        if self.status:
            tel = self.status.get('telemetry', {})
            line += (f', batt1={tel.get("batt1_v")} V, batt2={tel.get("batt2_v")} V,'
                     f' leak={tel.get("leak_pa")} Pa')
        self.log(line)

    def countdown(self):
        delay = self.args.start_delay
        self.log(f'countdown {delay:.0f} s: UNPLUG THE TETHER NOW. Thrusters are disarmed.')
        end = time.monotonic() + delay
        next_print = delay - 5
        while (left := end - time.monotonic()) > 0:
            self.spin()
            self.check_health()
            # Keep the controller's reference on the current pose, so arming holds still.
            self.publish(self.z(), self.heading())
            if left <= next_print:
                self.log(f'  {math.ceil(left)} s')
                next_print -= 5

    def arm(self):
        if self.args.sim:
            self.log('sim: skipping arm')
            return
        res = self.call(self.arm_cli, Trigger.Request())
        if res is None or not res.success:
            raise Abort(f'arm refused: {res.message if res else "no reply from /comms/can/arm"}')
        end = time.monotonic() + 5.0
        while self.bridge_state() != 'ARMED':
            if time.monotonic() > end:
                raise Abort(f'bridge did not reach ARMED (state={self.bridge_state()})')
            self.spin()
            self.publish(self.z(), self.heading())
        self.armed = True
        self.log('ARMED')

    def run(self):
        a = self.args
        turn_sign = -1.0 if a.turn == 'cw' else 1.0
        forward = self.heading()
        back = wrap(forward + math.pi)
        self.log(f'mission start: forward heading {math.degrees(forward):+.0f} deg, '
                 f'turn {a.turn.upper()}, depth {a.depth} m')

        # (name, timeout s). Each stage below returns True when done.
        state = {'turned': 0.0, 'last_yaw': None, 'warned': False}

        def dive(t):
            self.publish(a.depth, forward)
            return abs(self.z() - a.depth) < a.reached

        def swim_out(t):
            self.publish(a.depth, forward, x=a.swim_effort)
            return t >= a.swim_s

        def turn(t):
            yaw = self.heading()
            if state['last_yaw'] is not None:
                state['turned'] += wrap(yaw - state['last_yaw'])
            state['last_yaw'] = yaw
            if (not state['warned'] and abs(state['turned']) > math.radians(45)
                    and math.copysign(1.0, state['turned']) != turn_sign):
                self.log('WARNING: heading is changing the opposite way to the command; '
                         'check thrust_signs / magnetometer axes')
                state['warned'] = True
            self.publish(a.depth, yaw, yaw_rate=turn_sign * a.turn_effort)
            return abs(state['turned']) >= math.radians(a.turn_stop_deg)

        def swim_back(t):
            self.publish(a.depth, back, x=a.swim_effort)
            return t >= a.swim_s

        def hold(t):
            self.publish(a.depth, back)
            return t >= a.hold_s

        def surface(t):
            self.publish(0.0, back)
            return abs(self.z()) < a.reached

        stages = [('dive', dive, a.stage_timeout, forward),
                  ('swim forward', swim_out, a.swim_s + 5, forward),
                  ('turn 180 ' + a.turn, turn, a.stage_timeout, back),
                  ('swim back', swim_back, a.swim_s + 5, back)]
        if a.hold_s > 0:
            stages.append(('hold at depth (kill switch demo)', hold, a.hold_s + 5, back))
        stages.append(('surface', surface, a.stage_timeout, back))

        run_end = time.monotonic() + a.max_run
        for index, (name, step, timeout, pause_heading) in enumerate(stages):
            self.log(f'stage: {name}')
            start = time.monotonic()
            while True:
                self.spin()
                self.check_health()
                now = time.monotonic()
                if now > run_end:
                    raise Abort(f'run exceeded --max-run {a.max_run:.0f} s')
                if now - start > timeout:
                    raise Abort(f'stage "{name}" timed out after {timeout:.0f} s')
                if step(now - start):
                    break
            if name.startswith('turn'):
                self.log(f'  turned {math.degrees(state["turned"]):+.0f} deg')
            if index < len(stages) - 1:
                # Pause between stages: hold depth and heading, no surge, never blocking.
                pause_end = time.monotonic() + a.pause_s
                while time.monotonic() < pause_end:
                    self.spin()
                    self.check_health()
                    self.publish(a.depth, pause_heading)
        self.log('POR complete')

    def shutdown(self):
        """Always runs: stop thrust, disarm, restore parameters."""
        for _ in range(5):
            self.cmd_pub.publish(make_twist())
            rclpy.spin_once(self.node, timeout_sec=0.02)
        if not self.args.sim:  # also after an early abort: disarming a disarmed bridge is harmless
            res = self.call(self.disarm_cli, Trigger.Request())
            self.log('disarmed' if res and res.success else
                     'WARNING: disarm call failed. Thrusters still stop on stale commands.')
        if self.saved_params is not None:
            ok = self.set_params(self.saved_params)
            self.log(f'PID parameters restored to {self.saved_params}' if ok else
                     'WARNING: could not restore PID parameters')


def por_defaults():
    values = {'swim_forward_duration': 2.0, 'delay_between_stages': 1.0, 'depth': -0.5,
              'swim_speed_linear': 30.0, 'swim_speed_angular': 20.0, 'turn_margin_deg': 10.0}
    try:
        with open(POR_PARAMS, encoding='utf-8') as stream:
            values.update(yaml.safe_load(stream)['POR_script']['ros__parameters'])
    except (OSError, KeyError, TypeError):
        pass  # keep the built-in POR.py values
    return {k: float(v) for k, v in values.items()}


def parse_args():
    d = por_defaults()
    p = argparse.ArgumentParser(description=__doc__ + f'\nDefaults marked * come from POR_script in {POR_PARAMS.name}.',
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--check', action='store_true', help='preflight only: never arms or moves')
    p.add_argument('--sim', action='store_true', help='simulator: no CAN bridge, no arm/disarm')
    p.add_argument('--start-delay', type=float, default=30.0, help='seconds to unplug the tether (30)')
    p.add_argument('--depth', type=float, default=d['depth'], help='*dive depth, m, negative = down')
    p.add_argument('--reached', type=float, default=0.1, help='depth tolerance, m (0.1)')
    p.add_argument('--swim-s', type=float, default=d['swim_forward_duration'], help='*seconds per straight swim')
    p.add_argument('--swim-effort', type=float, default=d['swim_speed_linear'], help='*/cmd_vel linear.x')
    p.add_argument('--turn', choices=('cw', 'ccw'), default='cw', help='turn direction (cw, SAUVC rule)')
    p.add_argument('--turn-effort', type=float, default=abs(d['swim_speed_angular']),
                   help='*/cmd_vel |angular.z|; the sign comes from --turn')
    p.add_argument('--turn-stop-deg', type=float, default=180.0 - d['turn_margin_deg'],
                   help='*end the turn after this many degrees; the PID finishes to 180')
    p.add_argument('--pause-s', type=float, default=d['delay_between_stages'], help='*pause between stages, s')
    p.add_argument('--hold-s', type=float, default=0.0,
                   help='hold at depth before surfacing, e.g. for the kill switch demo (0 = skip)')
    p.add_argument('--stage-timeout', type=float, default=30.0, help='abort a dive/turn/surface after (30)')
    p.add_argument('--max-run', type=float, default=150.0, help='abort the whole run after, s (150)')
    p.add_argument('--preflight-timeout', type=float, default=30.0)
    p.add_argument('--log', help='also append the log to this file')
    args = p.parse_args()
    if args.depth >= 0:
        p.error('--depth must be negative (below the surface)')
    return args


def main():
    args = parse_args()
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    mission = Mission(args)

    def on_signal(signum, _frame):
        mission.stop_requested = signal.Signals(signum).name
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)

    result = 1
    try:
        mission.preflight()
        if args.check:
            mission.log('--check: preflight passed, not arming')
            result = 0
        else:
            mission.install_failsafes()
            mission.countdown()
            mission.arm()
            mission.run()
            result = 0
    except Abort as exc:
        mission.log(f'ABORT: {exc}')
    except Exception as exc:  # noqa: BLE001 - always fall through to shutdown
        mission.log(f'ERROR: {exc!r}')
    finally:
        if not args.check:
            mission.shutdown()
        mission.node.destroy_node()
        rclpy.try_shutdown()
    raise SystemExit(result)


if __name__ == '__main__':
    main()
