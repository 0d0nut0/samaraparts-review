import pytest
from scripts import run_competitive_prices as worker


@pytest.mark.parametrize('rows', [[],[{'Ref_Key':'g','Description':'one','НаименованиеПолное':'full'},{'Ref_Key':'g','Description':'one','НаименованиеПолное':'full'}]])
def test_incomplete_name_snapshot_is_not_cached_as_a_success(tmp_path,monkeypatch,rows):
    class Client:
        def __init__(self,*args):pass
        def rows(self,*args):return rows
        def close(self):pass
    monkeypatch.setattr(worker,'FOLDER',tmp_path)
    monkeypatch.setattr(worker,'OneCClient',Client)
    with pytest.raises(ValueError,match='пустой каталог|повторяющиеся'):
        worker.accounting_names()
    assert not (tmp_path/'onec-catalogue-names-v2.json').exists()


def test_names_are_read_in_stable_guid_order_and_cached(tmp_path, monkeypatch):
    expected = {'g': {'Ref_Key': 'g', 'Description': 'one', 'НаименованиеПолное': 'full'}}
    calls = []

    class Client:
        def __init__(self, *args):
            pass

        def rows(self, entity, params):
            calls.append((entity, params))
            return list(expected.values())

        def close(self):
            pass

    monkeypatch.setattr(worker, 'FOLDER', tmp_path)
    monkeypatch.setattr(worker, 'OneCClient', Client)
    assert worker.accounting_names() == expected
    assert calls[0][1]['$orderby'] == 'Ref_Key'
    assert worker.accounting_names() == expected
    assert len(calls) == 1
