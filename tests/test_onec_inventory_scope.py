"""Never destroy unrelated stock when applying an authoritative snapshot."""

import unittest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Category, City, Product, Stock
from app.services.onec_inventory import apply_stock_snapshot, stock_quantities
from tests.test_onec_price_cycle import AsyncAdapter


class StockSnapshotScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_only_changes_managed_products_and_warehouses(self):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as db:
                category = Category(name='Parts', slug='parts')
                city = City(name='Managed', slug='managed', onec_warehouse_id='wh')
                other_city = City(name='Other', slug='other', onec_warehouse_id='wh-other')
                db.add_all([category, city, other_city]); db.flush()
                managed = Product(name='Managed', sku='m', slug='m', category_id=category.id, onec_id='goods')
                local = Product(name='Local', sku='l', slug='l', category_id=category.id)
                db.add_all([managed, local]); db.flush()
                db.add_all([
                    Stock(product_id=managed.id, city_id=city.id, quantity=7),
                    Stock(product_id=managed.id, city_id=other_city.id, quantity=8),
                    Stock(product_id=local.id, city_id=city.id, quantity=9),
                ]); db.flush()
                snapshot = {'complete': True, 'warehouses': [{'Ref_Key': 'wh'}], 'balances': []}
                result = await apply_stock_snapshot(AsyncAdapter(db), snapshot)
                db.flush()
                quantities = {(s.product_id, s.city_id): s.quantity for s in db.scalars(select(Stock))}
                self.assertEqual(quantities[(managed.id, city.id)], 0)
                self.assertEqual(quantities[(managed.id, other_city.id)], 8)
                self.assertEqual(quantities[(local.id, city.id)], 9)
                self.assertEqual(result['stock_changed_rows'], 1)
        finally:
            engine.dispose()

    def test_negative_or_inconsistent_balances_fail_closed(self):
        base = {'complete': True, 'warehouses': [{'Ref_Key': 'wh'}]}
        for physical, reserved in [(-1, 0), (3, -1), (3, 4), ('NaN', 0)]:
            with self.subTest(physical=physical, reserved=reserved):
                source = {**base, 'balances': [{
                    'Склад_Key': 'wh', 'Номенклатура_Key': 'goods',
                    'ВНаличииBalance': physical, 'КОтгрузкеBalance': reserved,
                }]}
                with self.assertRaises(ValueError):
                    stock_quantities(source, {'wh': 1}, {'goods': 2})

    def test_undeclared_warehouse_is_rejected_even_when_mapped(self):
        source = {'complete': True, 'warehouses': [{'Ref_Key': 'wh'}], 'balances': [{
            'Склад_Key': 'other', 'Номенклатура_Key': 'goods',
            'ВНаличииBalance': 4, 'КОтгрузкеBalance': 0,
        }]}
        with self.assertRaises(ValueError):
            stock_quantities(source, {'wh': 1, 'other': 2}, {'goods': 3})
