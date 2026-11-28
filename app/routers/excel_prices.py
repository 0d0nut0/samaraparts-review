"""Admin-only XLSX preview → confirmation → separately enabled verified publication."""
import asyncio
import hashlib
import logging
import json
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from secrets import token_urlsafe, compare_digest
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, RedirectResponse
from sqlalchemy import select, or_, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import Product, MobaPrice, PriceImportBatch, ProductPriceEvidence, User
from app.routers.admin import require, render
from app.services import excel_prices as excel, catalog_tree
from app.services.onec_lock import sync_lock
from app.services.price_center import protected_manual

router = APIRouter(prefix='/admin/excel-prices', tags=['admin'])
LOG = logging.getLogger(__name__)


def utcnow():
    return datetime.now(timezone.utc)


def csrf(request):
    if not request.session.get('excel_prices_csrf'):
        request.session['excel_prices_csrf'] = token_urlsafe(32)
    return request.session['excel_prices_csrf']


def check_csrf(request, value):
    if not value or not compare_digest(str(value).encode(), str(request.session.get('excel_prices_csrf') or '').encode()):
        raise HTTPException(403, 'Откройте центр управления ценами заново')


async def product_state(db, rows, *, lock=False):
    skus = [r['sku'] for r in rows if isinstance(r.get('sku'), str)]
    pq = select(Product).where(Product.sku.in_(skus)).order_by(Product.sku)
    mq = select(MobaPrice).where(MobaPrice.sku.in_(skus)).order_by(MobaPrice.sku)
    if lock:
        pq = pq.with_for_update().execution_options(populate_existing=True)
        mq = mq.with_for_update().execution_options(populate_existing=True)
    products = {p.sku: p for p in (await db.execute(pq)).scalars()}
    mps = {p.sku: p for p in (await db.execute(mq)).scalars()}
    return products, mps


async def validate_state(db, entries, params, *, lock=False, allow_live_cost=False):
    await check_supplier_entries(entries)
    products, mps = await product_state(db, entries, lock=lock)
    rows = excel.validate(entries, products, params, max_age_hours=settings.EXCEL_MOBA_MAX_AGE_HOURS, allow_live_cost=allow_live_cost)
    # A barcode or supplier article already approved for a different SKU is ambiguous.
    codes = [str(r.get('barcode')) for r in entries if r.get('barcode')]
    articles = [str(r.get('moba_sku')) for r in entries if r.get('moba_sku') and excel.mode(r) == 'Moba']
    skus, by_sku = list(products), {}
    for offset in range(0, max(len(codes), len(articles), len(skus)), 2000):
        q = select(ProductPriceEvidence).where(or_(ProductPriceEvidence.barcode.in_(codes[offset:offset+2000]),
                        ProductPriceEvidence.moba_sku.in_(articles[offset:offset+2000]),
                        ProductPriceEvidence.sku.in_(skus[offset:offset+2000]))).execution_options(populate_existing=True)
        by_sku.update({e.sku: e for e in (await db.execute(q)).scalars()})
    known = list(by_sku.values())
    by_barcode, by_article = {e.barcode: e.sku for e in known}, {e.moba_sku: e.sku for e in known if e.moba_sku}
    for row in rows:
        p = products.get(row.get('sku'))
        if p and excel.mode(row) == 'Moba':
            from app.services.price_matching import identity_conflicts
            conflicts = identity_conflicts(p.name, row.get('moba_name') or '')
            if conflicts:
                row['errors'].append('Конфликт признаков PARTS/Moba — ' + ', '.join(conflicts))
        old_policy = by_sku.get(row.get('sku'))
        row['protected_manual'] = bool(p and excel.mode(row) != 'Moba' and protected_manual(p, old_policy))
        if (by_barcode.get(row.get('barcode'), row.get('sku')) != row.get('sku')
                or (excel.mode(row) == 'Moba' and by_article.get(row.get('moba_sku'), row.get('sku')) != row.get('sku'))):
            row['errors'].append('Штрихкод/Moba артикул уже подтверждён для другого SKU')
    return rows, products, mps, excel.fingerprint(products, mps, known)


async def owned_batch(db, batch_id, admin, *, lock=False):
    q = select(PriceImportBatch).where(PriceImportBatch.id == batch_id).execution_options(populate_existing=True)
    if lock:
        q = q.with_for_update()
    batch = (await db.execute(q)).scalar_one_or_none()
    if batch is None or batch.owner_id != admin.id:
        raise HTTPException(404, 'Пакет не найден')
    return batch


