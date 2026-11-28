"""Verified supplier identities with staged prices independent of Moba and 1C."""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from openpyxl import load_workbook
from sqlalchemy import select
from app.config import settings
from app.models import Category, MobaPrice, Product
from app.services import service_original

MANIFEST = Path(__file__).resolve().parents[2] / 'deploy/service_original_verified.json'
FEED = 'https://sota78.ru/price/price.xlsx'
MOSCOW = ZoneInfo('Europe/Moscow')


def norm(value):
    return ' '.join(value.casefold().split())


def read_feed(data, today):
    book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        lines = iter(book.active.values)
        stamp = datetime.strptime(next(lines)[0], 'Прайс актуален на %d.%m.%Y').replace(tzinfo=MOSCOW)
        if not today - timedelta(days=1) <= stamp.date() <= today:
            raise ValueError('Проверьте дату прайса Sota')
        if list(next(lines)) != ['Наименование товара', 'Количество', 'Розница, руб.', 'Опт, руб.']:
            raise ValueError('Изменились колонки прайса Sota')
        result = defaultdict(list)
        for name, count, retail, opt in lines:
            if not name or retail is None or opt is None:
                continue
            try:
                pair = [Decimal(str(v)) for v in (retail, opt)]
                if any(not d.is_finite() or d <= 0 or d > 99999999 or d != d.quantize(Decimal('.01')) for d in pair):
                    continue
            except (ValueError, InvalidOperation):
                continue
            stock = str(count or '').strip().lower()
            available = stock == 'много' or (stock.isdigit() and int(stock) > 0)
            result[norm(name)].append((pair, available))
        if not result:
            raise ValueError('Прайс Sota пуст')
        return stamp, result
    finally:
        book.close()


async def fetch_feed():
    async with httpx.AsyncClient(timeout=25) as client:
        async with client.stream('GET', FEED) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > 10_000_000:
                    raise ValueError('Прайс превышает допустимый размер')
    return bytes(data)


async def prepare(db, data, *, delivery='3–4 дня', lock=False):
    stamp, prices = read_feed(data, datetime.now(MOSCOW).date())
    verified = json.loads(MANIFEST.read_text())
    query = select(Product).order_by(Product.id)
    if lock:
        query = query.with_for_update()
    products = (await db.execute(query)).scalars().all()
    by_sku = {p.sku:p for p in products}
    by_guid = {p.onec_id:p for p in products if p.onec_id}
    by_name = defaultdict(list)
    for p in products:
        by_name[norm(p.name)].append(p)
    query = select(MobaPrice).where(MobaPrice.sku.in_([x['sku'] for x in verified])).order_by(MobaPrice.id)
    listings = {m.sku:m for m in (await db.execute(query.with_for_update() if lock else query)).scalars()}
    changes = []
    for row in verified:
        sku = row['sku']
        mp = listings.get(sku)
        p = by_sku.get(sku)
        hits = prices.get(norm(row['name']), [])
        old = [str(mp.sp_retail) if mp.sp_retail is not None else None,
               str(mp.sp_wholesale) if mp.sp_wholesale is not None else None, mp.sp_delivery] if mp and mp.sp_source else None
        issue = ''
        blocked_prices = False
        if row['guid'] and (p is None or by_guid.get(row['guid']) is not p):
            issue = 'Нужна сверка GUID и артикула'
        elif not row['guid'] and (settings.ONEC_SOURCE_ONLY or (p and (p.onec_id or not mp or mp.sp_source != row['url'])) or (not p and by_name[norm(row['name'])])):
            issue = 'Нужна привязка номенклатуры 1С'
        elif p and (not p.is_active or p.prices_locked):
            issue = 'Карточка скрыта или цены заблокированы'
            blocked_prices = True
        elif mp and mp.sp_source and mp.sp_source != row['url']:
            issue = 'Изменился источник предложения'
        elif not p and mp:
            issue = 'Артикул уже занят'
        status = 'проверить' if issue else 'обновить' if p else 'создать'
        new = None
        if not issue and len(hits) == 1:
            (retail, opt), available = hits[0]
            if p and p.purchase_price and p.purchase_price > opt:
                status, issue = 'проверить', 'Опт поставщика ниже закупки ПАРТС'
                blocked_prices = True
            else:
                new = [format(retail,'.2f'), format(opt,'.2f'), delivery if available and not (mp and mp.sp_preorder_paused) else None]
                if old == new and mp.sp_image == row.get('image') and mp.sp_checked_at and mp.sp_checked_at.astimezone(MOSCOW).date() == stamp.date():
                    status = 'без изменений'
        elif not issue:
            if old and any(old):
                new = [None, None, None]
                status, issue = 'снять предложение', 'Нет однозначной строки в свежем прайсе'
            else:
                status, issue = 'проверить', 'Отсутствует однозначная строка текущего прайса'
        if blocked_prices and old and any(old) and mp.sp_source == row['url']:
            # Withdraw only our supplier overlay; native locked prices remain authoritative.
            status, new = 'снять предложение', [None, None, None]
        changes.append(dict(sku=sku,name=row['name'],row=row,old=old,new=new,status=status,issue=issue,paused=bool(mp and mp.sp_preorder_paused),
                            date=stamp.isoformat()))
    digest = sha256(json.dumps(changes, ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return changes, digest


async def apply(db, changes):
    from app.models.product import SupplierEvent
    from app.services import catalog_tree
    for change in changes:
        if change['status'] not in ('создать','обновить','снять предложение'):
            continue
        row = change['row']
        sku = row['sku']
        mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == sku))).scalar_one_or_none()
        if change['status'] == 'создать':
            key = service_original.part_key(row['name'])
            if not key:
                raise ValueError('Не подтверждена категория SP')
            slug = 'sp-supplier-' + key
            cat = (await db.execute(select(Category).where(Category.slug == slug))).scalar_one_or_none()
            if cat is None:
                cat = Category(name=dict(service_original.PARTS)[key], slug=slug)
                db.add(cat)
                await db.flush()
            db.add(Product(sku=sku, slug=sku.lower(), name=row['name'], category_id=cat.id,
                           brand=row['brand'], model=row['model'], is_active=1))
        if mp is None:
            mp = MobaPrice(sku=sku, name=row['name'], price=0)
            db.add(mp)
        retail, opt, delivery = change['new']
        mp.sp_source = row['url']
        mp.sp_retail = Decimal(retail) if retail is not None else None
        mp.sp_wholesale = Decimal(opt) if opt is not None else None
        mp.sp_delivery = delivery
        mp.sp_image = row.get('image')
        mp.sp_checked_at = datetime.fromisoformat(change['date'])
        db.add(SupplierEvent(sku=sku, detail={k:change[k] for k in ('old','new','status','date')}))
    await db.flush()
    catalog_tree.invalidate()
