"""A repeated CommerceML success cannot move the original acknowledgement."""

import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import City, Order
from app.services.onec_exchange import mark_exported
from tests.test_onec_price_cycle import AsyncAdapter


class ExportAcknowledgementTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_success_does_not_change_export_timestamp(self):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as db:
                city = City(name='Test city', slug='test')
                db.add(city); db.flush()
                order = Order(city_id=city.id, total_amount=0,
                              customer_name='Internal test', customer_phone='test')
                db.add(order); db.flush()
                adapter = AsyncAdapter(db)
                await mark_exported(adapter, [order.id])
                db.flush()
                self.assertIsNotNone(order.onec_exported_at)
                first = order.onec_exported_at
                await mark_exported(adapter, [order.id, order.id])
                db.flush()
                self.assertEqual(order.onec_exported_at, first)
        finally:
            engine.dispose()
