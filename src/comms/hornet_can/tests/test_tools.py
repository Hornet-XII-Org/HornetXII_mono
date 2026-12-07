import importlib.util
import importlib
import json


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
