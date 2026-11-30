"""One-time owner-approved reductions, preserving locks and all accounting data."""
import argparse
import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select, func
from app.database import AsyncSessionLocal
from app.models import Product, MobaPrice, Stock, City
from app.services.brand_names import public_name

MANIFEST = Path(__file__).resolve().parents[1] / 'deploy/owner_locked_price_reductions_20261130.json'
APPROVAL = 'owner-3172cfd290ba-20261129'
BATCHES = {
    'locked': (MANIFEST, APPROVAL, 43, 'owner-locked-prices-3172cfd290ba'),
    'kelai-fhd': (MANIFEST.with_name('owner_kelai_fhd_reductions_20261130.json'),
                  'owner-kelai-fhd-20261130', 10, 'owner-kelai-fhd-prices-20261130'),
}
LOCKS = ('prices_locked', 'wholesale_locked', 'retail_locked')


def money(value):
    return Decimal(str(value)) if value is not None else None


def decide(product, row, *, now, expires):
    if (product.sku != row['sku'] or product.onec_id != row['id']
            or public_name(product.name) != row['name'] or not product.is_active):
        raise ValueError('identity_changed')
    if not product.name.startswith(('Аккумулятор', 'Дисплей')) or '(SP)' in product.name.upper():
        raise ValueError('outside_approved_spare_parts')
    effective_locks = {'prices_locked': bool(product.prices_locked)}
    for field in ('wholesale_locked', 'retail_locked'):
        value = getattr(product, field)
        effective_locks[field] = bool(product.prices_locked if value is None else value)
    if any(effective_locks[field] != row['before'][field] for field in LOCKS):
        raise ValueError('locks_changed')
    current = (money(product.price_opt), money(product.price_base))
    old = (money(row['before']['wholesale']), money(row['before']['retail']))
    target = (money(row['target']['wholesale']), money(row['target']['retail']))
    if any(value is None or value <= 0 or value % 10 for value in target) or target[1] < target[0]:
        raise ValueError('invalid_target')
    if any(new > before for new, before in zip(target, old)):
        raise ValueError('price_increase_forbidden')
    if current == target:
        return 'already'
    if current != old:
        raise ValueError('manual_price_changed_since_approval')
    if now > expires:
        raise ValueError('quote_expired')
    return 'update'


def set_selling_prices(product, mp, row):
    """Only public selling fields; deliberately preserve costs, SuperOPT and locks."""
    opt, retail = money(row['target']['wholesale']), money(row['target']['retail'])
    product.price_opt = mp.our_opt = mp.override_opt = opt
    product.price_base = product.price_card = mp.our_base = mp.our_card = mp.override_base = retail
    mp.price_source = 'manual'


def native_prices_allowed(row, prices, types):
    for tier in ('wholesale', 'retail'):
        value = money(prices.get((row['id'], types[tier]), {}).get('Цена'))
        if value not in (money(row['before'][tier]), money(row['target'][tier])):
            return False
    private = money(prices.get((row['id'], types['super_wholesale']), {}).get('Цена'))
    expected = money(row.get('_private_super'))
    return private == expected or expected is None and private in (None, Decimal(0))


def check_native(rows):
    from app.config import settings
    from app.services.onec_odata import OneCClient
    from app.services.excel_price_publication import selling_type_ids
    client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
    try:
        currencies = client.rows('Catalog_Валюты', {'$select': 'Ref_Key,Code'})
        rubs = [r['Ref_Key'] for r in currencies if str(r['Code']) == '643']
        if len(rubs) != 1:
            raise ValueError('ambiguous_currency')
        types = selling_type_ids(client.price_types(), rubs[0])
        prices = client.current_prices()
        goods = {r['Ref_Key']: r for r in client.rows('Catalog_Номенклатура', {
            '$filter': 'IsFolder eq false and DeletionMark eq false', '$orderby': 'Ref_Key',
            '$select': 'Ref_Key,Description'})}
        safe, skipped = [], []
        for row in rows:
            card = goods.get(row['id'])
            if not card or card['Description'] not in (row['name'], row['accounting_name']):
                skipped.append(dict(sku=row['sku'], reason='native_identity_changed'))
                continue
            if not native_prices_allowed(row, prices, types):
                skipped.append(dict(sku=row['sku'], reason='native_price_changed_since_approval'))
            else:
                safe.append(row)
        return safe, skipped
    finally:
        client.close()


