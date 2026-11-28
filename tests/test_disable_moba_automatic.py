"""A supplier parse must never rewrite approved prices by default."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

import run_parser
import run_onec_sync as sync
from scripts import run_exchange_job as worker


def test_parser_apply_rejected_before_network_or_database(monkeypatch):
    monkeypatch.setattr(run_parser.settings, 'MOBA_AUTO_PRICING_ENABLED', False)
    with patch('sys.argv', ['run_parser.py', '--apply']), patch.object(run_parser, 'fetch') as fetch:
        with pytest.raises(SystemExit, match='2'):
            run_parser.main()
        fetch.assert_not_called()


def test_exchange_ignores_moba_and_succeeds_when_inventory_synced(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    monkeypatch.setattr(worker.settings, 'MOBA_AUTO_PRICING_ENABLED', False)
    def run(args, **kwargs):
        assert 'run_parser.py' not in args
        assert 'run_onec_sync.py' in args
        (tmp_path / 'latest-result.json').write_text(json.dumps({
            'status': 'ok', 'mode': 'inventory-only', 'applied': True,
            'inventory_applied': True, 'verified': False, 'prices_updated': False,
            'message': 'Без пересчёта цен'
        }), encoding='utf-8')
        return SimpleNamespace(returncode=0)
    with patch.object(worker.subprocess, 'run', side_effect=run) as commands:
        result = worker.execute_exchange()
    assert commands.call_count == 1
    assert result['state'] == 'success'
    assert result['summary']['prices_updated'] is False


def test_onec_job_avoids_supplier_snapshot_and_price_write(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sync.settings, 'MOBA_AUTO_PRICING_ENABLED', False)
    client = MagicMock()
    client.snapshot.return_value = {'catalog': [{'Ref_Key': 'some-key'}]}
    with (patch('sys.argv', ['run_onec_sync.py', '--apply']),
          patch.object(sync, 'OneCClient', return_value=client),
          patch.object(sync, 'load_moba_snapshot', side_effect=AssertionError('Moba read')) as loaded,
          patch.object(sync, 'update_inventory_without_pricing',
                       new=AsyncMock(return_value={'created': 0})) as inventory,
          patch.object(sync, 'return_prices', side_effect=AssertionError('1C price write'))):
        sync.main()
    loaded.assert_not_called()
    inventory.assert_awaited_once()
    result = json.loads((tmp_path / 'var/onec-sync/latest-result.json').read_text())
    assert result['status'] == 'ok'
    assert result['prices_updated'] is False
    assert result['inventory_applied'] is True
    client.close.assert_called_once()
