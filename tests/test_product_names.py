from app.services.product_names import clean_product_name


def test_iphone_battery_label():
    assert clean_product_name('Аккумулятор для Apple iPhone 13 (4352 mAh) - снятый OR100%') == 'Аккумулятор для Apple iPhone 13 (4352 mAh) - Премиум'


def test_display_condition_removed_without_losing_model_color():
    assert clean_product_name('Дисплей iPhone 11 (Черный) - OR (New Glass) (заменили Стекло)') == 'Дисплей iPhone 11 (Черный) - OR'


def test_no_change_to_other_brands_and_variants():
    assert clean_product_name('Аккумулятор iPhone 11 - Foxconn') == 'Аккумулятор iPhone 11 - Foxconn'


def test_approved_iphone_batteries_use_premium_without_changing_supplier_identity():
    import json
    import re
    from pathlib import Path
    approved = json.loads((Path(__file__).resolve().parents[1] / 'deploy/catalog_source_names.json').read_text(encoding='utf-8'))
    batteries = [v for v in approved.values()
                 if re.search(r'(?:аккумулятор|акб).*iphone', v['original'], re.I)
                 and re.search(r'\bOR(?:100%?)?(?!\w)|\bОриг(?:инал)?\b', v['original'], re.I)]
    assert len(batteries) == 121
    assert all('Премиум' in v['display'] and not re.search(r'\bOR\b|\bОриг\b', v['display'], re.I)
               for v in batteries)


def test_public_name_keeps_original_barcode_lookup_and_guid():
    import json
    import xml.etree.ElementTree as ET
    from pathlib import Path
    from app.services.onec_odata import commerce_xml
    approved = json.loads((Path(__file__).resolve().parents[1] / 'deploy/catalog_source_names.json').read_text(encoding='utf-8'))
    key = 'c26fee9a-d6e6-11f1-a2af-00155d01c829'
    source = approved[key]['original']
    snapshot = {'catalog': [{'Ref_Key': key, 'Description': source, 'Code': '00-00000034'}],
                'barcodes': [{'Номенклатура_Key': key, 'Штрихкод': '2000000016375'},
                             {'Номенклатура_Key': key, 'Штрихкод': 'extra-barcode'}]}
    item = ET.fromstring(commerce_xml(snapshot, {source.casefold(): '2000000016375'})).find('.//Товар')
    assert item.findtext('Ид') == key
    assert item.findtext('Штрихкод') == '2000000016375'
    assert item.findtext('Наименование') == 'Аккумулятор для Apple iPhone 11 (3110 mAh) - Премиум'
    assert snapshot['catalog'][0]['Description'] == source
