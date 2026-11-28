import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from app.database import Base
from app.config import settings
from app.models import Category, City, Product, MobaPrice, Stock
from app.services.onec_exchange import import_catalog
from tests.test_onec_price_cycle import AsyncAdapter


class ApprovedCatalogNames(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_supplier_import_keeps_approved_name_and_all_commercial_data(self):
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as db, tempfile.TemporaryDirectory() as directory:
            key = 'c26fee9a-d6e6-11f1-a2af-00155d01c829'
            mapping = json.loads(Path('deploy/catalog_source_names.json').read_text(encoding='utf-8'))[key]
            sku = '2000000016375'
            cat = Category(name='АКБ', slug='akb')
            city = City(name='Самара', slug='samara')
            db.add_all([cat, city]); db.flush()
            product = Product(name=mapping['original'], sku=sku, slug=sku, category_id=cat.id,
                              onec_id=key, prices_locked=True, purchase_price=100, price_opt=130)
            db.add(product); db.flush()
            mp = MobaPrice(sku=sku, name=product.name, price=130, our_opt=130)
            stock = Stock(product_id=product.id, city_id=city.id, quantity=7)
            db.add_all([mp, stock]); db.flush()
            path = Path(directory) / 'aliases.json'
            path.write_text(json.dumps({mapping['original'].casefold(): sku}))
            with patch.object(settings, 'ONEC_CATALOG_MAP', str(path)):
                for incoming in (mapping['original'], mapping['display'], mapping['original']):
                    xml = (f'<Root><Товар><Ид>{key}</Ид><Артикул>{sku}</Артикул>'
                           f'<Наименование>{incoming}</Наименование></Товар></Root>').encode()
                    result = await import_catalog(AsyncAdapter(db), xml)
                    self.assertEqual((result.created, result.updated), (0, 1))
                    self.assertEqual(product.name, mapping['display'])
                    self.assertEqual(mp.name, mapping['display'])
            self.assertEqual(db.scalar(select(func.count(Product.id))), 1)
            self.assertEqual((product.sku, product.onec_id, stock.quantity), (sku, key, 7))
            self.assertEqual((product.purchase_price, product.price_opt, mp.our_opt),
                             (Decimal('100'), Decimal('130'), Decimal('130')))
            self.assertTrue(product.prices_locked)
        engine.dispose()
