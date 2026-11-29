from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

from app.services.competitive_pricing import Offers, approved_standard_batteries, reviewed_market_ceiling, target_price
from app.services.catalogue_matching import match_catalogue, catalogue_cost_check


def battery():
    row=approved_standard_batteries()['2000000016375']
    return SimpleNamespace(**row,id=1,category_id=1,is_active=True,prices_locked=True,wholesale_locked=True,retail_locked=True,price_opt=None)


def quote(vendor='Moba',**changes):
    row=dict(vendor=vendor,article='standard-'+vendor,name='Аккумулятор для iPhone 11 - Battery Collection' if vendor=='Moba' else 'Аккумулятор для iPhone 11 (3110 mAh) New Orig',wholesale=640,retail=750,quantity=1,meta={'available':True,'allow_catalogue_quote':vendor=='Moba'})
    return dict(row,**changes)


def test_both_allowed_series_keep_independent_opt_and_retail_minima():
    p=battery();m=quote();q=quote('Профи',wholesale=630,retail=780);before=deepcopy([m,q])
    result=reviewed_market_ceiling(p,Offers([m,q]),'regional')
    assert result['vendor']=='Профи' and result['wholesale']==630
    assert result['meta']['additional_quotes']==[m]
    audit=match_catalogue([p],{},{1:1},{},{},{},Offers([m,q]),Offers([]),{},lambda x:x.name)
    row=audit['items'][0];assert row['price_ready'] and not row['matched']
    assert min(Decimal(r['wholesale']) for r in row['references'])==630
    assert min(Decimal(r['retail']) for r in row['references'])==750
    assert [m,q]==before and p.price_opt is None


def test_battery_benchmark_never_spreads_across_capacity_model_brand_or_binding():
    p=battery()
    for wrong in [quote(name=quote()['name']+' с верификацией'),quote(name=quote()['name']+' усиленная 3510 mAh'),quote(name=quote()['name']+' Коробка'),quote(name=quote()['name'].replace('11','11 Pro')),quote('Профи',name='Аккумулятор для iPhone 11 (3510 mAh) New Orig'),quote('Профи',name='Аккумулятор для iPhone 11 (3110 mAh) FOXCONN')]:
        assert reviewed_market_ceiling(p,Offers([wrong]),'regional') is None
    for changes in [dict(sku='other'),dict(onec_id='other'),dict(name=p.name.replace('Ориг','Foxconn')),dict(name=p.name+' с привязкой')]:
        assert reviewed_market_ceiling(SimpleNamespace(**dict(vars(p),**changes)),Offers([quote()]),'regional') is None
    assert reviewed_market_ceiling(p,Offers([quote()]),'sota') is None


def test_kelai_hard_oled_ceiling_keeps_actual_manufacturer_and_required_discount():
    p=SimpleNamespace(sku='2000000012834',onec_id='161d5842-d6ea-11f1-a2af-00155d01c829',name='Дисплей в сборе с тачскрином для iPhone 11 Pro (Черный) - Hard OLED',id=1,category_id=1,is_active=True,prices_locked=False,wholesale_locked=False,retail_locked=False,price_opt=None)
    q=dict(vendor='ML-MOS',article='poisk123:1970:11379829',name='Дисплей в сборе с тачскрином для iPhone 11 Pro (Черный) - KU Hard OLED',wholesale=2170,retail=2290,quantity=1)
    before=vars(p).copy()
    audit=match_catalogue([p],{},{1:1},{},{},{},Offers([]),Offers([q]),{},lambda x:x.name)
    row=audit['items'][0];assert row['price_ready'] and row['comparison_kind']=='commercial_ceiling'
    assert row['references'][0]['vendor']=='ML-MOS' and vars(p)==before
    assert target_price(None,Decimal(2170),None,discount_required=True)[0]==1950
    assert target_price(None,Decimal(2290),None,discount_required=True)[0]==2060
    assert catalogue_cost_check(audit,[p],{p.onec_id:Decimal(2000)})['losses'][0]['loss']=='50'
    for wrong in [dict(q,name=q['name'].replace('Hard','Soft')),dict(q,article='other'),dict(q,vendor='Moba')]:
        assert reviewed_market_ceiling(p,Offers([wrong]),'ml-mos') is None
