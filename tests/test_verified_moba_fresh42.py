"""The live source refresh must update only verified 1C-matched exact goods."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from decimal import Decimal

from sqlalchemy import create_engine,select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Product,MobaPrice
from scripts import apply_verified_moba_fresh42 as action


class FreshMobaSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.db=create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.db)
        self.Session=sessionmaker(bind=self.db)
        self.goods=json.loads(action.MANIFEST.read_text())['goods']
        self.assertEqual(len(self.goods),42)
        with self.Session.begin() as db:
            for x in self.goods:
                existing=x['source']=='moba_price_change'
                db.add(Product(sku=x['sku'],name=x['name'],slug=x['sku'],onec_id=x['guid'],
                       is_active=1,category_id=1,
                       price_base=x['old_site_retail'] if existing else None,
                       price_opt=x['old_site_opt'] if existing else None,
                       prices_locked=not existing,price_card=x['old_site_retail'] if existing else None))
                if existing:
                    db.add(MobaPrice(sku=x['sku'],name=x['name'],price=x['old_site_opt'],
                        our_opt=x['old_site_opt'],our_base=x['old_site_retail'],
                        price_source='moba',link=x['moba_url'],url=x['moba_url']))
            db.add(Product(sku='unrelated',name='Unrelated',slug='unrelated',onec_id='none',
                is_active=1,category_id=1,price_opt=111,price_base=222,prices_locked=True))
        q=patch.object(action,'SessionLocal',self.Session)
        q.start();self.addCleanup(q.stop)

    def test_42_moba_new_prices_and_changed_prices(self):
        result=action.publish(folder=self.folder,apply=False)
        self.assertEqual(result['updated'],42)
        result=action.publish(folder=self.folder,apply=True)
        self.assertEqual(result['updated'],42)
        with self.Session() as db:
            for x in self.goods:
                p=db.scalar(select(Product).where(Product.sku==x['sku']))
                m=db.scalar(select(MobaPrice).where(MobaPrice.sku==x['sku']))
                self.assertFalse(p.prices_locked)
                self.assertEqual(p.price_opt,Decimal(x['new_opt']))
                self.assertEqual(p.price_base,Decimal(x['new_retail']))
                self.assertEqual(m.link,x['moba_url'])
                self.assertEqual(m.price_source,'moba')
            other=db.scalar(select(Product).where(Product.sku=='unrelated'))
            self.assertTrue(other.prices_locked)
            self.assertEqual(other.price_opt,111)
        self.assertEqual(action.publish(folder=self.folder,apply=True)['updated'],42)

    def test_manual_admin_edit_skipped_safely(self):
        target=next(r for r in self.goods if r['source']=='moba_price_change')
        with self.Session.begin() as db:
            p=db.scalar(select(Product).where(Product.sku==target['sku']))
            p.price_opt=123456
        report=action.publish(folder=self.folder,apply=True)
        self.assertEqual(report['updated'],41)
        self.assertEqual(len(report['skipped']),1)
        with self.Session() as db:
            p=db.scalar(select(Product).where(Product.sku==target['sku']))
            self.assertEqual(p.price_opt,123456)


if __name__=='__main__':
    unittest.main()
