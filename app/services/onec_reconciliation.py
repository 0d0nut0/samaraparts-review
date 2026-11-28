"""Read-only reconciliation of already exported site orders against actual 1C.

Never writes to OData, site orders, stock or financial documents. Output
contains IDs/statuses only, no customer names, phones or connection details.
"""
from collections import Counter

from app.services.onec_order_check import check_order

ORDER_HEADERS = 'Document_ЗаказКлиента'
HEADER_FIELDS = 'Ref_Key,Number,Date,Posted,DeletionMark,Комментарий'


def audit_orders(client, orders: list) -> dict:
    """Fetch 1C order headers once and inspect each exported site order."""
    headers = client.rows(ORDER_HEADERS, {
        '$filter': 'DeletionMark eq false',
        '$select': HEADER_FIELDS,
    }) if orders else []
    results = []
    for order in orders:
        row = {'site_order_id': order.id, 'site_status': order.status.name}
        expected = [{'onec_id': item.product.onec_id if item.product else None,
                     'quantity': item.quantity, 'price': item.price_at_time}
                    for item in order.items]
        try:
            check = check_order(client, order.id, expected, headers=headers)
            row['onec_state'] = check['state']
            if check['state'] == 'found':
                row['onec_number'] = check['number']
                row['posted'] = check['posted']
                row['quantity_mismatches'] = check['quantity_mismatches']
                row['amount_mismatches'] = check['amount_mismatches']
                row['missing_prices'] = check['missing_prices']
                if (check['quantity_mismatches'] or check['amount_mismatches']
                        or check['missing_prices']):
                    row['state'] = 'mismatch'
                elif not check['posted']:
                    row['state'] = 'unposted'
                else:
                    row['state'] = 'verified'
            else:
                row['state'] = check['state']
                row['matches'] = check['count']
        except (ValueError, KeyError, TypeError, OverflowError):
            row['state'] = 'invalid_mapping_or_data'
        if order.status.name == 'CANCELLED':
            # A local cancellation does not cancel the 1C document.
            row['manual_review'] = 'cancelled_on_site_after_export'
        results.append(row)
    counts = dict(Counter(item['state'] for item in results))
    return {'checked': len(results), 'summary': counts,
            'attention': sum(bool(item['state'] != 'verified' or item.get('manual_review')) for item in results),
            'orders': results}
