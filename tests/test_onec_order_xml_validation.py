"""CommerceML orders must never silently substitute unknown item IDs or totals."""
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
import xml.etree.ElementTree as ET

import pytest

from app.config import settings
from app.models.order import OrderStatus, OrderType
from app.services.onec_exchange import orders_xml


def order(*, mapped=True, quantity=2, price='100', total='200'):
    product = SimpleNamespace(id=9, onec_id='onec-guid' if mapped else None,
                              sku='SKU', name='Test item')
    item = SimpleNamespace(product=product, product_id=9, quantity=quantity,
                           price_at_time=Decimal(price))
    return SimpleNamespace(id=123, created_at=datetime(2026, 11, 10, 10, 0),
                           customer_name='Internal test', customer_phone='test', user_id=None,
                           city=SimpleNamespace(name='Samara'), address='', status=OrderStatus.PENDING,
                           order_type=OrderType.RETAIL, total_amount=Decimal(total), items=[item])


def test_valid_mapped_order_has_stable_document_id_and_money():
    with patch.object(settings, 'ONEC_SOURCE_ONLY', True):
        document = ET.fromstring(orders_xml([order()])).find('Документ')
    assert document.findtext('Ид') == 'site-order-123'
    assert document.findtext('Товары/Товар/Ид') == 'onec-guid'
    assert document.findtext('Товары/Товар/Сумма') == '200.00'


@pytest.mark.parametrize('invalid', [
    dict(mapped=False), dict(quantity=0), dict(quantity=-2),
    dict(price='0'), dict(price='NaN'), dict(total='199'),
])
def test_invalid_order_is_never_exported(invalid):
    with patch.object(settings, 'ONEC_SOURCE_ONLY', True):
        with pytest.raises(ValueError):
            orders_xml([order(**invalid)])


def test_legacy_non_1c_mode_retains_sku_fallback():
    with patch.object(settings, 'ONEC_SOURCE_ONLY', False):
        doc = ET.fromstring(orders_xml([order(mapped=False)])).find('Документ')
    assert doc.findtext('Товары/Товар/Ид') == 'SKU'


def test_invalid_customer_control_characters_do_not_break_xml():
    sample = order()
    sample.customer_name = 'A\x0bB'
    sample.address = 'Building\x00B'
    sample.items[0].product.name = 'Part\ud800broken'
    with patch.object(settings, 'ONEC_SOURCE_ONLY', True):
        document = ET.fromstring(orders_xml([sample])).find('Документ')
    assert document.findtext('Контрагенты/Контрагент/Наименование') == 'AB'
    assert 'BuildingB' in document.findtext('Комментарий')
    assert document.findtext('Товары/Товар/Наименование') == 'Partbroken'
