from scripts.plan_price_rollback import rollback_plan
from app.services.onec_lock import assert_publications_reconciled
import json
import pytest


def row(value):
    return dict(Номенклатура_Key='product', ВидЦены_Key='opt', Цена=value, Валюта_Key='rub')


def journal(old=100):
    return dict(before=[row(old)] if old else [], rows=[row(200)], types={'wholesale':'opt'},rub='rub')


def test_rollback_restores_only_the_owned_selling_change_and_is_idempotent():
    result = rollback_plan(journal(), [row(200)])
    assert result['restore_rows'] == [row(100)] and not result['blocked_rows']
    assert not rollback_plan(journal(), [row(100)])['restore_rows']


@pytest.mark.parametrize('current,old,reason', [
    ([row(300)],100,'concurrent_change'),
    ([row(200)],None,'missing_old_price'),
])
def test_uncertain_rollback_never_overwrites_a_current_price(current,old,reason):
    result = rollback_plan(journal(old), current)
    assert not result['restore_rows'] and reason in result['blocked_rows'][0]['reason']


def test_pending_publication_blocks_a_blind_automatic_retry(tmp_path):
    path=tmp_path/'publication-example.json'
    for state in ('prepared','onec_verified','review_required'):
        path.write_text(json.dumps(dict(state=state)))
        with pytest.raises(ValueError,match='сверки'):
            assert_publications_reconciled(tmp_path)
    path.write_text(json.dumps(dict(state='complete')))
    assert_publications_reconciled(tmp_path)


def test_odata_current_prices_cannot_hide_a_conflict_between_registers():
    from app.services.onec_odata import OneCClient
    client = OneCClient.__new__(OneCClient)
    client.rows = lambda resource: [row(100 if 'ЦеныНоменклатуры25' in resource else 200)]
    with pytest.raises(ValueError,match='неоднозначные'):
        client.current_prices()
