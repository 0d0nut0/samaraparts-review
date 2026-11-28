import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine,select
from sqlalchemy.orm import sessionmaker
from app.database import Base
from app.models import Product,MobaPrice
from scripts import apply_verified_moba_missing_prices as job


class MissingMobaPricesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)
        self.engine=create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.Session=sessionmaker(bind=self.engine)
        self.goods=json.loads(job.MANIFEST.read_text())['goods']
        with self.Session.begin() as db:
            for x in self.goods:
                db.add(Product(sku=x['sku'],name=x['name'],slug=x['sku'],onec_id=x['guid'],
                     is_active=1,category_id=1,price_base=None,price_opt=None,prices_locked=True))
            db.add(Product(sku='unrelated',name='Unrelated',slug='unrelated',onec_id='x',
                    is_active=1,category_id=1,price_base=150,price_opt=120,prices_locked=True))
        q=patch.object(job,'SessionLocal',self.Session);q.start();self.addCleanup(q.stop)

    def test_new_prices_only(self):
        x=job.publish(folder=self.folder)
        self.assertEqual(x['preview'],12)
        a=job.publish(folder=self.folder,apply=True)
        self.assertEqual(a['applied'],12)
        with self.Session() as db:
            for row in self.goods:
                p=db.scalar(select(Product).where(Product.sku==row['sku']))
                self.assertEqual(p.price_opt,job.amount(row['moba_discountPrice']))
                self.assertEqual(p.price_base,job.amount(row['retail']))
                self.assertFalse(p.prices_locked)
            p=db.scalar(select(Product).where(Product.sku=='unrelated'))
            self.assertTrue(p.prices_locked)
            self.assertEqual(p.price_opt,120)
        self.assertEqual(job.publish(folder=self.folder,apply=True)['applied'],12)

    def test_preserves_a_manual_price_entered_during_review(self):
        sku=self.goods[0]['sku']
        with self.Session.begin() as db:
            p=db.scalar(select(Product).where(Product.sku==sku))
            p.price_base=700
        result=job.publish(folder=self.folder,apply=True)
        self.assertEqual(result['applied'],11)
        self.assertEqual(len(result['skipped']),1)
        with self.Session() as db:
            p=db.scalar(select(Product).where(Product.sku==sku))
            self.assertEqual(p.price_base,700)
            self.assertTrue(p.prices_locked)


if __name__=='__main__':
    unittest.main()
