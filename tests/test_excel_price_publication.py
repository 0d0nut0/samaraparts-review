"""Exercise actual document posting/read-back code against a deterministic 1C fake."""
from copy import deepcopy
from decimal import Decimal
import os
from unittest.mock import patch
import pytest

from app.services import excel_price_publication as pub
from app.services.onec_odata import PRICE_DOC, TIERS, ZERO
from test_excel_price_master import KEY, entry, PARAMS, validate

RUB='22222222-2222-4222-8222-222222222222'
DOC='33333333-3333-4333-8333-333333333333'
TYPE_IDS=[f'44444444-4444-4444-8444-{i:012}' for i in range(3)]


class OneCFake:
    def __init__(self):
        self.writes=[]; self.prices={}; self.docs={}; self.fail_post=False; self.fail_readback=False
        self.source=dict(catalog=[dict(Ref_Key=KEY,DeletionMark=False)],rub=RUB,
            barcodes=[{'Номенклатура_Key':KEY,'Штрихкод':'2000000000022'}],purchase_prices=[],
            receipts=[{'Ref_Key':DOC,'Date':'2026-11-01T12:00:00','Валюта_Key':RUB,
                'Товары':[{'Номенклатура_Key':KEY,'Количество':2,'Сумма':1000}]}],
            price_types=[{'Ref_Key':key,'Description':name,'ВалютаЦены_Key':RUB,'СпособЗаданияЦены':'Вручную'}
                         for key,name in zip(TYPE_IDS,TIERS)])
    def rows(self, resource, params=None):
        return list(self.docs.values()) if resource==PRICE_DOC else []
    def current_prices(self):
        return {} if self.fail_readback else deepcopy(self.prices)
    def write(self,resource,payload=None,method='POST'):
        assert resource==PRICE_DOC or resource.startswith(PRICE_DOC+"(guid'")
        self.writes.append((resource,payload))
        if resource==PRICE_DOC:
            key=f'55555555-5555-4555-8555-{len(self.docs)+1:012}'
            self.docs[key]=dict(payload,Ref_Key=key,Number=str(len(self.docs)+1),Posted=False)
            return deepcopy(self.docs[key])
        if self.fail_post:
            raise TimeoutError('Response lost after possible server commit')
        doc=next(d for key,d in self.docs.items() if key in resource)
        doc['Posted']=True
        for row in doc['Товары2_5']:
            self.prices[(row['Номенклатура_Key'],row['ВидЦены_Key'])]=deepcopy(row)
    def get(self,resource,params=None):
        return deepcopy(next(d for key,d in self.docs.items() if key in resource))


def run(fake,tmp_path,rows=None):
    with patch.object(pub,'read_source',side_effect=lambda *a:deepcopy(fake.source)):
        return pub.publish(rows or [validate(entry())],PARAMS,client=fake,folder=tmp_path,
                           batch_id='test-batch',purchase_type='Закупочная')


def test_only_three_selling_prices_are_documented_and_verified(tmp_path):
    fake=OneCFake(); report=run(fake,tmp_path)
    assert report['products']==1 and report['price_rows']==3
    assert len(report['documents'])==1
    values={Decimal(str(r['Цена'])) for r in fake.prices.values()}
    assert values=={Decimal(490),Decimal(550),Decimal(590)}
    assert len(fake.writes)==2  # create price document, then post
    assert all(r['ВидЦены_Key'] in TYPE_IDS for r in fake.prices.values())
    snapshot = tmp_path/'excel-test-batch-before.json'
    assert snapshot.is_file()
    # Windows exposes ACLs rather than POSIX 0600 permission bits.
    if os.name == 'posix':
        assert snapshot.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('site_private', [550, None])
def test_private_tariff_difference_in_onec_never_overwrites_it(tmp_path, site_private):
    from test_excel_price_master import product, NOW
    from app.services.excel_prices import validate as validate_rows
    fake = OneCFake()
    private_type = dict(zip(TIERS.values(), TYPE_IDS))['super_wholesale']
    fake.prices[(KEY, private_type)] = {'Цена':800, 'Валюта_Key':RUB}
    rows = validate_rows([entry(moba_opt=600)], {'own-001':product(price_super_opt=site_private)}, PARAMS, now=NOW)
    with pytest.raises(ValueError, match='Личный СуперОПТ 1С отличается'):
        run(fake, tmp_path, rows)
    assert fake.writes == []


@pytest.mark.parametrize('change', ['cost','barcode','deleted','duplicate','type','currency'])
def test_live_identity_cost_and_type_errors_never_write(change,tmp_path):
    fake=OneCFake()
    if change=='cost': fake.source['receipts'][0]['Товары'][0]['Сумма']=1200
    if change=='barcode': fake.source['barcodes'][0]['Штрихкод']='2000000000039'
    if change=='deleted': fake.source['catalog'][0]['DeletionMark']=True
    if change=='duplicate': fake.source['catalog']*=2
    if change=='type': fake.source['price_types']=[]
    if change=='currency': fake.source['price_types'][0]['ВалютаЦены_Key']=ZERO
    with pytest.raises(ValueError): run(fake,tmp_path)
    assert not fake.writes


def test_timeout_does_not_blindly_repeat_post(tmp_path):
    fake=OneCFake(); fake.fail_post=True
    with pytest.raises(TimeoutError): run(fake,tmp_path)
    assert len(fake.writes)==2


