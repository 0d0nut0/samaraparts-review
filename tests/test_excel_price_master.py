"""Real XLSX, strict identities, cost +10% for OPT, independent private tariff."""
import io
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from app.services import excel_prices as x

NOW = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
KEY = '11111111-1111-4111-8111-111111111111'
PARAMS = dict(super_factor='0.9', retail_factor='1.2')


def entry(**kw):
    return dict(dict(sku='own-001', name='Дисплей Honor X20, OLED, чёрный', barcode='2000000000022',
        onec_id=KEY, active=1, cost=500, cost_source='Учебный документ поступления от 10.11.2026',
        cost_confirmed='ДА', moba_name='Honor X20 OLED чёрный (учебное соответствие)',
        moba_sku='example-moba-001', moba_url='https://moba.ru/example-only', moba_opt=490,
        moba_kind='ОПТ', moba_at=NOW.isoformat(), moba_confirmed='ДА', selected='ДА',
        reviewer='Тестовый проверяющий', note='Вымышленная строка теста', line=2, mode='Moba'), **kw)


def product(**kw):
    return SimpleNamespace(**dict(dict(sku='own-001', name=entry()['name'], onec_id=KEY, is_active=1,
        purchase_price=Decimal('500'), prices_locked=False, price_base=700, price_card=700,
        price_opt=600, price_super_opt=550), **kw))


def validate(row):
    return x.validate([row], {'own-001': product()}, PARAMS, now=NOW)[0]


def raw_book(rows=None, changes=None):
    raw = x.workbook_bytes(rows or [entry()])
    if not changes:
        return raw
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    for cell, value in changes.items():
        wb['Каталог'][cell] = value
    out = io.BytesIO(); wb.save(out); wb.close()
    return out.getvalue()


@pytest.mark.parametrize('cost,moba,expected', [
    ('500', '490', (550,490,580,590)),
    ('500', '1000', (550,1000,900,1200)),
    ('500.01', '501', (551,501,580,610)),
    ('0.01', '1', (1,1,10,10)),
])
def test_green_opt_is_preserved_and_derived_tiers_follow_owner_formula(cost, moba, expected):
    result = x.calculate(Decimal(cost), Decimal(moba), **PARAMS)
    assert tuple(result.values()) == tuple(map(Decimal,expected))
    assert result['opt'] == Decimal(moba)
    assert result['super_opt'] >= Decimal(cost) * Decimal('1.15')


@pytest.mark.parametrize('field,value', [
    ('cost',0),('cost',True),('cost',float('nan')),
    ('cost',500.001),('cost','500'),('cost',600),('onec_id','bad'),
    ('onec_id','00000000-0000-0000-0000-000000000000'),('barcode',2000000000022),
    ('barcode','2000000000023'),('barcode','1e12'),('moba_sku',123),
    ('moba_kind','Розница'),('moba_kind','Скидка'),('moba_confirmed','НЕТ'),
    ('cost_confirmed','НЕТ'),('moba_opt',None),('moba_opt',0),('moba_opt',float('inf')),
    ('moba_name',''),('moba_url','https://moba.ru.evil.example/item'),
    ('moba_url','https://moba.ru'),('moba_at','2026-11-10T12:00:00'),
    ('moba_at',(NOW-timedelta(hours=49)).isoformat()),
    ('moba_at',(NOW+timedelta(hours=1)).isoformat()),('reviewer',''),
    ('name','Дисплей Honor 20'),('selected','да'),
])
def test_uncertain_or_invalid_evidence_never_ready(field, value):
    assert validate(entry(**{field:value}))['errors']


def test_below_cost_blocks_publication_without_using_private_superopt():
    row = validate(entry())
    assert row['prices'] == dict(floor='550', opt='490', super_opt='550', retail='590')
    assert any('ОПТ ниже' in e for e in row['errors'])
    assert not any('СУПЕРОПТ выше ОПТ' in e for e in row['errors'])
    with pytest.raises(ValueError, match='Исправьте все ошибки'):
        x.assert_ready([row])


def test_profitable_exact_moba_price_is_ready_for_review():
    row = validate(entry(moba_opt=700))
    assert not row['errors']
    assert row['prices'] == dict(floor='550', opt='700', super_opt='550', retail='840')
    assert x.assert_ready([row]) == [row]


def test_missing_unselected_cost_never_invents_prices():
    row = validate(entry(selected='НЕТ', cost=None, onec_id=None, moba_opt=None))
    assert row['prices'] is None
    assert not row['errors']
    with pytest.raises(ValueError): x.assert_ready([row])


