"""Synchronize the current 1C barcode set without changing public SKUs."""
from collections import Counter, defaultdict
from sqlalchemy import select, delete
from app.models.product import Product, ProductBarcode, BarcodeEvent
from app.services.excel_prices import barcode as validate_barcode


def xml_codes(item):
    nodes = item.findall('Штрихкод') + item.findall('Штрихкоды/Штрихкод')
    if not nodes and item.find('Штрихкоды') is None:
        return None
    return [(n.text or '').strip() for n in nodes if (n.text or '').strip()]


async def reconcile(db, incoming, *, apply=False):
    # Lock in stable order. The barcode PK also protects concurrent new bindings.
    stmt = select(Product).order_by(Product.id)
    products = (await db.execute(stmt.with_for_update() if apply else stmt)).scalars().all()
    codes = defaultdict(set)
    owners = defaultdict(set)
    for pid, value in (await db.execute(select(ProductBarcode.product_id, ProductBarcode.value))).all():
        codes[pid].add(value)
        owners[value].add(pid)
    for product in products:
        if product.barcode:
            codes[product.id].add(product.barcode)
            owners[product.barcode].add(product.id)
    claims = defaultdict(set)
    counts = Counter(g for g, _ in incoming)
    values = {}
    invalid = {}
    for guid, raw in incoming:
        try:
            values[guid] = sorted({validate_barcode(v) for v in raw})
        except ValueError as exc:
            invalid[guid] = str(exc)
        for v in raw:
            claims[v].add(guid)
    report = []
    for product in products:
        guid = product.onec_id
        if guid not in counts:
            continue
        before = sorted(codes[product.id])
        after = values.get(guid, [])
        conflict = invalid.get(guid)
        if counts[guid] != 1 or any(len(claims[v]) > 1 or owners[v] - {product.id} for v in after):
            conflict = 'Спорная принадлежность штрихкода или повтор GUID'
        state = 'конфликт' if conflict else ('совпадает' if before == after else 'изменение')
        row = dict(name=product.name, sku=product.sku, guid=guid, before=before, after=after,
                   status=state, comment=conflict or '')
        report.append(row)
        if not apply or state == 'совпадает':
            continue
        if not conflict:
            await db.execute(delete(ProductBarcode).where(ProductBarcode.product_id == product.id))
            product.barcode = after[0] if after else None
            for value in after:
                db.add(ProductBarcode(value=value, product_id=product.id))
        # Identical repeated conflicts do not create an endless audit trail.
        previous = (await db.execute(select(BarcodeEvent).where(BarcodeEvent.guid == guid)
                                   .order_by(BarcodeEvent.id.desc()).limit(1))).scalar_one_or_none()
        if previous is None or previous.detail != row:
            db.add(BarcodeEvent(guid=guid, detail=row))
    return report
