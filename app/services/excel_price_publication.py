"""Narrow selling-price command: re-read identity/cost, post price documents, read back.

No purchase price, catalogue, stock, warehouse or price-type writes are permitted here.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import json

from app.services.excel_prices import calculate_row, guid, money
from app.services.onec_odata import ZERO, TIERS, purchase_costs, add_purchase_price_overrides, changed_price_rows, onec_now


def selling_type_ids(price_types, rub):
    result = {}
    for name, tier in TIERS.items():
        matches = [t for t in price_types if t.get('Description') == name]
        if len(matches) != 1 or matches[0].get('ВалютаЦены_Key') != rub or matches[0].get('СпособЗаданияЦены') != 'Вручную':
            raise ValueError('Нужен однозначный ручной рублёвый вид продажной цены ' + name)
        result[tier] = guid(matches[0]['Ref_Key'])
    if len(set(result.values())) != 3:
        raise ValueError('Виды цен 1С должны иметь разные GUID')
    return result


def unambiguous_register_prices(client):
    """Do not silently choose between conflicting current records in two registers."""
    prices, conflicts = {}, set()
    for register in ('ЦеныНоменклатуры', 'ЦеныНоменклатуры25'):
        path = f"InformationRegister_{register}_RecordType/SliceLast(Period=datetime'{onec_now()}',Condition='')"
        for row in client.rows(path):
            if row.get('Active') is False or any(row.get(k) not in (None, '', ZERO) for k in
                    ('Характеристика_Key', 'ХарактеристикаЦО_Key', 'СерияЦО_Key', 'УпаковкаЦО_Key', 'Упаковка_Key')):
                continue
            key = (row['Номенклатура_Key'], row['ВидЦены_Key'])
            old = prices.get(key)
            if old and (Decimal(str(old.get('Цена'))) != Decimal(str(row.get('Цена')))
                        or old.get('Валюта_Key') != row.get('Валюта_Key')):
                conflicts.add(key[0])
            prices[key] = row
    return prices, conflicts


def read_source(client, purchase_type):
    catalog = client.rows('Catalog_Номенклатура', {
        '$filter': 'IsFolder eq false', '$orderby': 'Ref_Key',
        '$select': 'Ref_Key,Description,DeletionMark,Артикул'})
    currencies = client.rows('Catalog_Валюты', {'$select': 'Ref_Key,Code'})
    rubs = [r['Ref_Key'] for r in currencies if str(r.get('Code')) == '643']
    if len(rubs) != 1:
        raise ValueError('В 1С не найден однозначный рубль')
    types = client.price_types()
    costs = [t for t in types if t.get('Description') == purchase_type]
    if len(costs) > 1:
        raise ValueError('Неоднозначный вид закупочной цены в 1С')
    if costs and (costs[0].get('ВалютаЦены_Key') != rubs[0] or costs[0].get('СпособЗаданияЦены') != 'Вручную'):
        raise ValueError('Закупочная цена 1С должна быть ручной и рублёвой')
    current, conflicts = unambiguous_register_prices(client)
    receipts = client.rows('Document_ПриобретениеТоваровУслуг', {
        '$filter': 'Posted eq true and DeletionMark eq false', '$orderby': 'Date desc,Ref_Key desc',
        '$select': 'Ref_Key,Number,Date,Posted,DeletionMark,Валюта_Key,Товары'})
    return dict(catalog=catalog, rub=rubs[0], receipts=receipts, price_types=types,
                purchase_prices=[v for v in current.values() if costs and v.get('ВидЦены_Key') == costs[0]['Ref_Key']],
                barcodes=client.rows('InformationRegister_ШтрихкодыНоменклатуры'), price_conflicts=sorted(conflicts))


def checked_costs(source, keys=None):
    receipts = source['receipts']
    cost_prices = source['purchase_prices']
    if keys is not None:
        receipts = [{**d, 'Товары': [r for r in d.get('Товары', []) if r.get('Номенклатура_Key') in keys]} for d in receipts]
        cost_prices = [r for r in cost_prices if r.get('Номенклатура_Key') in keys]
    costs, _ = purchase_costs(receipts, source['rub'])
    for row in cost_prices:
        money(row.get('Цена'), 'Закупочная цена регистра')
        if row.get('Валюта_Key') != source['rub']:
            raise ValueError('Закупочная цена регистра не в рублях')
    costs = add_purchase_price_overrides(costs, cost_prices, source['rub'])
    # Two different latest documents at one timestamp require review, not GUID sorting.
    candidates = defaultdict(list)
    for doc in receipts:
        for line in doc.get('Товары', []):
            if line.get('Характеристика_Key') in (None, '', ZERO):
                candidates[line['Номенклатура_Key']].append((doc['Date'], doc['Ref_Key'], line))
    for key, data in costs.items():
        if candidates[key] and max(v[0] for v in candidates[key]) > data['date']:
            raise ValueError('Последнее поступление нельзя использовать как достоверную закупку: ' + key)
        latest = [v for v in candidates[key] if v[0] == data['date']]
        if len({v[1] for v in latest}) > 1:
            raise ValueError('Неоднозначные последние поступления для ' + key)
        for _, _, line in latest:
            money(line.get('СуммаСНДС', line.get('Сумма')), 'Сумма поступления')
            qty = Decimal(str(line.get('Количество', 0)))
            if not qty.is_finite() or qty <= 0:
                raise ValueError('Неизвестное количество в поступлении')
            packs = line.get('КоличествоУпаковок')
            if packs is not None and Decimal(str(packs)) != qty:
                raise ValueError('Закупка в упаковках требует проверки базовой единицы')
    return costs


def catalogue_export_costs(source):
    """Prepare a *read-only* catalogue export without treating zero 1C purchase
    register entries as real costs. Strict publication checks still reject zero.

    A zero register price overrides any older receipt: do not silently reuse
    the receipt as a verified purchase for that SKU.
    """
    zero_guids, rows = set(), []
    for record in source['purchase_prices']:
        try:
            raw = Decimal(str(record.get('Цена')))
        except Exception:
            raw = None
        if raw is not None and raw.is_finite() and raw == 0:
            if record.get('Валюта_Key') != source['rub']:
                raise ValueError('Закупочная цена регистра не в рублях')
            zero_guids.add(record['Номенклатура_Key'])
        else:
            rows.append(record)
    verified = checked_costs({**source, 'purchase_prices': rows})
    for key in zero_guids:
        verified.pop(key, None)
    return verified, zero_guids


def source_verifier(source, costs):
    keys = Counter(guid(r['Ref_Key']) for r in source['catalog'])
    catalog = {guid(r['Ref_Key']): r for r in source['catalog']}
    codes = defaultdict(set)
    conflicts = set(source.get('price_conflicts', []))
    for row in source['barcodes']:
        if all(row.get(k) in (None, '', ZERO) for k in ('Характеристика_Key', 'Серия_Key', 'Упаковка_Key')):
            codes[str(row['Штрихкод'])].add(guid(row['Номенклатура_Key']))

    def check(row):
        key = guid(row['onec_id'])
        if key in conflicts:
            raise ValueError('Регистры 1С дают неоднозначные цены: ' + row['sku'])
        if keys[key] != 1 or catalog[key].get('DeletionMark') is not False:
            raise ValueError('Товар отсутствует, удалён или неоднозначен в 1С: ' + row['sku'])
        if codes[row['barcode']] != {key}:
            raise ValueError('Штрихкод не подтверждён однозначно в 1С: ' + row['sku'])
        if row.get('cost') is None and key not in costs:
            return
        if key not in costs or row.get('cost') is None or costs[key]['cost'] != Decimal(str(row['cost'])):
            raise ValueError('Актуальная закупка 1С отличается/неизвестна: ' + row['sku'])

    return check


def verify_source(source, rows):
    keys = {guid(r['onec_id']) for r in rows}
    scoped = {**source,
              'receipts': [{**d, 'Товары': [r for r in d.get('Товары', []) if r.get('Номенклатура_Key') in keys]} for d in source['receipts']],
              'purchase_prices': [r for r in source['purchase_prices'] if r.get('Номенклатура_Key') in keys]}
    costs, _ = catalogue_export_costs(scoped)
    check = source_verifier(source, costs)
    for row in rows:
        check(row)
    return costs


def publish(rows, params, *, client, folder, batch_id, purchase_type):
    from run_onec_sync import return_prices, save_private
    source = read_source(client, purchase_type)
    costs = verify_source(source, rows)
    types = selling_type_ids(source['price_types'], source['rub'])
    items = []
    for row in rows:
        prices = calculate_row(row, params)
        if {k: str(v) if v is not None else None for k, v in prices.items()} != row['prices']:
            raise ValueError('Расчёт изменился после подтверждения')
        items.append(dict(id=row['onec_id'], sku=row['sku'], retail=int(prices['retail']),
                          wholesale=int(prices['opt']), super_wholesale=int(prices['super_opt']) if prices['super_opt'] else None))
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    current = client.current_prices()
    for row in rows:
        private = current.get((row['onec_id'], types['super_wholesale']), {}).get('Цена')
        if (private not in (None, 0) and (row.get('preserved_super_opt') is None
                or Decimal(str(private)) != Decimal(str(row['preserved_super_opt'])))):
            raise ValueError('Личный СуперОПТ 1С отличается от сайта; нужна сверка перед публикацией ОПТ')
    for item in items:
        if item['super_wholesale'] is None and current.get((item['id'], types['super_wholesale']), {}).get('Цена') not in (None, 0):
            raise ValueError('СУПЕРОПТ 1С существует при неизвестной закупке, требуется сверка')
    changes = changed_price_rows(items, types, current, source['rub'])
    journal_path = folder / f'publication-excel-{batch_id}.json'
    if journal_path.exists():
        intent = json.loads(journal_path.read_text(encoding='utf-8'))
        if intent['state'] not in ('onec_verified','complete') or changes:
            raise ValueError('Предыдущая отправка этого пакета требует сверки 1С')
    else:
        save_private(folder / f'excel-{batch_id}-before.json', dict(
            batch_id=batch_id, items=items, source_costs={r['onec_id']: str(costs[r['onec_id']]['cost']) if r['onec_id'] in costs else None for r in rows},
            prices=list(current.values()), planned_rows=changes))
        intent = dict(state='prepared', batch_id=batch_id, items=items, types=types,
                      rub=source['rub'], before=list(current.values()), rows=changes)
        save_private(journal_path, intent)
    documents = return_prices(client, changes, rub=source['rub'], folder=folder,
                              stamp=batch_id, price_table='Товары2_5')
    # Recheck ALL requested prices, including unchanged values and earlier chunks.
    final = client.current_prices()
    if changed_price_rows(items, types, final, source['rub']):
        raise ValueError('Обратная проверка всех тарифов 1С не пройдена')
    # A concurrent receipt/cost correction invalidates the approved floor.
    verify_source(read_source(client, purchase_type), rows)
    report = dict(batch_id=batch_id, verified_at=datetime.now(timezone.utc).isoformat(),
                  documents=documents, products=len(items), price_rows=len(changes), publication_journal=journal_path.name)
    save_private(journal_path, {**intent, 'state':'complete' if intent['state']=='complete' else 'onec_verified',
                               'documents':documents or intent.get('documents', [])})
    save_private(folder / f'excel-{batch_id}-verified.json', report)
    return report
