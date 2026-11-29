from types import SimpleNamespace
from app.services.catalogue_matching import match_catalogue
from app.services.competitive_pricing import Offers


def product(**kwargs):
    return SimpleNamespace(**dict(dict(id=1, sku='ours', onec_id='guid', category_id=1,
        name='Камера iPhone 12 OR', prices_locked=True,
        wholesale_locked=None, retail_locked=None, price_opt=999), **kwargs))


def analyse(p, rows, *, qty=0, previous=None):
    catalogue = Offers([], catalogue_rows=rows)
    return match_catalogue([p], {}, {p.id: qty}, {}, {}, {}, catalogue, Offers([]), {},
                          lambda x: x.name, previous)


def test_locked_out_of_stock_product_is_matched_without_changing_any_price():
    p = product()
    before = vars(p).copy()
    row = dict(article='supplier', vendor='Moba', name=p.name, wholesale=100,
               retail=120, meta={'available': False})
    result = analyse(p, [row])
    assert result['summary']['assessed'] == result['summary']['locked_matched'] == 1
    assert result['items'][0]['matched']
    assert not result['items'][0]['price_ready']
    assert vars(p) == before


def test_stock_and_lock_changes_reuse_the_identity_instead_of_repeating_matching():
    p = product()
    row = dict(article='supplier', vendor='Moba', name=p.name, wholesale=100,
               retail=120, meta={'available': True})
    first = analyse(p, [row])
    p.wholesale_locked = p.retail_locked = False
    second = analyse(p, [row], qty=2, previous=first)
    assert second['summary']['reused'] == 1
    assert second['items'][0]['quantity'] == '2'
    assert not second['items'][0]['wholesale_locked']
    assert second['items'][0]['price_ready']


def test_oled_uses_regional_competitors_under_the_latest_owner_rule():
    p = product(name='Дисплей iPhone 12 GX Hard OLED')
    row = dict(article='gx', vendor='Moba', name=p.name, wholesale=100,
               retail=120, meta={'available': True})
    result = analyse(p, [row])
    assert result['items'][0]['matched']
    assert result['items'][0]['source'] == 'ml-mos'
    assert not result['items'][0]['price_ready']


def test_only_excluded_categories_are_left_out_of_the_assessment():
    p = product(name='Защитное стекло iPhone 12')
    result = analyse(p, [])
    assert result['summary'] == {'excluded': 1}
    assert not result['items']


def test_print_name_requires_the_current_accounting_description():
    p = product(name='Камера iPhone 12 OR обрезанное название')
    supplier = dict(article='camera', vendor='Moba', name='Камера iPhone 12 OR',
                    wholesale=100, retail=120, meta={'available': True})
    def run(description):
        return match_catalogue([p], {}, {}, {}, {}, {}, Offers([supplier]), Offers([]), {},
            lambda x: x.name, print_names={'guid': {'Description': description,
                'НаименованиеПолное': 'Камера iPhone 12 OR'}})
    assert run(p.name)['items'][0]['matched']
    assert not run('Старая номенклатура')['items'][0]['matched']


def test_accessory_abbreviations_are_excluded_but_oca_repair_film_is_assessed():
    from app.services.competitive_pricing import source_for
    assert source_for('СЗУ Breaking P-01') == 'excluded'
    assert source_for('Защитные линзы Breaking для камеры iPhone 17') == 'excluded'
    assert source_for('Пленка OCA универсальная 6,9" (SJ)') == 'regional'


def test_owner_confirmed_iphone_battery_series_preserves_capacity_and_other_brands():
    from decimal import Decimal
    p = product(name='Аккумулятор для Apple iPhone 11 (3110 mAh) - Премиум')
    quotes = {'аккумулятор для apple iphone 11 (3110 mah) - (качество sota)': [([Decimal(900), Decimal(750)], True)]}
    result = match_catalogue([p], {}, {}, {}, {}, {}, Offers([]), Offers([]), quotes, lambda x: x.name)
    assert result['items'][0]['matched']
    assert result['items'][0]['references'][0]['vendor'] == 'Sota'
    assert not result['items'][0]['price_ready']  # Regional benchmarking still uses regional competitors.
    assert result['items'][0]['references'][0]['wholesale'] is None
    assert result['items'][0]['references'][0]['retail'] is None
    p.name = p.name.replace('3110', '3510')
    assert not match_catalogue([p], {}, {}, {}, {}, {}, Offers([]), Offers([]), quotes, lambda x: x.name)['items'][0]['matched']


def test_owner_confirmed_display_series_preserves_oled_technology():
    from decimal import Decimal
    p = product(name='Дисплей в сборе с тачскрином для iPhone 12 (Черный) - Soft OLED (качество Партс)')
    quotes = {'дисплей в сборе с тачскрином для iphone 12 (черный) - soft oled (качество sota)': [([Decimal(2000), Decimal(1800)], True)]}
    def run():
        return match_catalogue([p], {}, {}, {}, {}, {}, Offers([]), Offers([]), quotes, lambda x: x.name)
    assert run()['items'][0]['matched']
    assert not run()['items'][0]['price_ready']  # Sota prices are reserved for SP products.
    p.name = p.name.replace('Soft OLED', 'Hard OLED')
    assert not run()['items'][0]['matched']


