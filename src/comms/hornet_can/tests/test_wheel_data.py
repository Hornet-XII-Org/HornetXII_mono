"""Exercise the built wheel, not editable source resources."""
import json
from pathlib import Path
import subprocess
import sys
import zipfile


def test_wheel_installs_all_six_tables_and_maps_outside_source(tmp_path):
    package = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable,'-m','pip','wheel','--no-deps','--no-build-isolation',
                             '--wheel-dir',str(tmp_path),str(package)],capture_output=True,text=True)
    assert result.returncode == 0, result.stderr
    wheel, = tmp_path.glob('hornet_can-*.whl')
    with zipfile.ZipFile(wheel) as archive:
        assert len([n for n in archive.namelist() if n.endswith('.csv')]) == 6
    target = tmp_path/'installed'
    result = subprocess.run([sys.executable,'-m','pip','install','--no-deps','--target',str(target),str(wheel)],capture_output=True,text=True)
    assert result.returncode == 0, result.stderr
    code = "import sys; sys.path.insert(0,sys.argv[1]); from hornet_can.thrust_map import T200ThrustMap; print([T200ThrustMap(v).map_force(0).pwm_us for v in (10,12,14,16,18,20)]); assert 'can' not in sys.modules"
    result = subprocess.run([sys.executable,'-I','-c',code,str(target)],cwd=tmp_path,capture_output=True,text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [1500]*6
