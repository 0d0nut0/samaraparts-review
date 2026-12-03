import json
from datetime import date
from types import SimpleNamespace
from app.services.catalog_facets import facts, evaluate
from app.services.seasonal import in_season


def row(sku,name,**extra):
    return SimpleNamespace(sku=sku,name=name,specifications='',sp_source=None,**extra)


def test_android_prem_does_not_infer_original_or_modify_sp():
    for name in ['Аккумулятор Samsung A51 - ПРЕМ','Аккумулятор Xiaomi BN5D - премиум','Аккумулятор Huawei P30 - Premium']:
        assert dict(facts(name))['quality']==('ПРЕМ',)
    assert dict(facts('Аккумулятор Samsung A51 - OR100% (SP)'))['quality']==('SP',)
    assert dict(facts('Аккумулятор Samsung A51 - OR100%'))['quality']==('OR100%',)
    assert 'quality' not in dict(facts('Аккумулятор для Motorola XT'))
    assert dict(facts('Аккумулятор Samsung A51 - ПРЕМ',json.dumps({'Качество':'OR'})))['quality']==('ПРЕМ',)


def test_technology_maker_and_capacity_are_distinct_facts():
    screen=dict(facts('Дисплей iPhone 11 Pro - Soft OLED Ruiju'))
    assert screen['technology']==('Soft OLED',)
    assert screen['maker']==('Ruiju',)
    assert 'quality' not in screen
    battery=dict(facts('Аккумулятор iPhone 11 (3110 mAh) - Foxconn'))
    assert battery['capacity']==('3110 мА·ч',)
    assert battery['maker']==('Foxconn',)
    assert 'quality' not in battery
    assert 'frame' not in dict(facts('Дисплей Samsung A51 - OLED'))
    assert dict(facts('Дисплей Samsung A51 - OLED - без рамки'))['frame']==('Без рамки',)


def test_multi_quality_or_other_facets_and_and_disjunctive_counts():
    rows=[row('a','Аккумулятор Samsung A51 - ПРЕМ'),row('b','Аккумулятор Samsung A51 - OR100% (SP)'),row('c','Аккумулятор Xiaomi BN5D - ПРЕМ'),row('d','Аккумулятор Xiaomi BN5D - OR')]
    matched,facets,_=evaluate(rows,{'quality':['ПРЕМ','SP'],'brand':['Samsung']},lambda r:r.sku)
    assert [r.sku for r in matched]==['a','b']
    q=next(f for f in facets if f['key']=='quality')
    assert {o['value']:o['count'] for o in q['options']}=={'ПРЕМ':1,'SP':1}
    brands=next(f for f in facets if f['key']=='brand')
    assert {o['value']:o['count'] for o in brands['options']}=={'Samsung':2,'Xiaomi':1}


def test_counts_use_same_display_family_and_selected_impossible_value_does_not_show_all():
    rows=[row('a','Дисплей iPhone 12 - OR'),row('b','Дисплей iPhone 12 - OR')]
    _,facets,_=evaluate(rows,{},lambda r:'iphone12')
    assert next(f for f in facets if f['key']=='quality')['options'][0]['count']==1
    matched,facets,_=evaluate(rows,{'quality':['SP']},lambda r:r.sku)
    assert not matched
    assert any(o['value']=='SP' and o['selected'] and o['count']==0 for f in facets for o in f['options'])


def test_new_customer_property_and_quality_appear_without_schema_change():
    r=row('a','Новая категория')
    r.specifications=json.dumps({'Материал':'Титан','Качество':'Серия мастера','Закупочная цена':'20','URL':'https://supplier/'})
    _,facets,_=evaluate([r],{},lambda r:r.sku)
    assert any(f['label']=='Материал' and f['options'][0]['value']=='Титан' for f in facets)
    assert any(f['label']=='Качество' and f['options'][0]['value']=='Серия мастера' for f in facets)
    assert not any('Закуп' in f['label'] or f['label']=='URL' for f in facets)


def test_season_uses_inclusive_fixed_boundaries():
    assert not in_season(date(2026,12,1))
    assert in_season(date(2026,12,2))
    assert in_season(date(2027,1,14))
    assert not in_season(date(2027,1,15))