def test_a_print_name_cannot_erase_pulled_condition_or_turn_it_into_new_sp():
    from decimal import Decimal
    p = product(name='Аккумулятор Samsung S24 (EB-BS922ABY) - OR100% (SP) снятый')
    printed = 'Аккумулятор Samsung S24 (EB-BS922ABY) - OR100% (SP)'
    quotes = {printed.casefold(): [([Decimal(2000), Decimal(1800)], True)]}
    result = match_catalogue([p], {}, {}, {}, {}, {}, Offers([]), Offers([]), quotes,
        lambda x: x.name, print_names={'guid': {'Description': p.name, 'НаименованиеПолное': printed}})
    assert result['items'][0]['source'] == 'regional'
    assert not result['items'][0]['matched']


def test_a_verified_complete_accounting_name_recovers_a_truncated_sp_mark():
    from decimal import Decimal
    p = product(name='Аккумулятор Samsung EB-BA546ABY -')
    complete = 'Аккумулятор Samsung EB-BA546ABY - OR100% (SP)'
    quotes = {complete.casefold(): [([Decimal(2000), Decimal(1800)], True)]}
    result = match_catalogue([p], {}, {}, {}, {}, {}, Offers([]), Offers([]), quotes,
        lambda x: x.name, print_names={'guid': {'Description': p.name, 'НаименованиеПолное': complete}})
    assert result['items'][0]['source'] == 'sota'
    assert result['items'][0]['price_ready']


def test_locked_goods_are_included_in_the_loss_check_without_any_price_write():
    from decimal import Decimal
    from app.services.catalogue_matching import catalogue_cost_check
    p = product()
    before = vars(p).copy()
    supplier = dict(article='camera', vendor='Moba', name=p.name, wholesale=100,
                    retail=120, meta={'available': True})
    audit = analyse(p, [supplier], qty=1)
    result = catalogue_cost_check(audit, [p], {'guid': Decimal(110)})
    assert result['losses'][0]['loss'] == '10'
    assert result['losses'][0]['market'] == '100'
    assert vars(p) == before
    missing = catalogue_cost_check(audit, [p], {})
    assert missing['unknown_cost_products'] == ['ours']
    assert not missing['losses']


def test_legacy_catalogue_alias_requires_guid_and_current_print_name(monkeypatch):
    from app.services import catalogue_matching as service
    p = product(name='Камера iPhone 12 OR обрезанное название')
    legacy = dict(sku='ours', name='Камера iPhone 12 OR', print_name='Кам. iPhone 12 OR', moba_name='Камера iPhone 12 OR')
    monkeypatch.setattr(service, 'legacy_names', lambda: {'ours': legacy})
    row = dict(article='camera', vendor='Moba', name='Камера iPhone 12 OR', wholesale=100, retail=120, meta={'available': True})
    printed = {'guid': {'Description': p.name, 'НаименованиеПолное': legacy['print_name']}}
    def run(guid):
        return service.match_catalogue([p], {}, {}, {'ours': {'onec_id': guid}}, {}, {},
            Offers([row]), Offers([]), {}, lambda x: x.name, print_names=printed)
    assert run('guid')['items'][0]['matched']
    assert not run('another-guid')['items'][0]['matched']
    printed['guid']['НаименованиеПолное'] = 'Камера iPhone 13 OR'
    assert not run('guid')['items'][0]['matched']


def test_approved_moba_catalogue_quote_does_not_claim_supplier_stock_or_mutate_our_stock():
    from decimal import Decimal
    from app.services.catalogue_matching import catalogue_cost_check
    p=product()
    before=vars(p).copy()
    row=dict(article='moba-out',vendor='Moba',name=p.name,wholesale=100,retail=120,
             meta={'available':False,'allow_catalogue_quote':True},basket={'in_stock':0})
    result=analyse(p,[row],qty=2)
    entry=result['items'][0]
    assert entry['price_ready'] and entry['quantity']=='2'
    assert not entry['references'][0]['available']
    assert entry['references'][0]['benchmark_without_stock']
    assert catalogue_cost_check(result,[p],{'guid':Decimal(110)})['losses'][0]['loss']=='10'
    assert vars(p)==before
    p.name='Дисплей iPhone 12 Hard OLED'
    row['name']=p.name
    assert not analyse(p,[row],qty=2)['items'][0]['price_ready']


def test_ml_loss_report_accounts_for_required_ten_percent_discount():
    from decimal import Decimal
    from app.services.catalogue_matching import catalogue_cost_check
    p=product(name='Дисплей iPhone 12 GX Hard OLED')
    audit={'items':[dict(sku=p.sku,id=p.onec_id,source='ml-mos',price_ready=True,quantity='1',active=True,references=[dict(vendor='ML-MOS',wholesale='2350',available=True)])]}
    result=catalogue_cost_check(audit,[p],{p.onec_id:Decimal(2200)})
    assert result['losses'][0]['market']=='2350'
    assert result['losses'][0]['target']=='2110'
    assert result['losses'][0]['loss']=='90'
