"""1С → товары/последняя закупка → цены Moba → установка цен в 1С.

Без --apply выполняет расчёт в транзакции с откатом, без записи в 1С.
--cached-source использует снимок var/onec-api только для диагностики.
"""
import argparse
import asyncio
try:
    import fcntl
except ImportError:
    fcntl = None
import hashlib
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from decimal import Decimal

from sqlalchemy import select, delete, func, text

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import Product, MobaPrice, Stock, UserCart, Order, OrderItem, InventoryTransaction, ProductPriceEvidence
from app.services import onec_exchange
from app.services.catalog_sync import sync_snapshot
from app.services.onec_odata import (OneCClient, TIERS, PRICE_DOC, commerce_xml,
                                     purchase_costs, add_purchase_price_overrides,
                                     changed_price_rows, price_document)
from scripts.sync_catalog_prices import read_catalog
from app.services.onec_inventory import apply_stock_snapshot
from app.services.onec_identity import plan_catalog
from app.services.onec_purchase_guard import sync_purchase_costs
from app.services.pricing import RULE


def price_signature(items):
    """Ignore diagnostic timestamps; compare identity, locks and every tariff."""
    fields = ('id', 'sku', 'retail', 'wholesale', 'super_wholesale', 'purchase', 'prices_locked')
    return sorted((str(item.get('sku')), tuple(str(item.get(k)) for k in fields)) for item in items)


