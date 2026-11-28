"""Read-only audit detects duplicates, amounts, no document, unposted and cancellations."""
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.models.order import OrderStatus
from app.services.onec_reconciliation import audit_orders
from app.services.onec_order_check import match_order_headers


def order(order_id: int, status=OrderStatus.PENDING, product='goods'):
    item = SimpleNamespace(product=SimpleNamespace(onec_id=product),
                           quantity=2, price_at_time=Decimal('100'))
    return SimpleNamespace(id=order_id, status=status, items=[item])


def header(order_id, *, posted=True, key=None):
    return {'Ref_Key': key or str(uuid4()), 'Комментарий': f'Заказ с сайта #{order_id}. Самара',
            'DeletionMark': False, 'Number': f'00000-{order_id}',
            'Date': '2026-11-10T10:00:00', 'Posted': posted}


class ReadOnlyOneC:
    def __init__(self, headers, items):
        self.headers, self.items, self.requested = headers, items, []

    def rows(self, name, params):
        self.requested.append(('rows', name))
        assert name == 'Document_ЗаказКлиента'
        return self.headers

    def get(self, resource, params=None):
        self.requested.append(('get', resource))
        key = resource.split("guid'")[1].split("'")[0]
        return {'Товары': self.items[key]}


def line(*, item='goods', qty=2, price=100, amount=200):
    return {'Номенклатура_Key': item, 'Количество': qty, 'Цена': price, 'Сумма': amount}


def test_matching_order_reads_onec_once_and_carries_no_customer_pii():
    a, b = header(1), header(2)
    client = ReadOnlyOneC([a, b], {a['Ref_Key']: [line()], b['Ref_Key']: [line()]})
    result = audit_orders(client, [order(1), order(2)])
    assert result['checked'] == 2
    assert result['attention'] == 0
    assert result['summary'] == {'verified': 2}
    assert sum(kind == 'rows' for kind, _ in client.requested) == 1
    assert all(item['state'] == 'verified' for item in result['orders'])


def test_missing_duplicate_unposted_and_mismatch_are_explicit():
    a, b = header(2), header(3, posted=False)
    duplicate = header(2)
    different = header(4)
    client = ReadOnlyOneC([a, duplicate, b, different], {
        a['Ref_Key']: [line()], duplicate['Ref_Key']: [line()],
        b['Ref_Key']: [line()], different['Ref_Key']: [line(amount=100)],
    })
    result = audit_orders(client, [order(i) for i in range(1, 5)])
    assert [item['state'] for item in result['orders']] == [
        'not_found', 'duplicates', 'unposted', 'mismatch']
    assert result['attention'] == 4


def test_cancellation_requires_operator_even_if_lines_match():
    h = header(10)
    result = audit_orders(ReadOnlyOneC([h], {h['Ref_Key']: [line()]}),
                          [order(10, OrderStatus.CANCELLED)])
    assert result['summary'] == {'verified': 1}
    assert result['attention'] == 1
    assert result['orders'][0]['manual_review'] == 'cancelled_on_site_after_export'


def test_mismapped_product_is_reported_not_written():
    h = header(11)
    result = audit_orders(ReadOnlyOneC([h], {h['Ref_Key']: [line()]}), [order(11, product=None)])
    assert result['summary'] == {'invalid_mapping_or_data': 1}


def test_order_marker_must_not_match_suffix_letters():
    assert match_order_headers([{'Комментарий': 'Заказ с сайта #5abc.'}], 5) == []
    assert len(match_order_headers([{'Комментарий': 'Заказ с сайта #5.'}], 5)) == 1
