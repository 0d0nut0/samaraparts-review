import io
import json
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import openpyxl
import pytest
from app.services import excel_prices as x
from app.services import price_center as center
from test_excel_price_master import entry, product, PARAMS, NOW, KEY, raw_book
from test_excel_price_publication import OneCFake


def checked(**values):
    return x.validate([entry(**values)],{'own-001':product()},PARAMS,now=NOW)[0]


@pytest.mark.parametrize('mode,extra,opt',[
    ('Ручная',dict(manual_opt=1750),1750),
    ('По закупке',dict(cost_markup=.22),610),
    ('По закупке',dict(),610),
])
def test_manual_and_cost_modes_need_no_supplier_match(mode,extra,opt):
    row=checked(mode=mode,moba_name=None,moba_sku=None,moba_opt=None,moba_confirmed=None,moba_at=None,**extra)
    assert not row['errors'] and row['prices']['opt']==str(opt)
    assert row['moba_sku'] is None


@pytest.mark.parametrize('manual',[None,0,550.01,float('nan'),True])
def test_manual_price_is_never_silently_repaired(manual):
    row=checked(mode='Ручная',manual_opt=manual)
    assert row['errors'] and not row['prices']


@pytest.mark.parametrize('markup',[0,.09,.10,'0.3',True,float('nan'),11])
def test_cost_markup_cannot_override_policy(markup):
    assert checked(mode='По закупке',cost_markup=markup)['errors']


def test_inactive_source_cannot_change_price_or_block_manual_mode():
    row=checked(mode='Ручная',manual_opt=1750,moba_opt=1,moba_at='broken',moba_url='untrusted')
    assert not row['errors'] and row['prices']['opt']=='1750'


@pytest.mark.parametrize('mode,fields',[('Ручная',dict(manual_opt=1750)),('По закупке',dict(cost_markup=.22))])
def test_unknown_purchase_blocks_cost_mode_and_keeps_existing_private_tariff(mode,fields):
    row = checked(mode=mode,cost=None,**fields)
    if mode == 'По закупке':
        assert row['errors']
    else:
        assert not row['errors'] and row['prices']['super_opt'] == '550'
        assert row['warnings']


def test_live_cost_is_allowed_only_via_server_authorized_source():
    row=entry(mode='По закупке',cost_markup=.22,cost=600,cost_origin='live_1c')
    assert x.validate([row],{'own-001':product()},PARAMS,now=NOW)[0]['errors']
    valid=x.validate([row],{'own-001':product()},PARAMS,now=NOW,allow_live_cost=True)[0]
    assert not valid['errors'] and valid['prices']['opt']=='740'


def test_per_product_coefficients_cannot_override_policy():
    entries,params=x.read_xlsx(raw_book([entry(mode='Ручная',manual_opt=1750,super_factor=.95,retail_factor=1.5)]))
    row=x.validate(entries,{'own-001':product()},params,now=NOW)[0]
    assert row['errors'] and row['prices'] is None


def test_legacy_23_column_workbook_remains_explicitly_moba():
    wb=openpyxl.load_workbook(io.BytesIO(raw_book()))
    wb['Каталог'].delete_cols(24,len(x.HEADERS)-23)
    out=io.BytesIO();wb.save(out);wb.close()
    entries,_=x.read_xlsx(out.getvalue())
    assert entries[0]['mode']=='Moba'


def policies():
    saved=checked(); saved['policy_params']=PARAMS
    return [SimpleNamespace(sku='own-001',pricing_mode='moba',barcode='2000000000022',moba_sku='example-moba-001',evidence=saved),
            SimpleNamespace(sku='manual',pricing_mode='manual',barcode='9999',moba_sku=None,evidence={})]


def supplier(**kw):
    row=dict(article='example-moba-001',name=entry()['moba_name'],link=entry()['moba_url'],price=9999,discountPrice=700)
    row.update(kw)
    return dict(complete=True,errors=[],fetched_at=NOW.isoformat(),products=[row])


def test_refresh_uses_only_exact_article_green_price_and_skips_manual():
    p=product(); rows,skipped=center.refresh_rows(policies(),{'own-001':p},OneCFake().source,supplier())
    assert skipped==1 and len(rows)==1
    assert rows[0]['moba_opt']==700 and not rows[0]['refresh_errors']
    assert p.price_opt==600  # planning has no writes


@pytest.mark.parametrize('change',[
    dict(article='almost-same'),dict(name='Honor 20'),dict(link='https://moba.ru/another-card'),
    dict(discountPrice=None),dict(discountPrice=0),dict(discountPrice='700')])
def test_refresh_never_falls_back_to_names_retail_or_old_supplier_price(change):
    rows,_=center.refresh_rows(policies(),{'own-001':product()},OneCFake().source,supplier(**change))
    assert rows[0]['refresh_errors'] and rows[0]['moba_opt'] is None


def test_duplicate_supplier_article_requires_review():
    snap=supplier();snap['products']*=2
    rows,_=center.refresh_rows(policies(),{'own-001':product()},OneCFake().source,snap)
    assert rows[0]['refresh_errors']


def test_cost_refresh_uses_new_policy_for_preexisting_mapping():
    pol=policies();pol[0].pricing_mode='purchase';pol[0].moba_sku=None
    pol[0].evidence.update(mode='По закупке',cost_markup=.22,policy_params=dict(super_factor='.95',retail_factor='1.5'))
    source=OneCFake().source;source['receipts'][0]['Товары'][0]['Сумма']=1200
    rows,_=center.refresh_rows(pol,{'own-001':product()},source)
    row=x.validate(rows,{'own-001':product()},PARAMS,now=NOW,allow_live_cost=True)[0]
    assert not row['errors']
    assert row['prices']==dict(floor='660',opt='740',super_opt='550',retail='890')


@pytest.mark.parametrize('change',[
    dict(complete=False),dict(errors=['partial']),dict(fetched_at=(NOW-timedelta(hours=49)).isoformat()),
    dict(fetched_at=(NOW+timedelta(minutes=1)).isoformat())])
def test_partial_stale_and_future_supplier_snapshot_cannot_refresh(tmp_path,change):
    snap=supplier();snap.update(change);path=tmp_path/'source.json';path.write_text(json.dumps(snap))
    with pytest.raises(ValueError):center.load_supplier(path,now=NOW)


def test_form_does_not_accept_forged_purchase_guid_or_inactive_source_values():
    p=product();form=dict(mode='Ручная',manual_opt='1750',super_factor='0,9',retail_factor='1,2',
        cost='1',onec_id='fake',cost_markup='bad',moba_opt='bad')
    row=center.form_row(form,p)
    assert row['cost']==500 and row['onec_id']==KEY and row['manual_opt']==1750
    assert row['moba_opt'] is None and row['cost_markup'] is None


def test_saved_moba_policy_overrides_a_false_manual_lock_on_refresh():
    p = product(prices_locked=True)
    rows, skipped = center.refresh_rows(policies(), {p.sku: p}, OneCFake().source, supplier())
    assert len(rows) == 1 and skipped == 1
    assert rows[0]['moba_opt'] == 700
    assert p.price_opt == 600
