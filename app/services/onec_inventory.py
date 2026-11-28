"""Абсолютные доступные остатки 1С с сохранением неподтверждённых удержаний заказов сайта."""
from collections import defaultdict
from decimal import Decimal
from sqlalchemy import select
from app.models import Product, City, Stock, Order, OrderItem, InventoryTransaction
from app.models.order import OrderStatus
from app.models.inventory_transaction import TransactionType
from app.services.onec_odata import ZERO


def stock_quantities(snapshot, warehouse_to_city, product_ids, *, excluded_onec_ids=()):
    if not snapshot.get('complete') or not snapshot.get('warehouses'):
        raise ValueError('Incomplete 1C stock snapshot; stock is not changed')
    warehouses = {w['Ref_Key'] for w in snapshot['warehouses']}
    if not warehouses <= warehouse_to_city.keys():
        raise ValueError('Map every 1C warehouse to a site city before enabling stock import')
    result = defaultdict(int)
    for row in snapshot['balances']:
        wh, key = row['Склад_Key'], row['Номенклатура_Key']
        physical = Decimal(str(row['ВНаличииBalance']))
        reserved = Decimal(str(row.get('КОтгрузкеBalance', 0)))
        if any(not n.is_finite() or n != n.to_integral_value() or n < 0 for n in (physical, reserved)):
            raise ValueError('Negative, non-integer or invalid quantity in 1C stock snapshot')
        if reserved > physical:
            raise ValueError('1C reserved quantity exceeds physical quantity')
        if wh not in warehouses or wh not in warehouse_to_city or (key not in product_ids and key not in excluded_onec_ids):
            raise ValueError('1C stock refers to an undeclared warehouse or unmapped product')
        if row.get('Характеристика_Key') not in (None, '', ZERO) and physical:
            raise ValueError('Product variants require separate mapping before stock import')
        if key in excluded_onec_ids:
            continue
        result[(product_ids[key], warehouse_to_city[wh])] += max(0, int(physical - reserved))
    return dict(result)


async def apply_stock_snapshot(db, snapshot, *, excluded_onec_ids=(), excluded_product_ids=()):
    products = {p.onec_id:p.id for p in (await db.execute(select(Product))).scalars()
                if p.onec_id and p.onec_id not in excluded_onec_ids and p.id not in excluded_product_ids}
    cities = list((await db.execute(select(City))).scalars())
    mapping = {c.onec_warehouse_id:c.id for c in cities if c.onec_warehouse_id}
    quantities = stock_quantities(snapshot, mapping, products, excluded_onec_ids=excluded_onec_ids)
    # Keep local stock holds until actual reservation/shipment is confirmed.
    # Serialize with checkout before reading its holds; otherwise a sale between
    # that read and the stock update could be overwritten by the snapshot.
    # A snapshot only owns 1C-mapped products in warehouses explicitly included
    # in this snapshot. Never zero unrelated local products or other cities.
    managed_cities = {mapping[warehouse['Ref_Key']] for warehouse in snapshot['warehouses']}
    managed_products = set(products.values())
    existing = {(s.product_id, s.city_id): s for s in (await db.execute(
        select(Stock).where(Stock.city_id.in_(managed_cities),
                            Stock.product_id.in_(managed_products)).with_for_update()
    )).scalars()}
    # The live UT11 order can be posted with "НеТребуется" provision and no
    # reserve movements at all. Receipt acknowledgement cannot release a hold.
    # Keep it until actual per-order reservation/shipment evidence is integrated.
    pending = (await db.execute(select(OrderItem.product_id, Order.city_id, OrderItem.quantity,
                                      Order.onec_exported_at)
                               .join(Order, Order.id == OrderItem.order_id)
                               .where(Order.status != OrderStatus.CANCELLED))).all()
    held = defaultdict(int)
    unverified_held = 0
    for product_id, city_id, quantity, exported_at in pending:
        held[(product_id, city_id)] += quantity
        if exported_at is not None:
            unverified_held += quantity
    quantities = {key:max(0, value-held[key]) for key,value in quantities.items()}
    changes = 0
    for key in quantities.keys() | existing.keys():
        quantity = quantities.get(key, 0)
        row = existing.get(key)
        old = row.quantity if row else 0
        if quantity == old:
            continue
        if row:
            row.quantity = quantity
        else:
            db.add(Stock(product_id=key[0],city_id=key[1],quantity=quantity))
        db.add(InventoryTransaction(product_id=key[0],type=TransactionType.ADJUSTMENT,
                  quantity=quantity-old,to_city_id=key[1] if quantity>old else None,
                  from_city_id=key[1] if quantity<old else None,notes='Доступный остаток из 1С'))
        changes += 1
    await db.flush()
    return {'stock_changed_rows':changes,'stock_units':sum(quantities.values()),
            'stock_positive_rows':sum(q>0 for q in quantities.values()),'local_held_units':sum(held.values()),
            'unverified_order_held_units':unverified_held}
