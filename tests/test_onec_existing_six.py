import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine,select
from sqlalchemy.orm import sessionmaker
from app.database import Base
from app.models import Product
from scripts import publish_1c_existing_six as fn

class Existing1CPriceTests(unittest.TestCase):
 def setUp(self):
  t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.path=Path(t.name)
  self.engine=create_engine('sqlite:///:memory:');Base.metadata.create_all(self.engine)
  self.Session=sessionmaker(bind=self.engine)
  self.rows=json.loads(fn.MANIFEST.read_text())['goods']
  with self.Session.begin() as db:
   for x in self.rows:
    db.add(Product(sku=x['sku'],name=x['name'],slug=x['sku'],onec_id=x['guid'],is_active=1,category_id=1,
       prices_locked=False,price_opt=None,price_base=None))
   db.add(Product(sku='other',name='Other',slug='other',onec_id='other-guid',is_active=1,category_id=1,
      prices_locked=True,price_opt=900,price_base=1200))
  p=patch.object(fn,'SessionLocal',self.Session);p.start();self.addCleanup(p.stop)
 def test_exact_six_published_and_remain_locked(self):
  self.assertEqual(fn.apply(folder=self.path)['preview'],6)
  report=fn.apply(publish=True,folder=self.path)
  self.assertEqual(report['updated'],6)
  with self.Session() as db:
   for row in self.rows:
    p=db.scalar(select(Product).where(Product.sku==row['sku']))
    self.assertEqual(p.price_opt,fn.Decimal(row['opt']))
    self.assertEqual(p.price_base,fn.Decimal(row['retail']))
    self.assertTrue(p.prices_locked)
   other=db.scalar(select(Product).where(Product.sku=='other'))
   self.assertEqual(other.price_opt,900)
  self.assertEqual(fn.apply(publish=True,folder=self.path)['updated'],6)
 def test_conflicting_site_price_is_never_overwritten(self):
  with self.Session.begin() as db:
   row=self.rows[0]
   p=db.scalar(select(Product).where(Product.sku==row['sku']))
   p.price_opt=12345
  result=fn.apply(publish=True,folder=self.path)
  self.assertEqual(result['updated'],5)
  self.assertEqual(len(result['skipped']),1)
  with self.Session() as db:
   p=db.scalar(select(Product).where(Product.sku==self.rows[0]['sku']))
   self.assertEqual(p.price_opt,12345)
if __name__=='__main__':unittest.main()
