from copy import deepcopy
from types import SimpleNamespace
import pytest
from app.services.competitive_pricing import Offers, catalogue_price_candidates
from app.services.catalogue_matching import reviewed_housing_alias


def fixture():
    p=SimpleNamespace(sku='ours',onec_id='guid',name='Корпус iPhone 12 (Белый) - OEM')
    quote=dict(article='body',vendor='Moba',name='Корпус для iPhone 12 (1 Sim) Белый - Премиум',wholesale=100,retail=120)
    audit=dict(id='guid',sku='ours',full_name=p.name,source='regional',matched=True,price_ready=True,references=[dict(quote)])
    return p,quote,audit


def test_current_guarded_catalogue_quote_can_be_used_by_price_publication():
    p,q,a=fixture()
    assert catalogue_price_candidates(p,a,Offers([q]),'regional')==[q]


@pytest.mark.parametrize('field,value',[('id','wrong'),('sku','wrong'),('full_name','changed'),('source','sota'),('matched',False),('price_ready',False)])
def test_identity_drift_or_unconfirmed_catalogue_match_cannot_set_prices(field,value):
    p,q,a=fixture();a[field]=value
    assert not catalogue_price_candidates(p,a,Offers([q]),'regional')


def test_deleted_changed_ambiguous_or_wrong_policy_quote_is_not_reused():
    p,q,a=fixture()
    for rows in [[],[dict(q,name=q['name']+' changed')],[q,q],[dict(q,vendor='Sota')]]:
        assert not catalogue_price_candidates(p,a,Offers(rows),'regional')
    a['source']='ml-mos'
    assert not catalogue_price_candidates(p,a,Offers([q]),'ml-mos')
    q['vendor']='ML-MOS';a['references']=[q]
    assert catalogue_price_candidates(p,a,Offers([q]),'ml-mos')==[q]


def test_owners_oem_to_premium_housing_alias_retains_model_colour_and_grade():
    p,q,a=fixture();row=dict(name=p.name,moba_name=q['name'],quality='premium full')
    assert reviewed_housing_alias(row)==q['name']
    for wrong in [dict(row,quality='copy'),dict(row,moba_name=q['name'].replace('12','12 Pro')),dict(row,moba_name=q['name'].replace('Белый','Черный')),dict(row,name=p.name.replace('OEM','OR100% (SP)')),dict(row,moba_name=q['name']+' снятый')]:
        assert reviewed_housing_alias(wrong) is None


def test_verified_oled_quality_does_not_substitute_kelai_with_gx_or_ku(monkeypatch):
    from app.services import catalogue_matching as service
    p=SimpleNamespace(sku='ours',onec_id='guid',name='Дисплей в сборе с тачскрином для iPhone 12 Pro Max (Черный) - Soft OLED',id=1,category_id=1,prices_locked=False,wholesale_locked=False,retail_locked=False)
    legacy=dict(sku='ours',name=p.name,print_name='ДМ 12 Pro Max Soft',quality='Soft Oled Kelai')
    monkeypatch.setattr(service,'legacy_names',lambda:{'ours':legacy})
    q=dict(article='ku',vendor='ML-MOS',name=p.name+' KU',wholesale=2000,retail=2500,meta={'available':True})
    result=service.match_catalogue([p],{},{1:1},{'ours':{'onec_id':'guid'}},{},{},Offers([]),Offers([q]),{},lambda x:x.name,print_names={'guid':{'Description':p.name,'НаименованиеПолное':legacy['print_name']}})
    assert not result['items'][0]['price_ready']
    q['name']=p.name+' Kelai'
    result=service.match_catalogue([p],{},{1:1},{'ours':{'onec_id':'guid'}},{},{},Offers([]),Offers([q]),{},lambda x:x.name,print_names={'guid':{'Description':p.name,'НаименованиеПолное':legacy['print_name']}})
    assert result['items'][0]['price_ready']


def test_private_parts_series_uses_worksheet_one_to_one_grade_without_losing_hz():
    from app.services.catalogue_matching import reviewed_display_alias
    row=dict(name='Дисплей iPhone 13 Pro (Черный) - SOFT OLED (качество Партс) (120Гц)',quality='Soft OLED 1:1')
    alias=reviewed_display_alias(row)
    assert 'Партс' not in alias and '1:1' in alias and '120Гц' in alias
    assert reviewed_display_alias(dict(row,quality='Soft OLED')) is None


