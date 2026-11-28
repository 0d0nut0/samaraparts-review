"""A large backlog is exported in bounded chronological batches."""
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import City, Order
from app.services.onec_exchange import pending_orders, mark_exported
from tests.test_onec_price_cycle import AsyncAdapter


class BoundedOrderExportTests(unittest.IsolatedAsyncioTestCase):
    async def test_oldest_one_hundred_then_next_pending(self):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as db:
                city = City(name='Samara', slug='samara')
                db.add(city)
                db.flush()
                for i in range(105):
                    db.add(Order(city_id=city.id, total_amount=1, customer_name='Test',
                                 customer_phone='Test', source='site'))
                db.flush()
                adapter = AsyncAdapter(db)
                first = await pending_orders(adapter)
                self.assertEqual(len(first), 100)
                self.assertEqual([o.id for o in first], sorted(o.id for o in first))
                await mark_exported(adapter, [o.id for o in first])
                db.flush()
                remaining = await pending_orders(adapter)
                self.assertEqual(len(remaining), 5)
                self.assertTrue(all(o.id > first[-1].id for o in remaining))
        finally:
            engine.dispose()
