"""Read-only reconciliation; transport acknowledgement is never a stock reserve."""
import re
from collections import defaultdict
from decimal import Decimal
from app.services.onec_odata import ZERO


def match_order_headers(headers, site_id):
    marker = re.compile(r'Заказ с сайта\s*#' + re.escape(str(site_id)) + r'(?=\.|\s|$)', re.I)
    return [row for row in headers if not row.get('DeletionMark') and marker.search(row.get('Комментарий') or '')]


def reconcile_lines(expected, actual):
    def totals(rows, site):
        result = defaultdict(lambda: [Decimal(0), Decimal(0)])
        for row in rows:
            key = row['onec_id'] if site else row['Номенклатура_Key']
            if not key or (not site and row.get('Характеристика_Key') not in (None, '', ZERO)):
                raise ValueError('Нужна однозначная связь товаров и характеристик с 1С.')
            quantity = Decimal(str(row['quantity'] if site else row['Количество']))
            price = Decimal(str(row['price'] if site else row.get('Цена') or 0))
            if not quantity.is_finite() or not price.is_finite() or quantity <= 0 or price < 0:
                raise ValueError('В документе обнаружены некорректные количество или цена.')
            # Compare stored sums too: discounts must not disappear in a price-only comparison.
            amount = quantity * price if site else Decimal(str(row.get('Сумма', quantity * price)))
            if not amount.is_finite():
                raise ValueError('В документе некорректная сумма строки.')
            result[key][0] += quantity
            result[key][1] += amount
        return dict(result)
    wanted, found = totals(expected, True), totals(actual, False)
    keys = wanted.keys() | found.keys()
    return dict(site_lines=len(expected), onec_lines=len(actual),
                missing_prices=sum(Decimal(str(row.get('Цена') or 0)) <= 0 for row in actual),
                quantity_mismatches=sum(wanted.get(k, [0,0])[0] != found.get(k, [0,0])[0] for k in keys),
                amount_mismatches=sum(wanted.get(k, [0,0])[1] != found.get(k, [0,0])[1] for k in keys))


def check_order(client, site_id, expected, *, headers=None):
    if headers is None:
        headers = client.rows('Document_ЗаказКлиента', {
            '$filter': 'DeletionMark eq false',
            '$select': 'Ref_Key,Number,Date,Posted,DeletionMark,Комментарий'})
    matched = match_order_headers(headers, site_id)
    if len(matched) != 1:
        return dict(state='not_found' if not matched else 'duplicates', count=len(matched))
    header = matched[0]
    from uuid import UUID
    key = str(UUID(header['Ref_Key']))
    document = client.get("Document_ЗаказКлиента(guid'" + key + "')")
    return dict(state='found', number=header['Number'], date=header['Date'],
                posted=bool(header.get('Posted')), **reconcile_lines(expected, document['Товары']))


def reservation_diagnostics(client, site_id):
    """Inspect actual register balances before choosing stock-reservation rules."""
    from collections import Counter
    from uuid import UUID
    from app.services.onec_odata import onec_now
    headers = client.rows('Document_ЗаказКлиента', {
        '$filter':'DeletionMark eq false',
        '$select':'Ref_Key,Number,Date,Posted,DeletionMark,Комментарий'})
    matched = match_order_headers(headers, site_id)
    if len(matched) != 1:
        return dict(matches=len(matched))
    key = str(UUID(matched[0]['Ref_Key']))
    document = client.get("Document_ЗаказКлиента(guid'" + key + "')")
    goods = document['Товары']
    product_ids = {row['Номенклатура_Key'] for row in goods}
    stamp = onec_now()
    stock = client.rows(f"AccumulationRegister_ТоварыНаСкладах/Balance(Period=datetime'{stamp}',Condition='',Dimensions='Номенклатура,Характеристика,Склад')")
    reserves = client.rows(f"AccumulationRegister_ТоварыКОтгрузке/Balance(Period=datetime'{stamp}',Condition='',Dimensions='Номенклатура,Характеристика,Склад,ДокументОтгрузки')")
    movements = client.rows('AccumulationRegister_ТоварыНаСкладах_RecordType', {
        '$filter':'Active eq true',
        '$select':'Recorder,Recorder_Type,Period,Active,RecordType,Номенклатура_Key,Характеристика_Key,Склад_Key,ВНаличии,КОтгрузке'})
    return dict(number=document['Number'], posted=document['Posted'], status=document.get('Статус'),
                order_key=key, at=stamp,
                provision_options=dict(Counter(str(row.get('ВариантОбеспечения')) for row in goods)),
                order_lines=[{f:row.get(f) for f in ('Номенклатура_Key','Количество','Отменено','ВариантОбеспечения','Склад_Key')} for row in goods],
                stock=[row for row in stock if row.get('Номенклатура_Key') in product_ids],
                reservations=[row for row in reserves if row.get('Номенклатура_Key') in product_ids],
                movements=[row for row in movements if row.get('Номенклатура_Key') in product_ids])
