import importlib.util
import importlib
import json
import pytest


def test_receiver_cli_forces_receive_only_even_for_tx_config(tmp_path, capsys):
    assert importlib.util.find_spec('hornet_can.cli'), 'receive CLI missing'
    m = importlib.import_module('hornet_can.cli')
    config = tmp_path / 'tx.yaml'
    config.write_text('interface: virtual\nchannel: hornet-cli-test\nenable_tx: true\nprotocol_confirmed: true\nheartbeat_layout_confirmed: true\nthrust_ids: [528, 529, 530]\nthrust_limits_n: [10,10,10,10,10,10,10,10]\n')
    assert m.main(['--config', str(config), '--seconds', '.02', '--log-directory', str(tmp_path/'logs')]) == 0
    output = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    final = output[-1]
    assert final['event'] == 'session_end'
    assert final['tx_permitted'] is False and final.get('tx_frames', 0) == 0
    assert final['state'] == 'DISARMED'


def test_virtual_smoke_produces_real_samples_and_raw_logs(tmp_path, capsys):
    assert importlib.util.find_spec('hornet_can.virtual_smoke'), 'virtual smoke missing'
    m = importlib.import_module('hornet_can.virtual_smoke')
    assert m.main(['--samples', '4', '--log-directory', str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['interface'] == 'virtual' and result['samples'] == 4
    assert result['raw_frames'] == 17  # 12 parts + 3 repeated parts + unknown + malformed
    assert result['tx_frames'] == 0
    assert result['log_written'] == 17


@pytest.mark.parametrize('tty', [False, True])
def test_dashboard_receive_only_human_snapshots_and_tty_redraw(tmp_path, capsys, monkeypatch, tty):
    import sys
    from hornet_can import cli
    config = tmp_path / 'dashboard.yaml'
    config.write_text('interface: virtual\nchannel: hornet-dashboard-test\nenable_tx: true\nprotocol_confirmed: true\nheartbeat_layout_confirmed: true\nsensor_protocol_confirmed: true\nsensor_ids: [769,770,771]\nthrust_ids: [528,529,530]\nthrust_limits_n: [10,10,10,10,10,10,10,10]\n')
    bridges = []
    real = cli.Bridge
    def create(cfg):
        bridge = real(cfg)
        bridges.append(bridge)
        return bridge
    monkeypatch.setattr(cli, 'Bridge', create)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: tty)
    clock = [0.]
    monkeypatch.setattr(cli.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(cli.time, 'sleep', lambda _: clock.__setitem__(0, clock[0] + .25))
    assert cli.main(['--config', str(config), '--dashboard', '--heartbeat-timeout', '.5',
                     '--seconds', '1.5', '--log-directory', str(tmp_path/'logs')]) == 0
    output = capsys.readouterr().out
    assert ('\x1b[' in output) == tty
    for label in ('Thruster', 'Sensor', 'Acoustics', 'Power', '0x71', 'NEVER_SEEN',
                  'age_s', 'Hz', 'max_gap_s', 'payload', 'raw_log', 'written', 'provisional'):
        assert label in output
    assert output.count('NEVER_SEEN') >= 12  # start, periodic, end snapshots
    assert bridges[0].config['heartbeat_timeout_s'] == .5
    assert not bridges[0].safety.permitted and bridges[0].counters['tx_frames'] == 0
    assert bridges[0].assembler is None


@pytest.mark.parametrize('timeout', ['0', '-1', 'nan', 'inf'])
def test_cli_rejects_invalid_heartbeat_timeout(timeout):
    from hornet_can.cli import main
    with pytest.raises(SystemExit) as exc:
        main(['--heartbeat-timeout', timeout])
    assert exc.value.code == 2


def test_dashboard_timeouts_progress_without_traffic(tmp_path, capsys, monkeypatch):
    import can
    from hornet_can import cli
    real = cli.Bridge
    peers = []
    def create(cfg):
        bridge = real(cfg)
        peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
        peers.append(peer)
        peer.send(can.Message(arbitration_id=0x71, data=b'raw', is_extended_id=False))
        return bridge
    clock = [0.]
    monkeypatch.setattr(cli, 'Bridge', create)
    monkeypatch.setattr(cli.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(cli.time, 'sleep', lambda _: clock.__setitem__(0, clock[0] + .25))
    try:
        assert cli.main(['--interface', 'virtual', '--channel', 'hornet-idle-test', '--dashboard',
                         '--heartbeat-timeout', '.5', '--seconds', '1.5', '--log-directory', str(tmp_path)]) == 0
        output = capsys.readouterr().out
        assert 'TIMED_OUT' in output and '726177' in output and '\x1b' not in output
        assert peers[0].recv(timeout=0) is None
    finally:
        for peer in peers:
            peer.shutdown()


def test_dashboard_shows_decoded_status_expected_rates_and_scalar_units(tmp_path):
    from hornet_can.cli import dashboard
    from hornet_can.runtime import Bridge, load_config
    from uuid import uuid4
    import can
    cfg = load_config()
    cfg.update(interface='virtual', channel='dash-v09-'+uuid4().hex, log_directory=str(tmp_path))
    bridge = Bridge(cfg)
    peer = can.Bus(interface='virtual', channel=cfg['channel'], ignore_config=True)
    try:
        peer.send(can.Message(arbitration_id=0x73, data=bytes.fromhex('00070100670100'), is_extended_id=False))
        peer.send(can.Message(arbitration_id=0x20, data=bytes.fromhex('692b942701000000'), is_extended_id=False))
        bridge.poll(now=1)
        output = dashboard(bridge.status(now=1))
        for label in ('expected_Hz', 'decoded', 'BOOTING', 'calibrated, waiting for r',
                      'pressure_pa', '111130', 'surface_pressure_pa', '101320',
                      'relative_pressure_pa', '9810', '50', 'unverified'):
            assert label in output
        assert 'RECEIVING' in output
    finally:
        bridge.close()
        peer.shutdown()


def test_heartbeat_virtual_demo_verifies_counts_states_and_zero_tx(tmp_path, capsys):
    from hornet_can.heartbeat_smoke import main
    assert main(['--log-directory', str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['interface'] == 'virtual' and result['synthetic_payloads'] is True
    assert result['states_exercised'] == ['NEVER_SEEN', 'RECEIVING', 'TIMED_OUT', 'RECEIVING']
    assert result['raw_frames'] == result['log_written'] == 11
    assert result['named_records'] == 8 and result['unknown_records'] == 3
    assert result['accepted_heartbeats'] == 6 and result['tx_frames'] == 0
    records = [json.loads(line) for line in open(result['raw_log'])]
    assert len(records) == 11
    assert records[0]['decoded']['applied_seq'] == 42
    assert records[0]['decoded']['servo1'] is True
    assert records[2]['decoded']['status'] == 'calibrated, waiting for r'
    assert records[3]['decoded'] == {'board': 'Power', 'alive': True}
    assert records[-1]['decoded']['applied_seq'] == 43
