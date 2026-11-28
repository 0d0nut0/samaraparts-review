"""Read-only diagnostics for conservative local holds on 1C-managed stock.

Transport acknowledgement does *not* prove that UT11 reserved or shipped
stock. These counts highlight orders requiring reconciliation; they never
change local stock or confirm that an actual discrepancy exists in 1C.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select

from app.models import City, Order, OrderItem, Product
from app.models.order import OrderStatus


async def hold_metrics(db, *, now: datetime | None = None) -> dict[str, int]:
    """Aggregate once; no customer PII, remote requests or writes."""
    now = now or datetime.now(timezone.utc)
    # Existing order timestamps are stored as naive local SQL datetimes.
    # Use UTC here as an operational age heuristic, not as proof of 1C state.
    age_cutoff = now.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(hours=72)
    active = Order.status != OrderStatus.CANCELLED
    completed = Order.status == OrderStatus.COMPLETED
    exported = Order.onec_exported_at.isnot(None)
    older_exported = exported & (Order.onec_exported_at < age_cutoff)
    is_relevant = (
        Product.onec_id.isnot(None), Product.onec_id != '',
        City.onec_warehouse_id.isnot(None), City.onec_warehouse_id != '',
        active,
    )
    qty = OrderItem.quantity
    total, sent, completed_units, completed_sent, older_units = (await db.execute(
        select(
            func.coalesce(func.sum(qty), 0),
            func.coalesce(func.sum(case((exported, qty), else_=0)), 0),
            func.coalesce(func.sum(case((completed, qty), else_=0)), 0),
            func.coalesce(func.sum(case((completed & exported, qty), else_=0)), 0),
            func.coalesce(func.sum(case((older_exported, qty), else_=0)), 0),
        ).select_from(OrderItem)
        .join(Order, Order.id == OrderItem.order_id)
        .join(Product, Product.id == OrderItem.product_id)
        .join(City, City.id == Order.city_id)
        .where(*is_relevant)
    )).one()
    return {
        'local_held_units': int(total),
        'exported_unverified_units': int(sent),
        'completed_held_units': int(completed_units),
        'completed_exported_held_units': int(completed_sent),
        'exported_older_72h_units': int(older_units),
    }