@pytest.mark.parametrize('key', ['sku','onec_id','barcode','moba_sku'])
def test_ambiguities_including_unselected_rows_block_confirmation(key):
    a, b = entry(), entry(sku='own-002', selected='НЕТ')
    b[key] = a[key]
    rows = x.validate([a,b],{'own-001':product(),'own-002':product(sku='own-002')},PARAMS,now=NOW)
    assert any('дубликат' in e for row in rows for e in row['errors'])
    with pytest.raises(ValueError): x.assert_ready(rows)


@pytest.mark.parametrize('s,r', [('0','1.2'),('1.01','1.2'),('.9','.99'),('NaN','1.2'),('.9','11')])
def test_invalid_ratios(s,r):
    with pytest.raises(ValueError): x.ratios(s,r)


def test_overflow_rejected_before_network_write():
    with pytest.raises(ValueError,match='превышает'):
        x.calculate(Decimal('99999999'),Decimal('99999999'),**PARAMS)


def test_real_xlsx_roundtrip_ignores_forged_output_formulas():
    entries, params = x.read_xlsx(raw_book(changes={'Q2':'=1','R2':1,'S2':1}))
    assert len(entries) == 1
    assert params == PARAMS
    row=x.validate(entries,{'own-001':product()},params,now=NOW)[0]
    assert row['prices']['opt'] == '490'
    assert row['barcode'] == '2000000000022'
    assert row['moba_sku'] == 'example-moba-001'


@pytest.mark.parametrize('cell,value',[('A2','=1+1'),('C2','=12345'),('L2','=490'),('I2','=HYPERLINK("https://evil.example","part")')])
def test_formulas_in_input_cells_rejected(cell,value):
    with pytest.raises(ValueError,match='формула'):
        x.read_xlsx(raw_book(changes={cell:value}))


def test_examples_sheet_never_becomes_catalogue():
    data=(Path(__file__).resolve().parents[1]/'app/assets/price-master.xlsx').read_bytes()
    with pytest.raises(ValueError,match='пуст'):
        x.read_xlsx(data)


def test_export_includes_inactive_and_unpriced_records_beyond_old_2000_limit():
    rows=[dict(sku=f'own-{i:05}',name='Тестовый товар',active=0 if i%2 else 1,selected='НЕТ') for i in range(7110)]
    entries,_=x.read_xlsx(x.workbook_bytes(rows))
    assert len(entries)==7110 and entries[-1]['sku']=='own-07109'
    assert entries[1]['active']==0


def test_fingerprint_includes_id_and_activity_changes():
    p=product(); before=x.fingerprint({p.sku:p},{})
    p.onec_id='22222222-2222-4222-8222-222222222222'
    assert x.fingerprint({p.sku:p},{})!=before
    p=product(); p.is_active=0
    assert x.fingerprint({p.sku:p},{})!=before


def test_csv_preserves_literal_text_and_barcode_and_ignores_supplied_totals():
    item = entry(product_id=100, opt=1, retail=2, super_opt=3, note='=2+2', price_locked='ДА')
    data = x.csv_bytes([item])
    assert b"'=2+2" in data
    rows, params = x.read_csv(data)
    assert rows[0]['barcode'] == item['barcode']
    assert rows[0]['product_id'] == 100 and rows[0]['note'] == '=2+2'
    assert not (x.CALCULATED & rows[0].keys())
    assert x.validate(rows, {item['sku']: product(id=100)}, params, now=NOW)[0]['prices']['super_opt'] == '550'
    assert x.validate(rows, {item['sku']: product(id=999)}, params, now=NOW)[0]['errors']


def test_private_tariff_is_server_owned_and_survives_approved_json_batch():
    import json
    row = validate(entry(moba_opt=600, preserved_super_opt='1'))
    assert not row['errors']
    assert row['preserved_super_opt'] == '550'
    restored = json.loads(json.dumps(row))
    recalculated = x.calculate_row(restored, PARAMS)
    assert {k: str(v) if v is not None else None for k, v in recalculated.items()} == restored['prices']
    fresh = x.validate([entry(moba_opt=600, preserved_super_opt='1')],
                       {'own-001':product(price_super_opt=None)}, PARAMS, now=NOW)[0]
    assert 'preserved_super_opt' not in fresh
    assert fresh['prices']['super_opt'] == '580'
