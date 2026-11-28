"""Read-only 1C stock-hold diagnostics must exclude unrelated products/cities."""
import asyncio
from datetime import datetime, timedelta, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Category, City, Order, OrderItem, Product
from app.models.order import OrderStatus
from app.services.onec_hold_audit import hold_metrics


class AsyncReadOnly:
    def __init__(self, session):
        self.session = session

    async def execute(self, stmt):
        return self.session.execute(stmt)


def test_only_managed_non_cancelled_holds_count_and_no_writes():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            mapped = City(name='Managed', slug='managed', onec_warehouse_id='warehouse-1')
            local_city = City(name='Local', slug='local')
            category = Category(name='Parts', slug='parts')
            db.add_all([mapped, local_city, category])
            db.flush()
            product = Product(sku='mapped', name='Linked to UT11', slug='mapped',
                              category_id=category.id, onec_id='onec-guid')
            local_product = Product(sku='local', name='Local only', slug='local',
                                    category_id=category.id)
            db.add_all([product, local_product])
            db.flush()
            now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
            old = (now - timedelta(days=5)).replace(tzinfo=None)
            fresh = (now - timedelta(hours=2)).replace(tzinfo=None)

            def add_order(city, goods, status, exported_at, qty):
                o = Order(city_id=city.id, customer_name='TEST', customer_phone='TEST',
                          total_amount=qty * 100, status=status,
                          onec_exported_at=exported_at)
                db.add(o)
                db.flush()
                db.add(OrderItem(order_id=o.id, product_id=goods.id, quantity=qty,
                                 price_at_time=100))

            add_order(mapped, product, OrderStatus.PENDING, None, 2)
            add_order(mapped, product, OrderStatus.COMPLETED, old, 3)
            add_order(mapped, product, OrderStatus.PAID, fresh, 4)
            add_order(mapped, product, OrderStatus.CANCELLED, old, 10)
            add_order(local_city, product, OrderStatus.COMPLETED, old, 9)
            add_order(mapped, local_product, OrderStatus.COMPLETED, old, 11)
            db.flush()
            report = asyncio.run(hold_metrics(AsyncReadOnly(db), now=now))
            assert report == {
                'local_held_units': 9,
                'exported_unverified_units': 7,
                'completed_held_units': 3,
                'completed_exported_held_units': 3,
                'exported_older_72h_units': 3,
            }
            assert not db.dirty
    finally:
        engine.dispose()


def test_empty_database_reports_zeros():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            report = asyncio.run(hold_metrics(AsyncReadOnly(db)))
            assert all(value == 0 for value in report.values())
    finally:
        engine.dispose()
