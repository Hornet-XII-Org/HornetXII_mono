import pytest


def test_vendor_table_vertical_zero_sign_and_units():
    from hornet_can.thrust_map import T200ThrustMap
    m = T200ThrustMap(voltage=16.)
    assert m.map_force(0).pwm_us == 1500
    assert m.map_force(-0.48 * 9.80665).pwm_us == 1400
    assert m.map_force(0.60 * 9.80665).pwm_us == 1600
    assert m.map_force(-1).pwm_us < 1500 < m.map_force(1).pwm_us
    assert 1500-m.map_force(-1).pwm_us != m.map_force(1).pwm_us-1500

@pytest.mark.parametrize('voltage', [10,12,14,16,18,20])
def test_all_tables_monotone_duplicate_zeros_deadband_and_rejection(voltage):
    from hornet_can.thrust_map import T200ThrustMap
    m = T200ThrustMap(voltage,1100,1900)
    assert m.map_force(-0.).pwm_us == 1500
    assert m.map_force(1e-10).pwm_us > 1500
    assert m.map_force(-1e-10).pwm_us < 1500
    for sign in (-1,1):
        maximum = m.curves[sign][-1][1]
        outputs = [sign*(m.map_force(sign*maximum*i/1000).pwm_us-1500) for i in range(1001)]
        assert outputs == sorted(outputs)
        assert all(0 <= p <= 400 for p in outputs)
        with pytest.raises(ValueError, match='envelope'):
            m.map_force(sign*(maximum+.01))


@pytest.mark.parametrize('bad', [True,None,float('nan'),float('inf'),9.9,20.1,15])
def test_invalid_voltage_no_implicit_interpolation(bad):
    from hornet_can.thrust_map import T200ThrustMap
    with pytest.raises(ValueError):
        T200ThrustMap(bad)


@pytest.mark.parametrize('bad', [True,None,float('nan'),float('inf'),-float('inf')])
def test_invalid_force_and_bench_envelope(bad):
    from hornet_can.thrust_map import T200ThrustMap
    m = T200ThrustMap(16)
    with pytest.raises(ValueError):
        m.map_force(bad)
    with pytest.raises(ValueError):
        m.map_force(25)


def test_cli_preview_is_json_and_never_imports_can(capsys):
    import subprocess, sys, json
    code = "from hornet_can.thrust_map import main; import sys; main(['--voltage','16','--force','-1','0','1']); assert 'can' not in sys.modules"
    result = subprocess.run([sys.executable,'-c',code],text=True,capture_output=True)
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output['pwm_us'][1] == 1500
    assert output['provenance']['sha256']
    assert output['saturated'] is False
    assert output['pwm_limits_us'] == [1400,1600]
