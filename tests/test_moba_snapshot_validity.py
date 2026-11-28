import json
from datetime import datetime, timedelta, timezone
from run_onec_sync import load_moba_snapshot


def test_unavailable_invalid_and_stale_moba_are_not_price_sources(tmp_path):
    path = tmp_path / 'moba.json'
    assert load_moba_snapshot(path) is None
    path.write_text('invalid')
    assert load_moba_snapshot(path) is None
    for delta in (timedelta(days=2), timedelta(hours=-1)):
        path.write_text(json.dumps(dict(complete=True, errors=[], products=[{}],
            fetched_at=(datetime.now(timezone.utc)-delta).isoformat())))
        assert load_moba_snapshot(path) is None


def test_recent_complete_source_is_usable(tmp_path):
    path = tmp_path / 'moba.json'
    snapshot = dict(complete=True, errors=[], products=[{'sku':'a'}],
                    fetched_at=datetime.now(timezone.utc).isoformat())
    path.write_text(json.dumps(snapshot))
    assert load_moba_snapshot(path) == snapshot
