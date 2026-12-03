"""Build Hornet's robot_description: xacro, then swap in our lighter visual mesh.

Mech's URDF uses the 64 MB base_link.STL for both visual and collision. We keep their
file untouched and patch the generated XML instead, so mech re-exports just drop in.
"""
import os
import xml.etree.ElementTree as ET

import xacro
from ament_index_python.packages import get_package_share_directory

MECH_MESH = 'package://assembly_software_test/meshes/base_link.STL'
MECH_PREFIX = 'package://assembly_software_test/'
OUR_MESH = 'package://hornet_sim/meshes/base_link_visual.STL'


def build(static=True):
    share = get_package_share_directory('hornet_sim')
    doc = xacro.process_file(os.path.join(share, 'urdf', 'hornet.urdf.xacro'),
                             mappings={'static': str(static).lower()})
    root = ET.fromstring(doc.toxml())
    for link in root.findall('link'):
        for tag in ('visual', 'collision'):
            for el in link.findall(tag):
                mesh = el.find('geometry/mesh')
                if mesh is None:
                    continue
                if tag == 'visual' and mesh.get('filename') == MECH_MESH:
                    mesh.set('filename', OUR_MESH)
                elif tag == 'collision' and mesh.get('filename', '').startswith(MECH_PREFIX):
                    # Mech's mesh collisions would add stray buoyancy (and graded buoyancy
                    # only supports boxes/spheres). The buoyancy_volume box replaces them.
                    link.remove(el)
    return ET.tostring(root, encoding='unicode')
