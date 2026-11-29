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
