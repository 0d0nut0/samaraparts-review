from copy import deepcopy
from types import SimpleNamespace
from decimal import Decimal
import pytest
from app.services.competitive_pricing import Offers, reviewed_market_ceiling, candidates
from app.services.catalogue_matching import match_catalogue, catalogue_cost_check


def product():
    return SimpleNamespace(sku='2000000027784', onec_id='5d4d9d92-e704-11f1-a2af-00155d01c829', name='Аккумулятор для Apple Iphone 11 усиленный ориг', id=1, category_id=1, prices_locked=False, wholesale_locked=False, retail_locked=False, is_active=1, price_opt=None)


def quote():
    return dict(vendor='Moba', article='BTT-PMIG110-HC', name='Аккумулятор для iPhone 11 - Battery Collection - усиленная 3510 mAh', wholesale=690, retail=850, meta={'available':True, 'allow_catalogue_quote':True}, url='https://samara.moba.ru/catalog/battery/')


def test_ceiling_is_not_an_exact_identity_and_does_not_mutate_capacity_or_quote():
    p=product();row=quote();before=deepcopy(row)
    ceiling=reviewed_market_ceiling(p, Offers([row]), 'regional')
    assert ceiling['wholesale']==690
    assert ceiling['meta']['comparison_kind']=='commercial_ceiling'
    assert row==before
    assert not candidates(p, Offers([row]), {'competitive':{'name':p.name,'article':row['article'],'supplier_name':row['name'],'comparison_kind':'commercial_ceiling'}})


@pytest.mark.parametrize('field,value',[('sku','other'),('onec_id','other'),('name','Аккумулятор iPhone 11 Pro усиленный ориг'),('name','Аккумулятор для Apple Iphone 11 ориг'),('name','Аккумулятор для Apple Iphone 11 усиленный ориг с привязкой')])
def test_specific_ceiling_never_spreads_to_another_item_or_condition(field,value):
    p=product();setattr(p,field,value)
    assert reviewed_market_ceiling(p,Offers([quote()]),'regional') is None


def test_ceiling_cannot_use_sota_or_another_article_or_changed_bundle():
    p=product();r=quote()
    assert reviewed_market_ceiling(p,Offers([r]),'sota') is None
    for wrong in [dict(r,vendor='Sota'),dict(r,article='BTT-PMIG110-HC-BX'),dict(r,name=r['name']+' Коробка'),dict(r,name=r['name'].replace('3510','3110'))]:
        assert reviewed_market_ceiling(p,Offers([wrong]),'regional') is None
    assert reviewed_market_ceiling(p,Offers([r,r]),'regional') is None


def test_audit_reports_commercial_ceiling_without_claiming_equal_parts_and_checks_loss():
    p=product();r=quote()
    audit=match_catalogue([p],{},{1:2},{},{},{},Offers([r]),Offers([]),{},lambda x:x.name)
    row=audit['items'][0]
    assert not row['matched']
    assert row['price_ready']
    assert row['reason']=='owner_requested_market_ceiling'
    assert row['references'][0]['wholesale']=='690'
    assert p.price_opt is None
    costs=catalogue_cost_check(audit,[p],{p.onec_id:Decimal(900)})
    assert costs['losses'][0]['loss']=='210'


def test_owner_approved_pink_cover_ceiling_keeps_ordinary_glass_separate_from_premium():
    p=SimpleNamespace(sku='2000000048161',onec_id='d48380d0-d6ea-11f1-a2af-00155d01c829',name='Задняя крышка для iPhone 13 (Розовый) - с широким вырезом',id=1,category_id=1,is_active=True,prices_locked=False,wholesale_locked=False,retail_locked=False,price_opt=None)
    q=dict(vendor='Moba',article='BTC-PMI130-PN-OR',name='Задняя крышка для iPhone 13 (A2635) Розовый (стекло, монолит, широкий вырез под камеру, логотип) - Премиум',wholesale=280,retail=350,meta={'available':True,'allow_catalogue_quote':True})
    before=deepcopy(q)
    audit=match_catalogue([p],{},{1:1},{},{},{},Offers([q]),Offers([]),{},lambda x:x.name)['items'][0]
    assert audit['price_ready'] and not audit['matched']
    assert audit['comparison_kind']=='commercial_ceiling'
    assert audit['references'][0]['wholesale']=='280' and audit['references'][0]['retail']=='350'
    assert q==before
    for bad in [dict(q,name=q['name'].replace('широкий','узкий')),dict(q,name=q['name'].replace('Розовый','Черный')),dict(q,article='other'),dict(q,vendor='Sota')]:
        assert reviewed_market_ceiling(p,Offers([bad]),'regional') is None
    for bad in [dict(vars(p),onec_id='wrong'),dict(vars(p),sku='other'),dict(vars(p),name=p.name+' Премиум')]:
        assert reviewed_market_ceiling(SimpleNamespace(**bad),Offers([q]),'regional') is None