def test_old_verified_sota_private_label_can_use_the_same_explicit_series():
    from app.services.catalogue_matching import reviewed_display_alias
    alias=reviewed_display_alias(dict(name='Дисплей iPhone 14 Pro Max (Черный) - Soft OLED (качество Sota) (120Гц)',quality='Soft OLED 1:1'))
    assert 'Sota' not in alias and '1:1' in alias and '120Гц' in alias


def test_reviewed_assembled_cover_alias_retains_model_and_bundle():
    from app.services.catalogue_matching import reviewed_cover_alias
    row=dict(name='Задняя крышка для iPhone 15 Pro (Натуральный титановый) - Премиум в сборе',moba_name='Задняя крышка для iPhone 15 Pro в сборе со стеклом камеры Серый (стекло, логотип) - Премиум',quality='orig full')
    assert reviewed_cover_alias(row)==row['moba_name']
    for bad in [dict(row,quality='copy'),dict(row,moba_name=row['moba_name'].replace('15 Pro','15 Pro Max')),dict(row,name=row['name'].replace('в сборе','с широким вырезом'))]:
        assert reviewed_cover_alias(bad) is None


def test_allowed_price_alias_is_checked_before_sota_identity_fallback(monkeypatch):
    from decimal import Decimal
    from app.services import catalogue_matching as service
    p,q,a=fixture();p.id=1;p.category_id=1;p.prices_locked=False;p.wholesale_locked=False;p.retail_locked=False
    legacy=dict(sku=p.sku,name=p.name,print_name='Кор 12 бел OEM',moba_name=q['name'],quality='premium full')
    monkeypatch.setattr(service,'legacy_names',lambda:{p.sku:legacy})
    q=dict(q,name='Корпус для iPhone 12 (A2403) (1 Sim) Белый - Премиум',meta={'available':True})
    printed={'guid':{'Description':p.name,'НаименованиеПолное':legacy['print_name']}}
    sota={service.norm(p.name):[([Decimal(200),Decimal(150)],True)]}
    result=service.match_catalogue([p],{},{1:1},{p.sku:{'onec_id':'guid'}},{},{},Offers([q]),Offers([]),sota,lambda x:x.name,print_names=printed)
    row=result['items'][0]
    assert row['price_ready'] and row['references'][0]['vendor']=='Moba'
    assert catalogue_price_candidates(p,row,Offers([q]),'regional')==[q]


def test_reviewed_pro_max_typo_only_matches_current_sku_and_narrow_premium(monkeypatch):
    import json
    from pathlib import Path
    from app.services import catalogue_matching as service
    legacy=next(r for r in json.loads((Path(__file__).resolve().parents[1]/'deploy/catalog_aliases.json').read_text()) if r['sku']=='2000000018294')
    alias=service.reviewed_cover_alias(legacy)
    assert '13 Pro Max Серый' in alias and 'узкий вырез' in alias
    p=SimpleNamespace(sku=legacy['sku'],onec_id='guid',name=legacy['name'],id=1,category_id=1,prices_locked=False,wholesale_locked=False,retail_locked=False)
    monkeypatch.setattr(service,'legacy_names',lambda:{p.sku:legacy})
    q=dict(article='BTC-PMIPRM130-GY-NRW-OR',vendor='Moba',name=alias.replace('13 Pro Max','13 Pro Max (A2645)'),wholesale=290,retail=350,meta={'available':False,'allow_catalogue_quote':True})
    printed={'guid':{'Description':p.name,'НаименованиеПолное':legacy['print_name']}}
    def run(rows):
        return service.match_catalogue([p],{},{1:1},{p.sku:{'onec_id':'guid'}},{},{},Offers(rows),Offers([]),{},lambda x:x.name,print_names=printed)['items'][0]
    row=run([q]);assert row['price_ready'] and row['references'][0]['benchmark_without_stock']
    assert catalogue_price_candidates(p,row,Offers([q]),'regional')==[q]
    for name in [q['name'].replace('Pro Max','Pro'),q['name'].replace('узкий','широкий'),q['name'].replace('Премиум','Копия')]:
        assert not run([dict(q,name=name)])['price_ready']
    for field,value in [('sku','other'),('quality','copy'),('print_name','changed'),('name',p.name+' в сборе')]:
        assert service.reviewed_cover_alias(dict(legacy,**{field:value})) is None
    printed['guid']['НаименованиеПолное']='changed'
    assert not run([q])['price_ready']


