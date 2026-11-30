import json
from types import SimpleNamespace
import pytest
import run_onec_sync as sync
from scripts import run_exchange_job as worker


def test_supplier_failure_still_runs_inventory_and_reports_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    monkeypatch.setattr(worker.settings, 'MOBA_AUTO_PRICING_ENABLED', True)
    monkeypatch.setattr(sync, 'load_moba_snapshot', lambda path: None)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if 'run_parser.py' in args:
            return SimpleNamespace(returncode=1)
        (tmp_path / 'latest-result.json').write_text(json.dumps(dict(
            status='partial', applied=True, verified=False, prices_updated=False,
            inventory={'created': 1}, message='Цены не пересчитаны')), encoding='utf-8')
        return SimpleNamespace(returncode=2)
    monkeypatch.setattr(worker.subprocess, 'run', run)
    result = worker.execute_exchange()
    assert result['state'] == 'partial'
    assert 'run_onec_sync.py' in calls[1]
    assert '--apply' in calls[1]
    assert result['summary']['prices_updated'] is False


def test_old_success_report_cannot_hide_current_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    monkeypatch.setattr(sync, 'load_moba_snapshot', lambda path: {'complete': True})
    (tmp_path / 'latest-result.json').write_text(json.dumps(dict(
        verified=True, site_published=True)), encoding='utf-8')
    monkeypatch.setattr(worker.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError, match='новый отчёт'):
        worker.execute_exchange()


def test_partial_preview_does_not_claim_data_was_updated(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    monkeypatch.setattr(sync, 'load_moba_snapshot', lambda path: {'complete': True})
    def run(args, **kwargs):
        assert '--apply' not in args
        (tmp_path / 'latest-result.json').write_text(json.dumps(dict(
            status='partial', applied=False, message='Без записи')), encoding='utf-8')
        return SimpleNamespace(returncode=2)
    monkeypatch.setattr(worker.subprocess, 'run', run)
    assert worker.execute_exchange(preview=True)['state'] == 'preview'


def test_server_preview_switch_is_reported_as_preview_not_a_failed_write(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    monkeypatch.setattr(sync, 'load_moba_snapshot', lambda path: {'complete': True})
    def run(args, **kwargs):
        (tmp_path / 'latest-result.json').write_text(json.dumps(dict(
            applied=False, changed_price_rows=0)), encoding='utf-8')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(worker.subprocess, 'run', run)
    assert worker.execute_exchange()['state'] == 'preview'


def test_concurrent_exchange_is_busy_not_a_failed_1c_connection_or_stale_success(tmp_path, monkeypatch):
    monkeypatch.setattr(worker,'FOLDER',tmp_path)
    monkeypatch.setattr(worker.settings,'COMPETITIVE_PRICING_ENABLED',True)
    monkeypatch.setattr(worker.subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=75))
    result=worker.execute_exchange()
    assert result['state']=='busy' and 'не изменены' in result['message']
    assert 'summary' not in result
