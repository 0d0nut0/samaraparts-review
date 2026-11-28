import unittest
from datetime import datetime
from unittest.mock import patch
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from app.database import Base
from app.models import Category, City, Product, Stock, Order, OrderItem, InventoryTransaction
from app.models.order import OrderStatus
from app.services.order_service import change_order_status, OrderError
from app.config import settings
from tests.test_inventory_without_supplier import Adapter


class ExportedCancellation(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_does_not_invent_return_before_authoritative_stock_refresh(self):
        engine = create_engine('sqlite:///:memory:'); Base.metadata.create_all(engine)
        with Session(engine) as db:
            category=Category(name='Parts',slug='parts');city=City(name='Самара',slug='samara')
            db.add_all([category,city]);db.flush()
            product=Product(sku='p',name='Part',slug='p',category_id=category.id)
            db.add(product);db.flush()
            stock=Stock(product_id=product.id,city_id=city.id,quantity=5)
            order=Order(city_id=city.id,total_amount=200,customer_name='Internal check',
                        customer_phone='test',status=OrderStatus.PENDING,onec_exported_at=datetime(2026,11,9))
            order.items.append(OrderItem(product_id=product.id,quantity=2,price_at_time=100))
            db.add_all([stock,order]);db.flush()
            with patch.object(settings,'ONEC_SOURCE_ONLY',True):
                await change_order_status(Adapter(db),order.id,OrderStatus.CANCELLED,None)
                await change_order_status(Adapter(db),order.id,OrderStatus.CANCELLED,None)
                with self.assertRaises(OrderError):
                    await change_order_status(Adapter(db), order.id, OrderStatus.PENDING, None)
            db.flush()
            self.assertEqual(stock.quantity,5)
            self.assertEqual(order.status,OrderStatus.CANCELLED)
            self.assertEqual(db.scalar(select(func.count()).select_from(InventoryTransaction)),0)
        engine.dispose()
