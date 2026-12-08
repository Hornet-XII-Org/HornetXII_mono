"""Read the same qualification prop layout and geometry used by the simulator."""
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import yaml


def gate_parameters(layout, model_xml):
    gates = [item for item in layout['qualification'] if item.get('object_type') == 'gate']
    if len(gates) != 1:
        raise ValueError('Qualification requires exactly one configured gate')
    gate = gates[0]
    cx, cy, cz = gate['center']
    yaw = float(gate['yaw'])
    pose = [gate['x']+math.cos(yaw)*cx-math.sin(yaw)*cy,
            gate['y']+math.sin(yaw)*cx+math.cos(yaw)*cy, gate['z']+cz, yaw]
    model = ET.fromstring(model_xml).find('model')
    def box(name):
        element = model.find(f"link/visual[@name='{name}']")
        if element is None:
            raise ValueError(f'Missing gate visual {name}')
        position = [float(v) for v in element.findtext('pose', '0 0 0 0 0 0').split()]
        size = [float(v) for v in element.findtext('geometry/box/size').split()]
        return position, size
    left, ls = box('left_post')
    right, rs = box('right_post')
    top, ts = box('top_bar')
    width = abs(left[1]-right[1])-(ls[1]+rs[1])/2
    bottom = max(left[2]-ls[2]/2, right[2]-rs[2]/2)
    ceiling = top[2]-ts[2]/2
    # The current executor uses a vertically centered, yaw-only opening.
    if not math.isclose(cz, (bottom+ceiling)/2, abs_tol=1e-6):
        raise ValueError('Configured gate center must be the vertical opening center')
    values = pose+[width, ceiling-bottom, max(ls[0], rs[0], ts[0])]
    if not all(math.isfinite(v) for v in values) or min(values[4:]) <= 0:
        raise ValueError('Gate pose and dimensions must be finite with positive dimensions')
    return dict(gate_pose=pose, gate_width=width, gate_height=ceiling-bottom,
                gate_thickness=max(ls[0], rs[0], ts[0]))


def load_gate_parameters(layout_file, models_directory):
    with Path(layout_file).open(encoding='utf-8') as stream:
        layout = yaml.safe_load(stream)
    gates = [item for item in layout['qualification'] if item.get('object_type') == 'gate']
    if len(gates) != 1:
        raise ValueError('Qualification requires exactly one configured gate')
    model = Path(models_directory)/gates[0]['model']/'model.sdf'
    return gate_parameters(layout, model.read_text(encoding='utf-8'))
