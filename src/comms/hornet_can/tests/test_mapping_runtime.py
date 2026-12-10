from uuid import uuid4
import can
from hornet_can.runtime import Bridge, validate_config
from hornet_can.protocol import decode
from hornet_can.thrust_map import T200ThrustMap


def test_virtual_newton_input_pwm_wire_and_stale_preview(tmp_path):
    cfg = validate_config(dict(interface='virtual',channel='pwm-'+uuid4().hex,
        log_directory=str(tmp_path),enable_tx=True,protocol_confirmed=True,
        thrust_ids=[0x10,0x11,0x12],thrust_limits_n=[2.]*8,thruster_voltage_v=16.))
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual',channel=cfg['channel'],ignore_config=True)
    def vector():
        frames = [peer.recv(timeout=.1) for _ in range(3)]
        assert all(frames)
        return [v for f in frames for k,v in decode(f.arbitration_id,f.data).items() if k.endswith('_pwm_us')]
    try:
        assert bridge.safety.arm(0)
        forces = [-1.,0.,1.,0.5,-.5,1.,0.,0.]
        for i,v in enumerate(forces):
            bridge.safety.update(i,v,.01)
        bridge.poll(now=.02)
        assert vector() == [T200ThrustMap(16).map_force(v).pwm_us for v in forces]
        assert bridge.status(now=.02)['mapping']['requested_n'] == forces
        bridge.poll(now=.2)
        assert vector() == [1500]*8
        assert bridge.status(now=.2)['mapping']['valid'] is False
    finally:
        bridge.close()
        peer.shutdown()