def test_owner_will_price_only_the_identified_half_litre_bottle_manually():
    from app.services.competitive_pricing import owner_price_hold
    p=SimpleNamespace(sku='4607131331803',onec_id='6332832c-dab1-11f1-a2af-00155d01c829')
    assert owner_price_hold(p)
    assert not owner_price_hold(SimpleNamespace(sku=p.sku,onec_id='different'))
    assert not owner_price_hold(SimpleNamespace(sku='different',onec_id=p.onec_id))


def fhd_product():
    return SimpleNamespace(sku='2000000051918',onec_id='2126979d-d6ea-11f1-a2af-00155d01c829',
        name='Дисплей в сборе с тачскрином для iPhone 16 Pro Max (Черный) - in-cell FHD (Премиум) (120Гц)')


def fhd_quote():
    return dict(vendor='Moba',article='reviewed-fhd',
        name='Дисплей для iPhone 16 Pro Max Черный - In-Cell FHD 120 Гц (площадка под IC)',
        wholesale=2640,retail=3100,meta={'available':True,'allow_catalogue_quote':True})


def test_kelai_fhd_uses_owner_approved_technical_group_without_claiming_factory_or_ic_equivalence():
    p=fhd_product();q=fhd_quote();before=deepcopy(q)
    other=dict(q,vendor='Профи',article='profi-fhd',wholesale=2890,retail=3300)
    result=reviewed_market_ceiling(p,Offers([other,q]),'regional')
    assert result['wholesale']==2640
    assert result['meta']['comparison_kind']=='commercial_ceiling'
    assert result['meta']['additional_quotes']==[other]
    assert q==before
    assert reviewed_market_ceiling(p,Offers([q]),'sota') is None


@pytest.mark.parametrize('name',[
    'Дисплей для iPhone 16 Pro Черный - In-Cell FHD 120 Гц',
    'Дисплей для iPhone 16 Pro Max Черный - Soft OLED FHD 120 Гц',
    'Дисплей для iPhone 16 Pro Max Черный - In-Cell FHD 60 Гц',
    'Дисплей для iPhone 16 Pro Max Черный - In-Cell HD 120 Гц',
    'Дисплей для iPhone 16 Pro Max Белый - In-Cell FHD 120 Гц',
    'Дисплей для iPhone 16 Pro Max Черный - In-Cell FHD 120 Гц с рамкой',
])
def test_fhd_never_uses_another_device_technology_refresh_colour_or_frame(name):
    q=dict(fhd_quote(),name=name)
    assert reviewed_market_ceiling(fhd_product(),Offers([q]),'regional') is None


def test_standard_battery_premium_alias_is_scoped_to_preapproved_guid_and_capacity():
    from app.services.competitive_pricing import standard_battery_ceiling
    p=SimpleNamespace(sku='2000000016375',onec_id='c26fee9a-d6e6-11f1-a2af-00155d01c829',
        name='Аккумулятор для Apple iPhone 11 (3110 mAh) - Премиум')
    q=dict(vendor='Moba',name='Аккумулятор для iPhone 11 - Battery Collection',article='plain',wholesale=640,retail=750)
    assert standard_battery_ceiling(p,Offers([q]))['wholesale']==640
    p.name=p.name.replace('3110','5000')
    assert standard_battery_ceiling(p,Offers([q])) is None


def test_fhd_group_covers_other_verified_kelai_identities_and_never_infers_missing_frequency():
    from app.services.competitive_pricing import approved_kelai_fhd
    row=approved_kelai_fhd()['2000000010502'];p=SimpleNamespace(**row)
    q=dict(fhd_quote(),name='Дисплей для iPhone 11 (A2221) в сборе с тачскрином Черный - In-Cell Full HD COG')
    assert reviewed_market_ceiling(p,Offers([q]),'regional')['wholesale']==2640
    assert reviewed_market_ceiling(p,Offers([dict(q,name=q['name']+' 120 Гц')]),'regional') is None
    assert reviewed_market_ceiling(SimpleNamespace(**dict(row,onec_id='other')),Offers([q]),'regional') is None
