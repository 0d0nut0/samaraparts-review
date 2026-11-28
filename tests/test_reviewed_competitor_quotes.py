import json
from datetime import datetime, timedelta, timezone
import pytest
from scripts import run_competitive_prices as worker


@pytest.mark.parametrize('hours,expected', [(0,1),(25,0),(-1,0)])
def test_reviewed_quotes_expire_and_never_accept_a_future_observation(tmp_path,monkeypatch,hours,expected):
    monkeypatch.chdir(tmp_path)
    folder=tmp_path/'var';folder.mkdir()
    monkeypatch.setattr(worker,'FOLDER',folder)
    monkeypatch.setattr(worker.settings,'COMPETITOR_FEED_URL','')
    monkeypatch.setattr(worker,'validate_snapshot',lambda x:None)
    (folder/'moba.json').write_text(json.dumps(dict(fetched_at=datetime.now(timezone.utc).isoformat(),source='https://samara.moba.ru',products=[])))
    (folder/'sota.xlsx').write_bytes(b'cached')
    monkeypatch.setattr(worker.sp_offers,'read_feed',lambda *args:(None,{}))
    deploy=tmp_path/'deploy';deploy.mkdir()
    (deploy/'reviewed_competitor_quotes.json').write_text(json.dumps(dict(observed_at=(datetime.now(timezone.utc)-timedelta(hours=hours)).isoformat(),currency='RUB',tax_basis='same_as_parts',offers=[dict(vendor='Профи',article='reviewed-1',name='Задняя крышка iPhone 13 Pro Золотой',quantity=1,city='Самара',wholesale=280,retail=350,url='https://poisk123.ru/buy/160/5390384/2284/')]),ensure_ascii=False))
    regional,ml,sota,errors=worker.sources()
    assert len(regional.products)==expected
    assert len(regional.catalogue().products)==expected
    assert not ml.products


def test_moba_catalogue_prices_are_references_without_positive_supplier_stock(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder=tmp_path/'var';folder.mkdir()
    monkeypatch.setattr(worker,'FOLDER',folder)
    monkeypatch.setattr(worker.settings,'COMPETITOR_FEED_URL','')
    monkeypatch.setattr(worker,'validate_snapshot',lambda x:None)
    (folder/'moba.json').write_text(json.dumps(dict(fetched_at=datetime.now(timezone.utc).isoformat(),source='https://samara.moba.ru',products=[dict(article='moba-out',name='Камера iPhone 12 OR',price=120,discountPrice=100,meta={'available':False,'delivery':False},basket={'in_stock':0})])))
    (folder/'sota.xlsx').write_bytes(b'cached')
    monkeypatch.setattr(worker.sp_offers,'read_feed',lambda *args:(None,{}))
    regional,ml,sota,errors=worker.sources()
    assert regional.products[0]['wholesale']==100
    assert regional.products[0]['basket']['in_stock']==0
    assert not regional.products[0]['meta']['available']
    assert regional.products[0]['meta']['allow_catalogue_quote']