def test_posted_document_with_wrong_register_is_not_success(tmp_path):
    fake=OneCFake(); fake.fail_readback=True
    with pytest.raises(ValueError,match='register prices differ'): run(fake,tmp_path)


def test_all_unchanged_prices_are_read_back_without_any_write(tmp_path):
    fake=OneCFake(); run(fake,tmp_path); fake.writes=[]
    report=run(fake,tmp_path)
    assert report['price_rows']==0 and fake.writes==[]
    import json
    assert json.loads((tmp_path/'excel-test-batch-before.json').read_text(encoding='utf-8'))['prices'] == []


def test_failed_excel_publication_blocks_a_later_regulated_job(tmp_path):
    from app.services.onec_lock import assert_publications_reconciled
    fake=OneCFake(); fake.fail_post=True
    with pytest.raises(TimeoutError):
        run(fake,tmp_path)
    with pytest.raises(ValueError,match='сверки'):
        assert_publications_reconciled(tmp_path)


def test_tied_last_receipts_and_pack_units_require_review(tmp_path):
    fake=OneCFake(); second=deepcopy(fake.source['receipts'][0]); second['Ref_Key']=KEY
    fake.source['receipts'].append(second)
    with pytest.raises(ValueError,match='Неоднозначные'): run(fake,tmp_path)
    assert not fake.writes
    fake=OneCFake(); fake.source['receipts'][0]['Товары'][0]['КоличествоУпаковок']=1
    with pytest.raises(ValueError,match='упаковках'): run(fake,tmp_path)
    assert not fake.writes


def test_newer_unusable_foreign_purchase_does_not_fall_back_to_old_cost(tmp_path):
    fake=OneCFake(); second=deepcopy(fake.source['receipts'][0]); second.update(Ref_Key=KEY,Date='2026-11-02T12:00:00',Валюта_Key=ZERO)
    fake.source['receipts'].append(second)
    with pytest.raises(ValueError,match='Последнее'): run(fake,tmp_path)
    assert not fake.writes


def test_cost_changes_during_write_require_reconciliation(tmp_path):
    fake=OneCFake(); changed=deepcopy(fake.source); changed['receipts'][0]['Товары'][0]['Сумма']=1200
    with patch.object(pub,'read_source',side_effect=[fake.source,changed]):
        with pytest.raises(ValueError,match='закупка'):
            pub.publish([validate(entry())],PARAMS,client=fake,folder=tmp_path,batch_id='test',purchase_type='Закупочная')
    assert len(fake.writes)==2


def test_catalogue_batch_crosses_1c_document_boundary_without_losing_tariffs(tmp_path):
    fake=OneCFake(); rows=[]; fake.source['catalog']=[]; fake.source['barcodes']=[]
    fake.source['receipts'][0]['Товары']=[]
    for i in range(334):  # three tariffs → 1002 rows, two actual documents
        key=f'66666666-6666-4666-8666-{i+1:012}'
        row=deepcopy(validate(entry())); row.update(sku=f'bulk-{i}',onec_id=key,barcode=f'9000{i:06}')
        rows.append(row)
        fake.source['catalog'].append(dict(Ref_Key=key,DeletionMark=False))
        fake.source['barcodes'].append({'Номенклатура_Key':key,'Штрихкод':row['barcode']})
        fake.source['receipts'][0]['Товары'].append({'Номенклатура_Key':key,'Количество':2,'Сумма':1000})
    report=run(fake,tmp_path,rows)
    assert len(report['documents'])==2 and len(fake.prices)==1002
    assert len(fake.writes)==4


def test_conflicting_registers_are_reported_without_choosing_one(tmp_path):
    line={'Номенклатура_Key':KEY,'ВидЦены_Key':TYPE_IDS[0],'Цена':550,'Валюта_Key':RUB}
    client=type('ReadOnly',(),{'rows':lambda self,path:[dict(line,Цена=660 if 'ЦеныНоменклатуры25' in path else 550)]})()
    _,conflicts=pub.unambiguous_register_prices(client)
    assert conflicts=={KEY}
    fake=OneCFake(); fake.source['price_conflicts']=[KEY]
    with pytest.raises(ValueError,match='неоднозначные цены'):run(fake,tmp_path)
    assert not fake.writes


def test_invalid_newer_purchase_register_value_never_falls_back_to_receipt(tmp_path):
    fake=OneCFake(); fake.source['purchase_prices']=[{'Номенклатура_Key':KEY,'Цена':0,'Валюта_Key':RUB,'Period':'2026-11-03T12:00:00'}]
    with pytest.raises(ValueError):run(fake,tmp_path)
    assert not fake.writes



def test_catalogue_export_treats_zero_purchase_as_missing_without_weakening_publish():
    fake = OneCFake()
    fake.source['purchase_prices'] = [
        {'Номенклатура_Key': KEY, 'Цена': 0, 'Валюта_Key': RUB, 'Period': '2026-11-03T12:00:00'}
    ]
    costs, zero_guids = pub.catalogue_export_costs(fake.source)
    assert zero_guids == {KEY}
    assert KEY not in costs
    # A price publication must still refuse this record.
    with pytest.raises(ValueError):
        pub.checked_costs(fake.source)

    source = OneCFake().source
    costs, zero_guids = pub.catalogue_export_costs(source)
    assert not zero_guids
    assert costs[KEY]['cost'] == Decimal('500')
