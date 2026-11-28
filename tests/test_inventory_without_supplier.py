import unittest
from decimal import Decimal
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.database import Base
from app.models import Product, MobaPrice, Stock, Category, City
from tests.test_onec_price_cycle import AsyncAdapter
import run_onec_sync as sync


class Adapter(AsyncAdapter):
    async def __aenter__(self): return self
    async def __aexit__(self, *args): self.db.rollback()
    async def commit(self): self.db.commit()
    async def rollback(self): self.db.rollback()


class InventoryWithoutSupplier(unittest.IsolatedAsyncioTestCase):
    async def test_inventory_repeat_preserves_all_sale_prices_and_locked_cost(self):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as db, TemporaryDirectory() as temporary:
            category = Category(name='Parts', slug='parts')
            city = City(name='Самара', slug='samara', onec_warehouse_id='wh')
            db.add_all([category, city]); db.flush()
            product = Product(sku='00001', name='Part', slug='part', category_id=category.id,
                              onec_id='goods', purchase_price=100, prices_locked=True,
                              price_base=420, price_card=420, price_opt=280, price_super_opt=260)
            db.add(product); db.flush()
            mp = MobaPrice(sku=product.sku, name=product.name, price=200, our_base=420,
                           our_card=420, our_opt=280, our_super_opt=260)
            db.add_all([mp, Stock(product_id=product.id, city_id=city.id, quantity=2)])
            db.commit()
            source = dict(catalog=[{'Ref_Key':'goods', 'Description':'Part', 'Code':'00001'}],
                          barcodes=[], receipts=[], rub='rub', stock={'complete':True,
                          'warehouses':[{'Ref_Key':'wh'}], 'balances':[
                          {'Номенклатура_Key':'goods', 'Склад_Key':'wh', 'ВНаличииBalance':7}]})
            settings = SimpleNamespace(ONEC_CATALOG_MAP=str(Path(temporary)/'missing.json'),
                                       ONEC_IMPORT_STOCKS=True)
            with patch.object(sync, 'AsyncSessionLocal', return_value=Adapter(db)), \
                 patch.object(sync, 'settings', settings), patch.object(sync, 'save_private'), \
                 patch.object(sync, 'purchase_costs', return_value=({'goods':{'cost':Decimal('999')}}, 0)):
                first = await sync.update_inventory_without_pricing(source, apply=True)
                second = await sync.update_inventory_without_pricing(source, apply=True)
                self.assertEqual(first['stock_changed_rows'], 1)
                self.assertEqual(second['stock_changed_rows'], 0)
                self.assertEqual(db.scalar(select(Stock.quantity)), 7)
                self.assertEqual(product.purchase_price, 100)
                self.assertEqual((mp.our_base, mp.our_opt, mp.our_super_opt), (420,280,260))
                source['stock']['balances'][0]['ВНаличииBalance'] = 12
                await sync.update_inventory_without_pricing(source, apply=False)
                self.assertEqual(db.scalar(select(Stock.quantity)), 7)
                self.assertTrue(product.prices_locked)
        engine.dispose()