def test_owner_original_display_alias_preserves_grade_frame_and_device(monkeypatch):
    from app.services import catalogue_matching as service
    legacy=dict(sku='ours',name='Дисплейный модуль для Huawei Honor 10X Lite/P Smart 2021/Y7a 2020 (DNN-LX9) (Черный) - OR',print_name='ДМ Honor 10X Lite - OR',quality='Original',moba_name='Дисплей для Huawei Honor 10X Lite/P Smart 2021 + тач Черный - OR')
    assert service.reviewed_display_alias(legacy)==legacy['moba_name']+' (DNN-LX9)'
    p=SimpleNamespace(sku='ours',onec_id='guid',name=legacy['name'],id=1,category_id=1,prices_locked=True,wholesale_locked=True,retail_locked=True)
    monkeypatch.setattr(service,'legacy_names',lambda:{p.sku:legacy})
    printed={'guid':{'Description':p.name,'НаименованиеПолное':legacy['print_name']}}
    quote=dict(article='original',vendor='Moba',name='Дисплей для Huawei Honor 10X Lite/P Smart 2021 (DNN-LX9/PPA-LX1) в сборе с тачскрином Черный - OR (Full HD, 300 Кд/м², 60 Гц)',wholesale=960,retail=1200,meta={'available':True})
    def run(q):
        return service.match_catalogue([p],{},{1:1},{'ours':{'onec_id':'guid'}},{},{},Offers([q]),Offers([]),{},lambda x:x.name,print_names=printed)['items'][0]
    row=run(quote);assert row['price_ready'] and row['wholesale_locked'] and row['retail_locked']
    for name in [quote['name'].replace('OR (','Оптима ('),quote['name'].replace('в сборе с тачскрином','модуль с рамкой'),quote['name'].replace('Черный','Белый'),quote['name'].replace('DNN-LX9','ZZZ-LX9')]:
        assert not run(dict(quote,name=name))['price_ready']
    for bad in [dict(legacy,quality='copy'),dict(legacy,moba_name=legacy['moba_name']+' снятый'),dict(legacy,moba_name=legacy['moba_name'].replace('OR','OLED')),dict(legacy,moba_name=legacy['moba_name'].replace('10X Lite/P Smart 2021','10 Lite'))]:
        assert service.reviewed_display_alias(bad) is None
    printed['guid']['НаименованиеПолное']='changed'
    assert not run(quote)['price_ready']


@pytest.mark.parametrize('name,alias,supplier',[
    ('Samsung A022G (A02)','Samsung A022G (A02)','Samsung Galaxy A02 (A022G)'),
    ('Tecno Spark 7 (KF6N)/Infinix Hot 10i (X659B)','Tecno Spark 7','Tecno Spark 7 (KF6n)'),
    ('Infinix Hot 30 4G (X6831)','Infinix Hot 30 4G','Infinix Hot 30 4G (X6831)'),
])
def test_original_device_codes_remain_valid_when_marketing_name_or_compatibility_is_shorter(monkeypatch,name,alias,supplier):
    from app.services import catalogue_matching as service
    own='Дисплей в сборе с тачскрином для '+name+' (Черный) - OR'
    legacy=dict(sku='ours',name=own,print_name='Current original',quality='Original',moba_name='Дисплей для '+alias+' + тач Черный - OR')
    p=SimpleNamespace(sku='ours',onec_id='guid',name=own,id=1,category_id=1,prices_locked=True,wholesale_locked=True,retail_locked=True)
    monkeypatch.setattr(service,'legacy_names',lambda:{p.sku:legacy})
    quote=dict(article='verified',vendor='Moba',name='Дисплей для '+supplier+' в сборе с тачскрином Черный - OR',wholesale=750,retail=900,meta={'available':True})
    row=service.match_catalogue([p],{},{1:1},{'ours':{'onec_id':'guid'}},{},{},Offers([quote]),Offers([]),{},lambda x:x.name,print_names={'guid':{'Description':own,'НаименованиеПолное':legacy['print_name']}})['items'][0]
    assert row['price_ready']
