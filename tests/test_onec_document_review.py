from copy import deepcopy
from types import SimpleNamespace
import pytest
from app.services.onec_document_review import review

KEY='11111111-1111-4111-8111-111111111111'
WAREHOUSE='22222222-2222-4222-8222-222222222222'
TARGET='33333333-3333-4333-8333-333333333333'
PRODUCTS={'own-1':SimpleNamespace(onec_id=KEY,is_active=1)}


def command():
    return dict(operation='receipt',organization_id=KEY,warehouse_to=WAREHOUSE,
        basis='Учебное поступление №1, не реальный документ',
        lines=[dict(sku='own-1',onec_id=KEY,barcode='2000000000022',quantity=2,unit_cost=500)])


def test_inventory_preview_is_always_non_executable_and_has_stable_digest():
    a=review(command(),PRODUCTS); b=review(command(),PRODUCTS)
    assert a['digest']==b['digest'] and a['executable'] is False
    assert a['status']=='metadata_review_required'


@pytest.mark.parametrize('operation',['adjustment','balance','PATCH','sale','delete'])
def test_no_direct_stock_or_generic_mutation_commands(operation):
    row=command(); row['operation']=operation
    with pytest.raises(ValueError):review(row,PRODUCTS)


@pytest.mark.parametrize('quantity',[0,-1,True,1.5,'2',100001])
def test_no_negative_or_implicit_quantity(quantity):
    row=command(); row['lines'][0]['quantity']=quantity
    with pytest.raises(ValueError):review(row,PRODUCTS)


def test_transfer_requires_two_different_warehouses_and_no_cost_override():
    row=command(); row.update(operation='transfer',warehouse_from=WAREHOUSE)
    row['lines'][0].pop('unit_cost')
    with pytest.raises(ValueError):review(row,PRODUCTS)
    row['warehouse_to']=TARGET
    assert review(row,PRODUCTS)['executable'] is False
    row['lines'][0]['unit_cost']=10
    with pytest.raises(ValueError):review(row,PRODUCTS)


def test_unknown_keys_and_duplicate_goods_block_plan():
    row=command(); row['resource']='AccumulationRegister_ТоварыНаСкладах'
    with pytest.raises(ValueError):review(row,PRODUCTS)
    row=command(); row['lines']*=2
    with pytest.raises(ValueError):review(row,PRODUCTS)
