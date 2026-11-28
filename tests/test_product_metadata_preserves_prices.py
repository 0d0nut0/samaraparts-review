import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.database import Base
from app.models import Category, Product, MobaPrice
from app.routers.admin import product_update
from tests.test_inventory_without_supplier import Adapter


class ProductMetadata(unittest.IsolatedAsyncioTestCase):
    async def test_name_edit_never_recalculates_locked_breaking_prices(self):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            category = Category(name='Parts', slug='parts')
            db.add(category); db.flush()
            product = Product(sku='23102', name='Breaking A11', slug='breaking',
                              category_id=category.id, purchase_price=208, prices_locked=True,
                              price_base=420, price_card=420, price_opt=280, price_super_opt=260)
            db.add(product); db.flush()
            mp = MobaPrice(sku=product.sku, name=product.name, price=280, our_base=420,
                           our_card=420, our_opt=280, our_super_opt=260)
            db.add(mp); db.commit()
            request = SimpleNamespace(form=AsyncMock(return_value=dict(
                name='Breaking A11 новое название', price_opt='280', purchase_price='208',
                category_id=str(category.id), critical_stock_threshold='5')))
            with patch('app.routers.admin.catalog_tree.invalidate'):
                result = await product_update(product.id, request, db=Adapter(db), admin=object())
            self.assertEqual(result.status_code, 303)
            self.assertEqual(product.name, 'Breaking A11 новое название')
            self.assertEqual((product.price_base, product.price_opt, product.price_super_opt), (420,280,260))
            self.assertEqual((mp.our_base, mp.our_opt, mp.our_super_opt), (420,280,260))
            self.assertEqual(product.purchase_price, 208)
            self.assertTrue(product.prices_locked)
            request.form.return_value['price_opt'] = '999'
            result = await product_update(product.id, request, db=Adapter(db), admin=object())
            self.assertIn('error=', result.headers['location'])
            self.assertEqual(product.price_opt, 280)
        engine.dispose()
