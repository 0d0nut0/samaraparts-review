import json
import os
import time
from types import SimpleNamespace

from scripts import run_competitive_prices as worker
from app.services import catalogue_matching as matching


def test_recent_accounting_rename_replaces_stale_print_alias_for_matching(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    p = SimpleNamespace(sku='ours', onec_id='guid', name='Дисплей Infinix Hot 30 - OR')
    legacy = dict(sku=p.sku, name=p.name, print_name='ДМ Infinix Hot 30 - OR')
    monkeypatch.setattr(matching, 'legacy_names', lambda: {p.sku: legacy})
    policy = {'onec_id': p.onec_id}
    stale = {'Description': 'Прежнее название', 'НаименованиеПолное': 'Прежнее печатное'}
    path = tmp_path / 'onec-catalogue-names-v2.json'
    path.write_text(json.dumps({'guid': stale}))
    os.utime(path, (time.time() - 1800, time.time() - 1800))
    fresh = dict(Ref_Key='guid', Description=p.name, НаименованиеПолное=legacy['print_name'])
    class Client:
        def __init__(self, *args): pass
        def rows(self, *args): return [fresh]
        def close(self): pass
    monkeypatch.setattr(worker, 'OneCClient', Client)
    assert not matching.verified_legacy_name(p, p.name, stale, policy)
    current = worker.accounting_names()['guid']
    assert matching.verified_legacy_name(p, p.name, current, policy) == legacy
    assert json.loads(path.read_text())['guid'] == fresh


def test_fresh_accounting_names_are_reused_between_worker_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    current = {'guid': {'Description': 'Current', 'НаименованиеПолное': 'Current print'}}
    path = tmp_path / 'onec-catalogue-names-v2.json'
    path.write_text(json.dumps(current))
    os.utime(path, (time.time() - 300, time.time() - 300))
    def unexpected(*args):
        raise AssertionError('Fresh names must not trigger another accounting read')
    monkeypatch.setattr(worker, 'OneCClient', unexpected)
    assert worker.accounting_names() == current