def save_private(path, value):
    temporary = path.with_suffix('.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, default=str, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


async def save_site_backup(folder, stamp):
    async with AsyncSessionLocal() as db:
        save_private(folder / f'full-site-before-{stamp}.json', await business_snapshot(db))


async def business_snapshot(db):
    snapshot = {}
    for model in (Product, MobaPrice, Stock, ProductPriceEvidence):
        fields = [c.name for c in model.__table__.columns]
        primary_key = next(iter(model.__table__.primary_key)).name
        snapshot[model.__tablename__] = {
            getattr(row, primary_key): {field: getattr(row, field) for field in fields}
            for row in (await db.execute(select(model))).scalars()}
    return snapshot


def backup_changes(before, after):
    """Keep originals for changed/deleted rows and IDs of newly created rows."""
    result = {}
    for table, old in before.items():
        new = after[table]
        changed = [value for key, value in old.items() if new.get(key) != value]
        created = sorted(new.keys() - old.keys())
        if changed or created:
            result[table] = dict(before=changed, created_ids=created)
    return result


async def prepare(snapshot, moba, *, apply, folder, stamp, source_changed, reset_test_site=False, verified_items=None,
                  prices_only=False, excluded_skus=()):
    async with AsyncSessionLocal() as db:
        before_business = await business_snapshot(db) if apply or prices_only else None
        cleared = {}
        if reset_test_site:
            if not apply or not settings.ONEC_SOURCE_ONLY or not settings.ONEC_IMPORT_STOCKS or not snapshot.get('stock',{}).get('complete'):
                raise ValueError('Site reset requires a live complete 1C source and stock import')
            if db.bind.dialect.name == 'postgresql':
                await db.execute(text('LOCK TABLE orders, order_items, inventory_transactions, user_cart, stocks, products, moba_prices IN ACCESS EXCLUSIVE MODE'))
            for model in [OrderItem, Order, InventoryTransaction, UserCart, Stock, Product, MobaPrice]:
                cleared[model.__tablename__] = (await db.execute(select(func.count()).select_from(model))).scalar_one()
                await db.execute(delete(model))
        stocks = list((await db.execute(select(Stock.id, Stock.quantity).order_by(Stock.id))).all())
        if prices_only:
            from app.services.excel_price_publication import catalogue_export_costs
            costs, zeros = catalogue_export_costs(snapshot)
            skipped = len(zeros)
        else:
            costs, skipped = purchase_costs(snapshot['receipts'], snapshot['rub'])
            costs = add_purchase_price_overrides(costs, snapshot.get('purchase_prices', []), snapshot['rub'])
        report = dict(source_products=len(snapshot['catalog']), source_receipts=len(snapshot['receipts']),
                      purchase_costs=len(costs), ignored_purchase_documents=skipped)
        if reset_test_site:
            report['cleared_test_data'] = cleared
        if prices_only:
            if apply:
                # Price commands share the process lock and also lock catalogue
                # rows against simultaneous single-product edits.
                await db.execute(select(Product).order_by(Product.sku).with_for_update())
                await db.execute(select(MobaPrice).order_by(MobaPrice.sku).with_for_update())
                await db.execute(select(ProductPriceEvidence).order_by(ProductPriceEvidence.sku).with_for_update())
                before_business = await business_snapshot(db)
            pricing = await db.run_sync(lambda session: sync_snapshot(
                session, moba, apply=True, verified_costs=costs, require_fresh=moba is not None,
                allow_fallback=moba is None, excluded_skus=excluded_skus))
            report['pricing'] = pricing['summary']
            report['price_warnings'] = [{k:r.get(k) for k in ('sku','status','warnings')}
                                        for r in pricing['products'] if r.get('warnings') or not r.get('opt')]
            save_private(folder / 'latest-catalog-plan.json', pricing)
            await db.flush()
        elif source_changed or not apply:
            name_file = Path(settings.ONEC_CATALOG_MAP)
            names = json.loads(name_file.read_text(encoding='utf-8')) if name_file.is_file() else {}
            before_products = list((await db.execute(select(Product))).scalars())
            linked_before = sum(bool(p.onec_id) for p in before_products)
            imported = await onec_exchange.import_catalog(db, commerce_xml(snapshot, names))
            if not linked_before and len(before_products) > 100 and imported.created > 50:
                raise ValueError('Initial 1C mapping would create too many duplicate products; review required')
            linked = {p.onec_id: p for p in (await db.execute(select(Product))).scalars() if p.onec_id}
            # The 186 (and any other) admin-locked products must retain their
            # manually validated cost as well as all three selling prices.
            # 1C may still update their stock, but not their prices/cost.
            cost_report = sync_purchase_costs(linked, snapshot['catalog'], costs)
            await db.flush()
            aliases = {p['sku']: p for p in read_catalog(Path('catalog.xlsx'))} if Path('catalog.xlsx').exists() else {}
            if settings.ONEC_SOURCE_ONLY:
                # Old Excel names are reference aliases only. Goods and quantities
                # are created solely from the actual 1C catalogue.
                aliases = {p.sku:aliases[names[p.name.casefold()]] for p in linked.values()
                           if names.get(p.name.casefold()) in aliases}
            pricing = await db.run_sync(lambda session: sync_snapshot(session, moba, apply=True, aliases=aliases))
            save_private(folder / 'latest-catalog-plan.json', pricing)
            await db.flush()
            after = list((await db.execute(select(Stock.id, Stock.quantity).order_by(Stock.id))).all())
            if stocks != after:
                raise ValueError('Inventory changed unexpectedly; transaction rolled back')
            report.update(created=imported.created, linked_or_updated=imported.updated,
                          **cost_report, pricing=pricing['summary'])
        else:
            report['source_unchanged'] = True
        feed = await onec_exchange.price_feed(db)
        if prices_only:
            allowed = {r['sku'] for r in pricing['products'] if r.get('opt')}
            active_guids = {r['Ref_Key'] for r in snapshot['catalog'] if r.get('DeletionMark') is False}
            feed['items'] = [dict(r, purchase=None) for r in feed['items']
                             if r['sku'] in allowed and r['id'] in active_guids]
        report['priced_products'] = len(feed['items'])
        report['super_prices'] = sum(p['super_wholesale'] is not None for p in feed['items'])
        if prices_only:
            delta = backup_changes(before_business, await business_snapshot(db))
            report['site_changes_present'] = bool(delta)
            report['site_changed_rows'] = {table:len(data['before'])+len(data['created_ids']) for table, data in delta.items()}
        if settings.ONEC_IMPORT_STOCKS and not prices_only:
            report.update(await apply_stock_snapshot(db, snapshot['stock']))
        if apply:
            if verified_items is None or price_signature(feed['items']) != price_signature(verified_items):
                raise ValueError('Цены сайта изменились во время записи в 1С. Публикация отменена; повторите обмен.')
            await db.flush()
            changes = backup_changes(before_business, await business_snapshot(db))
            if changes:
                save_private(folder / f'before-site-{stamp}.json', dict(format=2, changes=changes))
            await db.commit()
        else:
            await db.rollback()
        return feed['items'], report


def return_prices(client, rows, *, rub, folder, stamp, price_table):
    documents = []
    # 1C cannot compare its unlimited-length Comment field in an OData filter.
    # Fetch only document headers, then match our deterministic marker locally.
    headers = client.rows(PRICE_DOC, {'$filter': 'DeletionMark eq false',
                                     '$select': 'Ref_Key,Number,Posted,Date,Комментарий'}) if rows else []
    for start in range(0, len(rows), 1000):
        batch = rows[start:start + 1000]
        digest = hashlib.sha256(json.dumps([price_table, batch], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]
        comment = 'PARTS sync ' + digest
        existing = [d for d in headers if d.get('Комментарий') == comment]
        if len(existing) > 1:
            raise ValueError('Duplicate owned 1C price documents; review required')
        if existing and existing[0].get('Posted'):
            # The same values may have been overwritten by a later document.
            # Reusing the historical posted document cannot restore SliceLast.
            revisions = [d for d in headers if str(d.get('Комментарий', '')).startswith(comment + ' revision ')]
            drafts = [d for d in revisions if not d.get('Posted')]
            if len(drafts) > 1:
                raise ValueError('Several pending price repair documents')
            comment += ' revision ' + str(len(revisions) + 1)
            existing = drafts
        document = existing[0] if existing else client.write(PRICE_DOC, price_document(batch, comment=comment, price_table=price_table))
        key = document['Ref_Key']
        save_private(folder / f'price-document-{key}.json', {'id': key, 'comment': comment, 'rows': batch})
        resource = f"{PRICE_DOC}(guid'{key}')"
        if not document.get('Posted'):
            client.write(resource + '/Post(PostingModeOperational=false)')
        verified = client.get(resource, {'$select': 'Ref_Key,Number,Posted,Date,Комментарий'})
        if not verified.get('Posted'):
            raise ValueError('1C did not post its price document')
        actual = client.current_prices()
        unresolved = []
        for row in batch:
            got = actual.get((row['Номенклатура_Key'], row['ВидЦены_Key']))
            if (not got or Decimal(str(got['Цена'])) != Decimal(str(row['Цена']))
                    or got.get('Валюта_Key') != rub):
                unresolved.append(row['Номенклатура_Key'])
        if unresolved:
            raise ValueError(f'Price document {verified.get("Number")} is posted but {len(unresolved)} register prices differ; check price table {price_table}')
        documents.append({'id': key, 'number': verified.get('Number'), 'rows': len(batch)})
        print('1C price document verified', verified.get('Number'), 'rows', len(batch), flush=True)
    return documents


async def current_site_price_items():
    """Only read saved site prices; never recalculate or edit products."""
    async with AsyncSessionLocal() as db:
        result = await onec_exchange.price_feed(db)
        return result['items']


def sync_saved_prices_only(client, *, apply, folder, stamp, price_table='Товары2_5'):
    """Preview or send saved retail/OPT/SuperOPT values to 1C.

    Unlike the full sync, this mode does not fetch receipts, update costs,
    invoke Moba, or mutate the site's catalogue, stocks, or orders.
    """
    items = asyncio.run(current_site_price_items())
    if not items:
        raise ValueError('На сайте нет товаров с готовыми ценами; отправка отменена')
    missing_ids = [item['sku'] for item in items if not item.get('id')]
    if missing_ids:
        raise ValueError(f'{len(missing_ids)} товаров без Ид 1С, например {missing_ids[:3]}; отправка отменена')
    currencies = client.rows('Catalog_Валюты', {'$select': 'Ref_Key,Code'})
    rubs = [r['Ref_Key'] for r in currencies if str(r.get('Code')) == '643']
    if len(rubs) != 1:
        raise ValueError('В 1С не найден однозначный идентификатор рубля (код 643)')
    rub = rubs[0]
    from collections import defaultdict
    types = defaultdict(list)
    for t in client.price_types():
        types[t['Description']].append(t)
    type_ids = {}
    for name, tier in TIERS.items():
        matches = types[name]
        if len(matches) != 1:
            raise ValueError(f'В 1С должен быть ровно один вид цен «{name}»; найдено {len(matches)}')
        if matches[0].get('ВалютаЦены_Key') != rub:
            raise ValueError(f'Вид цен «{name}» не использует рубли; отправка отменена')
        if matches[0].get('СпособЗаданияЦены') != 'Вручную':
            raise ValueError(f'Вид цен «{name}» не настроен на ручную установку; отправка отменена')
        type_ids[tier] = matches[0]['Ref_Key']
    current = client.current_prices()
    rows = changed_price_rows(items, type_ids, current, rub)
    report = dict(mode='prices-only', at=datetime.now(timezone.utc).isoformat(),
                  applied=False, verified=False, site_products=len(items),
                  changed_price_rows=len(rows), price_types=type_ids)
    save_private(folder / f'price-only-plan-{stamp}.json', {'summary': report, 'rows': rows})
    if apply:
        if rows:
            save_private(folder / f'before-1c-prices-only-{stamp}.json', list(current.values()))
        report['documents'] = return_prices(client, rows, rub=rub, folder=folder,
                                            stamp=stamp, price_table=price_table)
        report['applied'] = True
        report['verified'] = True
    save_private(folder / 'latest-prices-only-result.json', report)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return report


def apply_allowed(requested, preview_switch):
    """Only an explicit zero disables an existing preview switch."""
    return bool(requested and (not preview_switch.is_file()
                               or preview_switch.read_text(encoding='utf-8').strip() == '0'))


def load_moba_snapshot(path):
    """Return only a complete recent snapshot; absence must not block 1C inventory."""
    try:
        snapshot = json.loads(Path(path).read_text(encoding='utf-8'))
        age = datetime.now(timezone.utc) - datetime.fromisoformat(snapshot['fetched_at'])
        if (snapshot.get('complete') and not snapshot.get('errors')
                and snapshot.get('products') and timedelta(0) <= age < timedelta(hours=24)):
            return snapshot
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def protected_inventory_rows(snapshot, plan):
    """Every business field of a quarantined product must remain unchanged."""
    return {
        table: {key: row for key, row in snapshot[table].items() if predicate(row)}
        for table, predicate in (
            (Product.__tablename__, lambda row: row['id'] in plan.excluded_product_ids),
            (Stock.__tablename__, lambda row: row['product_id'] in plan.excluded_product_ids),
            (MobaPrice.__tablename__, lambda row: row['sku'] in plan.excluded_skus),
            (ProductPriceEvidence.__tablename__, lambda row: row['sku'] in plan.excluded_skus),
        )
    }


def assert_inventory_prices_preserved(before, after):
    # Inventory-only may rename a supplier row, but may not update its source,
    # prices, lock, or verification timestamps. New rows only seed saved prices.
    for table in (Product.__tablename__, MobaPrice.__tablename__, ProductPriceEvidence.__tablename__):
        for key, row in before[table].items():
            fields = ([name for name in row if name.startswith('price_') or name == 'prices_locked']
                      if table == Product.__tablename__ else
                      [name for name in row if name != 'name'])
            if key not in after[table] or any(row[name] != after[table][key][name] for name in fields):
                raise ValueError('Inventory-only import changed selling prices or supplier evidence; rolled back')


async def update_inventory_without_pricing(source, *, apply):
    """Publish 1C catalogue/cost/stock without running any selling-price calculation."""
    async with AsyncSessionLocal() as db:
        name_file = Path(settings.ONEC_CATALOG_MAP)
        names = json.loads(name_file.read_text(encoding='utf-8')) if name_file.is_file() else {}
        before_products = list((await db.execute(select(Product).order_by(Product.id).with_for_update())).scalars())
        await db.execute(select(MobaPrice).order_by(MobaPrice.id).with_for_update())
        await db.execute(select(ProductPriceEvidence).order_by(ProductPriceEvidence.sku).with_for_update())
        linked_before = sum(bool(p.onec_id) for p in before_products)
        xml = commerce_xml(source, names)
        plan = await plan_catalog(db, xml, products=before_products)
        quarantine = plan.report()
        limit = getattr(settings, 'ONEC_IDENTITY_QUARANTINE_LIMIT', 5)
        if quarantine['count'] > limit:
            raise ValueError(f"1C identity conflicts exceed quarantine limit ({quarantine['count']} > {limit}); nothing changed")
        # Serialize protected stock with checkout before comparing snapshots;
        # another order must not look like an importer mutation.
        await db.execute(select(Stock).where(Stock.product_id.in_(plan.excluded_product_ids))
                         .order_by(Stock.id).with_for_update())
        before_business = await business_snapshot(db)
        imported = await onec_exchange.import_catalog(db, xml, plan=plan)
        if not linked_before and len(before_products) > 100 and imported.created > 50:
            raise ValueError('Initial 1C mapping would create too many duplicate products; review required')
        products = {p.onec_id: p for p in (await db.execute(select(Product))).scalars()
                    if p.onec_id and p.onec_id not in plan.excluded_onec_ids
                    and p.id not in plan.excluded_product_ids}
        costs, _ = purchase_costs(source['receipts'], source['rub'])
        costs = add_purchase_price_overrides(costs, source.get('purchase_prices', []), source['rub'])
        report = dict(created=imported.created, linked_or_updated=imported.updated,
                      quarantine=quarantine, quarantined_catalog_nodes=len(imported.quarantined),
                      **sync_purchase_costs(products, source['catalog'], costs))
        if settings.ONEC_IMPORT_STOCKS:
            report.update(await apply_stock_snapshot(db, source['stock'],
                excluded_onec_ids=plan.excluded_onec_ids, excluded_product_ids=plan.excluded_product_ids))
        await db.flush()
        after_business = await business_snapshot(db)
        assert_inventory_prices_preserved(before_business, after_business)
        if protected_inventory_rows(before_business, plan) != protected_inventory_rows(after_business, plan):
            raise ValueError('Quarantined products changed during inventory import; rolled back')
        report['selling_prices_preserved'] = True
        report['quarantined_products_preserved'] = True
        if apply:
            changes = backup_changes(before_business, after_business)
            if changes:
                stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
                save_private(Path('var/onec-sync') / f'before-inventory-{stamp}.json', dict(format=2, changes=changes))
            await db.commit()
        else:
            await db.rollback()
        return report


def inventory_result(inventory, *, apply):
    count = inventory.get('quarantine', {}).get('count', 0)
    if count:
        message = (f'Частичный обмен с 1С: конфликтов идентификаторов {count}; спорные товары сохранены без изменений. '
                   + ('Остальные товары обновлены.' if apply else 'Проверка остальных товаров завершена без записи.')
                   + ' Все продажные цены сохранены, парсер Moba отключён.')
    else:
        message = ('Номенклатура, закупки и остатки синхронизированы с 1С; все продажные цены сохранены, парсер Moba отключён.'
                   if apply else 'Проверка 1С завершена без записи; парсер Moba отключён.')
    return dict(status='partial' if count else 'ok', mode='inventory-only',
                applied=apply, verified=False, inventory_applied=apply,
                inventory=inventory, prices_updated=False, message=message,
                at=datetime.now(timezone.utc).isoformat())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--cached-source', action='store_true')
    parser.add_argument('--prices-only', action='store_true', help='Export current site selling prices to 1C without touching site data; preview by default')
    parser.add_argument('--reset-test-site', action='store_true', help='Delete site test goods, stock, carts and order history inside the import transaction; requires --apply')
    parser.add_argument('--price-table', choices=['Товары', 'Товары2_5'], default='Товары2_5')
    args = parser.parse_args()
    # Operations can keep the scheduled job in preview while inspecting the
    # current 1C state. The marker lives on persistent storage across rebuilds.
    preview_switch = Path('var/onec-sync/preview_only')
    if args.apply and not apply_allowed(args.apply, preview_switch):
        print('1C preview_only active: running without writes', flush=True)
        args.apply = False
    if args.prices_only and args.apply:
        parser.error('Запись продажных цен требует подтверждённого пакета в центре цен')
    if args.prices_only and (args.cached_source or args.reset_test_site):
        parser.error('--prices-only cannot be combined with --cached-source or --reset-test-site')
    if args.reset_test_site and (not args.apply or args.cached_source):
        parser.error('--reset-test-site requires --apply and a live 1C snapshot')
    folder = Path('var/onec-sync'); folder.mkdir(parents=True, exist_ok=True)
    lock = (folder / 'sync.lock').open('a')
    try:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        print('1C sync is already running')
        raise SystemExit(75)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    if args.apply and (getattr(settings, 'MOBA_AUTO_PRICING_ENABLED', False) and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False)):
        from app.services.onec_lock import assert_publications_reconciled
        assert_publications_reconciled(folder)
    if args.prices_only:
        try:
            client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN,
                                settings.ONEC_ODATA_PASSWORD)
            try:
                sync_saved_prices_only(client, apply=args.apply, folder=folder, stamp=stamp,
                                       price_table=args.price_table)
            finally:
                client.close()
        finally:
            lock.close()
        return
    state_file = folder / 'state.json'
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    # Explicit operational choice: do not even read an old supplier snapshot
    # when inventory-only synchronization is enabled.
    moba = (load_moba_snapshot(settings.MOBA_SNAPSHOT_PATH)
            if (getattr(settings, 'MOBA_AUTO_PRICING_ENABLED', False) and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False)) else None)
    client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
    try:
        if args.cached_source:
            source = {name: json.loads((Path('var/onec-api') / f'{name}.json').read_text())['value']
                      for name in ['catalog', 'receipts', 'barcodes']}
            currencies = json.loads(Path('var/onec-api/currencies.json').read_text())['value']
            rub = [c['Ref_Key'] for c in currencies if c.get('Code') == '643']
            if len(rub) != 1:
                raise ValueError('Cached RUB currency is ambiguous')
            source['rub'] = rub[0]
        else:
            source = client.snapshot()
            save_private(folder / 'latest-source.json', source)
        automatic = (getattr(settings, 'MOBA_AUTO_PRICING_ENABLED', False) and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False))
        if moba is None and not automatic:
            if args.cached_source:
                raise ValueError('Обновление остатков требует актуального подключения к 1С')
            inventory = asyncio.run(update_inventory_without_pricing(source, apply=args.apply))
            report = inventory_result(inventory, apply=args.apply)
            save_private(folder / 'latest-result.json', report)
            print(json.dumps(report, ensure_ascii=False), flush=True)
            if report['status'] == 'partial':
                raise SystemExit(2)
            return
        catalog_source = {key:value for key,value in source.items() if key != 'stock'}
        fingerprint = hashlib.sha256(json.dumps([catalog_source, (moba or {}).get('fetched_at'), settings.ONEC_SOURCE_ONLY, RULE], sort_keys=True).encode()).hexdigest()
        print('1C source fetched', len(source['catalog']), 'products,', len(source['receipts']), 'receipts', flush=True)
        # Plan in a rolled-back transaction. Never publish unverified selling
        # prices before their price documents have been read back from 1C.
        if args.reset_test_site:
            raise ValueError('Удаление каталога отключено: на сайте уже есть рабочие данные')
        items, report = asyncio.run(prepare(source, moba, apply=False, folder=folder, stamp=stamp,
                                           source_changed=True, prices_only=True))
        if args.reset_test_site:
            from app.services.cart import redis_client
            for key in redis_client.scan_iter('cart:*'):
                redis_client.delete(key)
        from app.services.excel_price_publication import selling_type_ids
        type_ids = selling_type_ids(client.price_types(), source['rub'])
        current = client.current_prices()
        # An unknown cost cannot validate an existing SuperOPT in 1C.
        super_type = type_ids['super_wholesale']
        stale_super = [r['sku'] for r in items if r.get('super_wholesale') is None
                       and current.get((r['id'], super_type), {}).get('Цена') not in (None, 0)]
        if stale_super:
            items, report = asyncio.run(prepare(source, moba, apply=False, folder=folder, stamp=stamp,
                                               source_changed=True, prices_only=True, excluded_skus=set(stale_super)))
            report['superopt_requires_reconciliation'] = stale_super
        rows = changed_price_rows(items, type_ids, current, source['rub'])
        report.update(applied=args.apply, changed_price_rows=len(rows), price_types=type_ids)
        report['status'] = 'partial' if report.get('price_warnings') else 'ok'
        report['message'] = (f"Продажные цены подготовлены для {len(items)} товаров. "
                             f"Строк с предупреждениями или отсутствующим источником {len(report.get('price_warnings', []))}.")
        save_private(folder / f'plan-{stamp}.json', {'summary': report, 'rows': rows})
        if args.apply and not rows and not report.get('site_changes_present', True):
            report.update(verified=True, site_published=True, site_write=False, documents=[])
        elif args.apply:
            asyncio.run(save_site_backup(folder, stamp))
            save_private(folder / f'before-1c-prices-{stamp}.json', list(current.values()))
            journal = folder / f'publication-{stamp}.json'
            intent = dict(state='prepared', items=items, types=type_ids, rub=source['rub'], before=list(current.values()), rows=rows)
            save_private(journal, intent)
            try:
                report['documents'] = return_prices(client, rows, rub=source['rub'], folder=folder,
                                                    stamp=stamp, price_table=args.price_table)
                if changed_price_rows(items, type_ids, client.current_prices(), source['rub']):
                    raise ValueError('Итоговая сверка всех цен 1С не пройдена')
                # Receipts can change independently of the site lock.
                fresh = client.snapshot()
                from app.services.excel_price_publication import catalogue_export_costs
                before_costs, _ = catalogue_export_costs(source)
                after_costs, _ = catalogue_export_costs(fresh)
                relevant = {item['id'] for item in items}
                before_values = {key:value['cost'] for key,value in before_costs.items() if key in relevant}
                after_values = {key:value['cost'] for key,value in after_costs.items() if key in relevant}
                if before_values != after_values:
                    raise ValueError('Закупки изменились во время публикации, требуется новый расчёт')
                save_private(journal, dict(intent, state='onec_verified', documents=report['documents']))
                report['verified'] = True
                _, publication = asyncio.run(prepare(fresh, moba, apply=True, folder=folder,
                                                    stamp=stamp, source_changed=True, verified_items=items, prices_only=True,
                                                    excluded_skus=set(stale_super)))
                report['publication'] = publication
                report['site_published'] = True
                report['site_write'] = True
                save_private(journal, dict(intent, state='complete', documents=report['documents']))
                save_private(state_file, {'fingerprint': fingerprint, 'completed_at': datetime.now(timezone.utc).isoformat(), 'summary': report})
            except BaseException:
                save_private(journal, dict(intent, state='review_required', documents=report.get('documents', [])))
                save_private(folder / 'latest-result.json', dict(report, status='review_required', site_published=None))
                raise
        save_private(folder / 'latest-result.json', report)
        print(json.dumps(report, ensure_ascii=False, default=str), flush=True)
        if report['status'] == 'partial':
            raise SystemExit(2)
    finally:
        client.close()
        lock.close()


if __name__ == '__main__':
    main()