async def run(*, apply=False, batch_name="locked"):
    from app.config import settings
    from run_onec_sync import save_private
    from app.services.price_publication import verified_publication
    from app.services import catalog_tree
    manifest, approval, count, result_prefix = BATCHES[batch_name]
    batch = json.loads(manifest.read_text(encoding='utf-8'))
    rows = batch['items']
    if (batch['approval'] != approval or len(rows) != count
            or len({r['sku'] for r in rows}) != count or len({r['id'] for r in rows}) != count):
        raise ValueError('unapproved_manifest')
    folder = Path('var/onec-sync')
    marker = folder / f'{result_prefix}.done.json'
    if marker.exists():
        return dict(state='already_completed')
    if not settings.ONEC_SOURCE_ONLY:
        raise ValueError('native_verified_publication_required')
    expires = datetime.fromisoformat(batch['expires_at'])
    result = dict(approval=approval, updated=[], already=[], skipped=[], applied=apply)
    async with AsyncSessionLocal() as db:
        products = {p.sku: p for p in (await db.execute(select(Product)
            .where(Product.sku.in_([r['sku'] for r in rows])).order_by(Product.id).with_for_update())).scalars()}
        mps = {p.sku: p for p in (await db.execute(select(MobaPrice)
            .where(MobaPrice.sku.in_(products)).order_by(MobaPrice.id).with_for_update())).scalars()}
        available = dict((await db.execute(select(Stock.product_id, func.sum(Stock.quantity)).join(City, City.id == Stock.city_id)
            .where(City.onec_warehouse_id == '619dea60-d6c2-11f1-a2af-00155d01c829')
            .where(Stock.product_id.in_([p.id for p in products.values()]))
            .group_by(Stock.product_id))).all())
        candidates = []
        for row in rows:
            product, mp = products.get(row['sku']), mps.get(row['sku'])
            try:
                if product is None or mp is None:
                    raise ValueError('missing_existing_product_or_price')
                mode = decide(product, row, now=datetime.now(timezone.utc), expires=expires)
                if mode == 'already':
                    result['already'].append(row['sku'])
                    continue
                if available.get(product.id, 0) <= 0:
                    raise ValueError('no_available_stock')
                candidates.append({**row, '_private_super': str(product.price_super_opt)
                                   if product.price_super_opt is not None else None})
            except ValueError as exc:
                result['skipped'].append(dict(sku=row['sku'], reason=str(exc)))
        candidates, rejected = await asyncio.to_thread(check_native, candidates) if candidates else ([], [])
        result['skipped'].extend(rejected)
        result['updated'] = [r['sku'] for r in candidates]
        save_private(folder / f'{result_prefix}.preview.json', result)
        if not apply:
            await db.rollback()
            return result
        if datetime.now(timezone.utc) > expires and candidates:
            raise ValueError('quote_expired')
        for row in candidates:
            set_selling_prices(products[row['sku']], mps[row['sku']], row)
        if candidates:
            async with verified_publication(db, result['updated'], purchase_skus=set()):
                await db.commit()
            catalog_tree.invalidate()
        else:
            await db.rollback()
        result['state'] = 'partial' if result['skipped'] else 'complete'
        if not result['skipped']:
            save_private(marker, result)
        save_private(folder / f'{result_prefix}.result.json', result)
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--batch', choices=tuple(BATCHES), default='locked')
    args = parser.parse_args()
    try:
        outcome = asyncio.run(run(apply=args.apply, batch_name=args.batch))
    except Exception as exc:
        from run_onec_sync import save_private
        save_private(Path('var/onec-sync') / f'{BATCHES[args.batch][3]}.result.json',
                     dict(state='error', error=type(exc).__name__,
                          detail=str(exc)[:300] if isinstance(exc, ValueError) else '',
                          checked_at=datetime.now(timezone.utc).isoformat()))
        raise
    print(json.dumps(outcome, ensure_ascii=False))