def unexpired(batch):
    expires = batch.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= utcnow():
        raise ValueError('Предпросмотр старше 24 часов; загрузите файл заново')


def write_enabled():
    if not settings.EXCEL_PRICES_WRITE_ENABLED or not settings.ONEC_SOURCE_ONLY:
        raise ValueError('Запись центра цен выключена. Нужна отдельная проверка тестовой 1С и настроек')


async def guarded_thread(fn):
    task = asyncio.create_task(asyncio.to_thread(fn))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Do not release the exchange lock while a cancelled request still writes.
        try:
            await task
        finally:
            raise


@router.get('')
async def page(request: Request, q: str = '', mode: str = '', page: int = 1,
               db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    batches = list((await db.execute(select(PriceImportBatch).where(PriceImportBatch.owner_id == admin.id)
                   .order_by(PriceImportBatch.created_at.desc()).limit(20))).scalars())
    query = select(Product, ProductPriceEvidence).outerjoin(ProductPriceEvidence, Product.sku == ProductPriceEvidence.sku)
    q = q.strip()[:150]
    if q:
        query = query.where(or_(Product.sku.ilike('%' + q + '%'), Product.name.ilike('%' + q + '%'), ProductPriceEvidence.barcode == q))
    if mode in excel.MODE_LABELS:
        query = query.where(ProductPriceEvidence.pricing_mode == mode)
    elif mode == 'review':
        query = query.where(ProductPriceEvidence.sku.is_(None))
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    pages = max(1, (total + 49) // 50); page = max(1, min(page, pages))
    catalogue = (await db.execute(query.order_by(Product.id).offset((page-1)*50).limit(50))).all()
    protected = await db.scalar(select(func.count(Product.id)).where(Product.prices_locked.is_(True)))
    return render(request, 'admin_excel_prices.html', admin, csrf=csrf(request), batches=batches, protected_count=protected,
                  batch=None, write_enabled=settings.EXCEL_PRICES_WRITE_ENABLED, catalogue=catalogue,
                  mode_labels=excel.MODE_LABELS, q=q, mode_filter=mode, catalog_page=page, catalog_pages=pages, catalog_total=total)


async def check_supplier_entries(entries):
    from app.services.price_center import article_index, exact_supplier_price, load_supplier
    selected = [row for row in entries if row.get('selected') == excel.YES and excel.mode(row) == 'Moba']
    if not selected:
        return
    snapshot = None
    try:
        snapshot = await asyncio.to_thread(load_supplier, settings.MOBA_SNAPSHOT_PATH,
                                          max_age_hours=settings.EXCEL_MOBA_MAX_AGE_HOURS)
    except ValueError as exc:
        for row in selected:
            row.setdefault('refresh_errors', []).append(str(exc))
    if snapshot is None:
        return
    articles = article_index(snapshot)
    for row in selected:
        try:
            expected = exact_supplier_price(row, articles)
            if excel.money(row.get('moba_opt'), 'Зелёный ОПТ Moba') != expected:
                raise ValueError('ОПТ в строке отличается от discountPrice свежего снимка Moba')
            row['moba_at'] = snapshot['fetched_at']
        except (ValueError, TypeError) as exc:
            row.setdefault('refresh_errors', []).append(str(exc))


async def stage(db, entries, params, admin, raw, *, source='xlsx', summary=None):
    from app.services.price_center import prefer_moba_for_manual, load_supplier
    from app.services.price_policy import load_policies
    manual = [r for r in entries if excel.mode(r) == 'Ручная' and r.get('selected') == excel.YES]
    if manual:
        policies = load_policies()
        saved = (await db.execute(select(ProductPriceEvidence).where(ProductPriceEvidence.sku.in_([r['sku'] for r in manual])))).scalars()
        for proof in saved:
            policies[proof.sku] = {**policies.get(proof.sku, {}), **proof.evidence, 'moba_sku':proof.moba_sku}
        try:
            supplier = await asyncio.to_thread(load_supplier, settings.MOBA_SNAPSHOT_PATH)
        except ValueError:
            supplier = None
        entries = [prefer_moba_for_manual(row, policies.get(row['sku']), supplier) for row in entries]
    rows, products, mps, state_hash = await validate_state(db, entries, params, allow_live_cost=source in ('refresh','site_live'))
    batch = PriceImportBatch(id=str(uuid4()), owner_id=admin.id, state='preview',
        file_hash=hashlib.sha256(raw).hexdigest(), state_hash=state_hash,
        payload=dict(rows=entries, params=params, preview=rows, allow_locked=False, source=source, summary=summary),
        expires_at=utcnow() + timedelta(hours=24))
    db.add(batch); await db.commit()
    return batch.id


@router.get('/product/{product_id:int}')
async def editor(product_id: int, request: Request, read_onec: bool = False,
                 db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    p = await db.get(Product, product_id)
    if p is None:
        raise HTTPException(404, 'Товар не найден')
    policy = await db.get(ProductPriceEvidence, p.sku)
    row = dict(policy.evidence) if policy else {}
    if read_onec:
        from app.services.price_center import live_product_fields
        try:
            row.update(live_product_fields(p, await read_onec_source()))
        except Exception:
            LOG.exception('Product price source read failed')
            raise HTTPException(409, 'Не удалось полностью прочитать закупку и штрихкоды 1С; цены не изменены') from None
    return render(request, 'admin_price_center_product.html', admin, product=p, policy=policy, row=row,
                  mode_labels=excel.MODE_LABELS, csrf=csrf(request), live_source=read_onec,
                  cost_view=row.get('cost') if read_onec else p.purchase_price)


@router.post('/product/{product_id:int}/preview')
async def editor_preview(product_id: int, request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    import json
    from app.services.price_center import form_row
    form = await request.form(); check_csrf(request, form.get('csrf'))
    p = await db.get(Product, product_id)
    if p is None:
        raise HTTPException(404, 'Товар не найден')
    try:
        row = form_row(form, p)
        source = 'site'
        if form.get('read_onec') == 'ДА':
            from app.services.price_center import live_product_fields
            incoming = await read_onec_source()
            fields = live_product_fields(p, incoming)
            row.update(cost=fields['cost'], cost_source=fields['cost_source'])
            source = 'site_live'
            try:
                from app.services.excel_price_publication import verify_source
                verify_source(incoming, [row])
            except ValueError as exc:
                row['refresh_errors'] = [str(exc)]
        params = excel.row_params(row, dict(super_factor='0.9', retail_factor='1.2'))
        key = await stage(db, [row], params, admin, json.dumps([row, params], sort_keys=True).encode(), source=source)
        return RedirectResponse(f'/admin/excel-prices/{key}', 303)
    except ValueError as exc:
        await db.rollback(); raise HTTPException(422, str(exc)) from None


async def read_onec_source():
    from app.services.onec_odata import OneCClient
    from app.services.excel_price_publication import read_source
    def read():
        client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
        try:
            return read_source(client, settings.ONEC_PRICE_TYPE_PURCHASE)
        finally:
            client.close()
    return await asyncio.to_thread(read)


@router.post('/refresh-preview')
async def refresh(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    import json
    from app.services.price_center import refresh_rows, load_supplier
    form = await request.form(); check_csrf(request, form.get('csrf'))
    try:
        # Manual rows are counted and excluded before reading any supplier data.
        policies = list((await db.execute(select(ProductPriceEvidence).order_by(ProductPriceEvidence.sku))).scalars())
        active = [p for p in policies if p.pricing_mode in ('moba', 'purchase')]
        if not active:
            raise ValueError('Нет товаров с подтверждённым режимом Moba или По закупке. Ручные цены защищены')
        products = {p.sku: p for p in (await db.execute(select(Product).where(Product.sku.in_([e.sku for e in active])))).scalars()}
        source = await read_onec_source()
        supplier = None; supplier_error = None
        if any(e.pricing_mode == 'moba' for e in active):
            try:
                supplier = await asyncio.to_thread(load_supplier, settings.MOBA_SNAPSHOT_PATH, max_age_hours=settings.EXCEL_MOBA_MAX_AGE_HOURS)
            except ValueError as exc:
                supplier_error = str(exc)
        rows, skipped = refresh_rows(policies, products, source, supplier)
        if not rows:
            raise ValueError('Нет активных товаров для обновления')
        for row in rows:
            row['reviewer'] = admin.display_name
            if supplier_error and excel.mode(row) == 'Moba':
                row['refresh_errors'].append(supplier_error)
        params = dict(super_factor='0.9', retail_factor='1.2')
        key = await stage(db, rows, params, admin, json.dumps(rows, sort_keys=True).encode(), source='refresh',
                          summary=dict(manual_skipped=skipped, proposed=len(rows)))
        return RedirectResponse(f'/admin/excel-prices/{key}', 303)
    except ValueError as exc:
        await db.rollback(); raise HTTPException(409, str(exc)) from None
    except Exception:
        await db.rollback(); LOG.exception('Price center read-only refresh failed')
        raise HTTPException(409, 'Не удалось прочитать источники целиком. Цены не изменены; проверьте журнал') from None


@router.get('/catalog.{extension}')
async def download(extension: str, read_onec: bool = False, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    if extension not in ('xlsx', 'csv'):
        raise HTTPException(404)
    products = list((await db.execute(select(Product).order_by(Product.id))).scalars())
    if len(products) > excel.MAX_ROWS:
        raise HTTPException(409, 'Каталог больше 50 000 строк; требуется расширить проверенный лимит')
    evidence = {e.sku: e for e in (await db.execute(select(ProductPriceEvidence))).scalars()}
    source = None
    if read_onec:
        def read():
            from app.services.onec_odata import OneCClient
            from app.services.excel_price_publication import read_source
            client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
            try:
                return read_source(client, settings.ONEC_PRICE_TYPE_PURCHASE)
            finally:
                client.close()
        try:
            source = await asyncio.to_thread(read)
        except Exception:
            LOG.exception('Read-only XLSX 1C export failed')
            raise HTTPException(409, 'Не удалось полностью прочитать 1С. Выгрузка отменена; проверьте журнал') from None
    from app.services.excel_price_publication import catalogue_export_costs
    costs, zero_cost_guids = catalogue_export_costs(source) if source else ({}, set())
    codes = {}
    if source:
        from collections import defaultdict
        from app.services.onec_odata import ZERO
        by_guid, owners = defaultdict(set), defaultdict(set)
        for b in source['barcodes']:
            if all(b.get(k) in (None, '', ZERO) for k in ('Характеристика_Key', 'Серия_Key', 'Упаковка_Key')):
                by_guid[b['Номенклатура_Key']].add(str(b['Штрихкод']))
                owners[str(b['Штрихкод'])].add(b['Номенклатура_Key'])
        codes = {key: next(iter(values)) for key, values in by_guid.items()
                 if len(values) == 1 and len(owners[next(iter(values))]) == 1}
    records = []
    for p in products:
        old = evidence[p.sku].evidence if p.sku in evidence else {}
        cost = costs.get(p.onec_id)
        record = {k: old.get(k) for k in ('moba_name', 'moba_sku', 'moba_url', 'moba_opt', 'moba_kind', 'moba_at', 'note', 'manual_opt', 'cost_markup')}
        record['mode'] = excel.MODE_LABELS[evidence[p.sku].pricing_mode] if p.sku in evidence else None
        if record['mode'] == 'По закупке':
            record['cost_markup'] = .22
        record.update(sku=p.sku, name=p.name, onec_id=p.onec_id, active=p.is_active,
                      product_id=p.id, price_locked='ДА' if p.prices_locked else 'НЕТ',
                      price_source=record['mode'] or ('Защищённая цена' if p.prices_locked else None),
                      updated_at=old.get('published_at'),
                      barcode=codes.get(p.onec_id) if source else (evidence[p.sku].barcode if p.sku in evidence else p.barcode),
                      cost=(None if p.onec_id in zero_cost_guids else (float(cost['cost']) if cost else (float(p.purchase_price) if p.purchase_price is not None else None))),
                      cost_source=('Нулевая закупка в 1С; требует исправления' if p.onec_id in zero_cost_guids else (f"1С {cost['document']} {cost['date']}" if cost else 'Кэш сайта; требует проверки')),
                      cost_confirmed='НЕТ', moba_confirmed='НЕТ', selected='НЕТ', reviewer=None)
        if extension == 'csv':
            record.update(opt=p.price_opt, super_opt=p.price_super_opt, retail=p.price_base)
        records.append(record)
    if extension == 'csv':
        data = await asyncio.to_thread(excel.csv_bytes, records)
        return Response(data, media_type='text/csv', headers={
            'Content-Disposition': 'attachment; filename="SamaraParts-price-master.csv"', 'Cache-Control': 'no-store'})
    data = await asyncio.to_thread(excel.workbook_bytes, records)
    return Response(data, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': 'attachment; filename="SamaraParts-price-master.xlsx"', 'Cache-Control': 'no-store'})


@router.post('/preview')
async def upload(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    form = await request.form()
    check_csrf(request, form.get('csrf'))
    file = form.get('file')
    try:
        if not file or not hasattr(file, 'read'):
            raise ValueError('Выберите XLSX или CSV из центра цен')
        ext = str(file.filename).lower().rsplit('.', 1)[-1]
        readers = {'xlsx': excel.read_xlsx, 'csv': excel.read_csv}
        if ext not in readers:
            raise ValueError('Выберите XLSX или CSV из центра цен')
        raw = await file.read(excel.MAX_BYTES + 1)
        entries, params = await asyncio.to_thread(readers[ext], raw)
        key = await stage(db, entries, params, admin, raw, source=ext)
        return RedirectResponse(f'/admin/excel-prices/{key}', 303)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(422, str(exc)) from None


@router.get('/{batch_id}')
async def details(batch_id: str, request: Request, page: int = 1, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    batch = await owned_batch(db, batch_id, admin)
    rows = batch.payload['preview']
    page = max(1, min(page, (len(rows) + 99) // 100))
    return render(request, 'admin_excel_prices.html', admin, csrf=csrf(request), batch=batch,
                  rows=rows[(page - 1) * 100:page * 100], page=page, pages=(len(rows) + 99) // 100,
                  errors=sum(bool(r['errors']) for r in rows), total=len(rows),
                  selected=sum(r.get('selected') == excel.YES for r in rows),
                  write_enabled=settings.EXCEL_PRICES_WRITE_ENABLED, batches=[])


@router.post('/{batch_id}/confirm')
async def confirm(batch_id: str, request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    form = await request.form()
    check_csrf(request, form.get('csrf'))
    try:
        batch = await owned_batch(db, batch_id, admin, lock=True)
        if batch.state != 'preview':
            raise ValueError('Пакет уже подтверждён или завершён')
        unexpired(batch)
        rows, products, mps, state_hash = await validate_state(db, batch.payload['rows'], batch.payload['params'], lock=True,
                            allow_live_cost=batch.payload.get('source') in ('refresh','site_live'))
        selected = excel.assert_ready(rows)
        if state_hash != batch.state_hash:
            raise ValueError('Каталог/цены изменились после предпросмотра; загрузите XLSX заново')
        allow_locked = form.get('allow_locked') == 'ДА'
        if any(r['protected_manual'] for r in selected) and not allow_locked:
            raise ValueError('В списке защищённые цены. Нужно явное разрешение обновить их')
        if form.get('approve') != 'ДА':
            raise ValueError('Подтвердите проверку закупок, выбранных режимов и источников цены')
        batch.payload = {**batch.payload, 'preview': rows, 'allow_locked': allow_locked}
        batch.state, batch.confirmed_at = 'confirmed', utcnow()
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from None
    return RedirectResponse(f'/admin/excel-prices/{batch_id}', 303)


async def execute_batch(db, batch_id, admin):
    write_enabled()
    with sync_lock() as folder:
        batch = await owned_batch(db, batch_id, admin, lock=True)
        if batch.state != 'confirmed':
            raise ValueError('Пакет не подтверждён; повторная отправка запрещена')
        unexpired(batch)
        rows, products, mps, state_hash = await validate_state(db, batch.payload['rows'], batch.payload['params'], lock=True,
                            allow_live_cost=batch.payload.get('source') in ('refresh','site_live'))
        selected = excel.assert_ready(rows)
        if state_hash != batch.state_hash:
            raise ValueError('Данные изменились; требуется новый предпросмотр')
        if any(r['protected_manual'] for r in selected) and not batch.payload['allow_locked']:
            raise ValueError('Изменение защищённых цен не подтверждено')
        # Durable intent BEFORE any network write. A crash cannot become an automatic retry.
        from run_onec_sync import save_site_backup
        await save_site_backup(folder, batch_id)
        batch.state = 'applying'
        await db.commit()
        try:
            batch = await owned_batch(db, batch_id, admin, lock=True)
            rows, products, mps, state_hash = await validate_state(db, batch.payload['rows'], batch.payload['params'], lock=True,
                            allow_live_cost=batch.payload.get('source') in ('refresh','site_live'))
            selected = excel.assert_ready(rows)
            if state_hash != batch.state_hash:
                raise ValueError('Данные изменились до начала записи')
            from app.services.excel_price_publication import publish
            def send():
                from app.services.onec_odata import OneCClient
                client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
                try:
                    return publish(selected, batch.payload['params'], client=client, folder=folder,
                                   batch_id=batch_id, purchase_type=settings.ONEC_PRICE_TYPE_PURCHASE)
                finally:
                    client.close()
            report = await guarded_thread(send)
            # Persist exact approved sale values only after ALL 1C read-back checks pass.
            for row in selected:
                p = products[row['sku']]
                mp = mps.get(p.sku)
                if mp is None:
                    mp = MobaPrice(sku=p.sku, name=p.name, price=0, price_source='manual')
                    db.add(mp)
                prices = row['prices']
                p.price_base = p.price_card = Decimal(prices['retail'])
                p.price_opt = Decimal(prices['opt'])
                p.price_super_opt = Decimal(prices['super_opt']) if prices['super_opt'] is not None else None
                if batch.payload.get('source') in ('refresh','site_live'):
                    # Mirror the re-read 1C cost after verification, never write its purchase tariff.
                    p.purchase_price = Decimal(str(row['cost'])) if row['cost'] is not None else None
                pricing_mode = excel.MODES[excel.mode(row)]
                p.prices_locked = pricing_mode == 'manual'
                mp.our_base = mp.our_card = p.price_base
                mp.our_opt, mp.our_super_opt = p.price_opt, p.price_super_opt
                if pricing_mode == 'manual':
                    mp.override_base, mp.override_opt, mp.override_super_opt = p.price_base, p.price_opt, p.price_super_opt
                mp.price_source = {'moba': 'moba', 'manual': 'manual', 'purchase': 'cost_plus_22'}[pricing_mode]
                if pricing_mode == 'moba':
                    p.price_moba = mp.price = mp.discount_price = Decimal(str(row['moba_opt']))
                    mp.moba_article = row['moba_sku']
                    mp.link = mp.url = row['moba_url']
                    mp.parsed_at = datetime.fromisoformat(row['moba_at'].replace('Z', '+00:00'))
                evidence = await db.get(ProductPriceEvidence, p.sku)
                if evidence is None:
                    evidence = ProductPriceEvidence(sku=p.sku)
                    db.add(evidence)
                old = dict(evidence.evidence or {})
                fallback = row.get('fallback') or old.get('fallback')
                if pricing_mode == 'manual':
                    fallback = dict(opt=prices['opt'], source='manual', approved_at=utcnow().isoformat())
                evidence.barcode = row['barcode']
                if pricing_mode == 'moba':
                    evidence.moba_sku = row['moba_sku']
                elif evidence.moba_sku:
                    # An owner edit supplies a fallback for the existing binding.
                    row = {**row, **{k:old.get(k) for k in ('moba_sku','moba_name','moba_url','moba_at')}}
                    pricing_mode = 'moba'
                evidence.pricing_mode = pricing_mode
                evidence.batch_id, evidence.evidence = batch_id, {**row, 'fallback': fallback, 'published_at': utcnow().isoformat()}
            batch.state, batch.report, batch.finished_at = 'verified', report, utcnow()
            await db.commit()
        except BaseException:
            await db.rollback()
            # The server may have accepted some documents even after a timeout.
            # Never claim rollback of 1C or offer a blind retry of this batch.
            LOG.exception('Excel batch %s requires reconciliation', batch_id)
            batch = await owned_batch(db, batch_id, admin, lock=True)
            batch.state = 'review_required'
            batch.error = 'Исход публикации в 1С и на сайте требует сверки документов, регистра и цен сайта. Автоповтор остановлен.'
            await db.commit()
            journal = folder / f'publication-excel-{batch_id}.json'
            if journal.is_file():
                from run_onec_sync import save_private
                save_private(journal, {**json.loads(journal.read_text(encoding='utf-8')), 'state':'review_required'})
            raise
        if report.get('publication_journal'):
            from run_onec_sync import save_private
            journal = folder / report['publication_journal']
            save_private(journal, {**json.loads(journal.read_text(encoding='utf-8')), 'state':'complete'})
        catalog_tree.invalidate()


@router.post('/{batch_id}/publish')
async def apply(batch_id: str, request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    form = await request.form()
    check_csrf(request, form.get('csrf'))
    if form.get('publish') != 'ДА':
        raise HTTPException(422, 'Нужно явное подтверждение отправки в 1С')
    try:
        await execute_batch(db, batch_id, admin)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from None
    except Exception:
        await db.rollback()
        raise HTTPException(409, 'Отправка не завершена. Откройте пакет: возможна частичная запись 1С, нужна сверка') from None
    return RedirectResponse(f'/admin/excel-prices/{batch_id}', 303)
