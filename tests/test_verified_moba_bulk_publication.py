"""The bulk loader must never overwrite a changed admin price or unrelated stock."""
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
from scripts import apply_verified_moba_bulk as batch


class BulkMobaPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output=Path(self.temp.name)
        self.engine=create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.Session=sessionmaker(bind=self.engine,expire_on_commit=False)
        self.goods=json.loads(batch.MANIFEST.read_text())["goods"]
        assert len(self.goods)==980
        with self.Session.begin() as db:
            for x in self.goods:
                db.add(Product(sku=x["sku"],name="Reviewed",slug=x["sku"],
                    onec_id=x["onec_id"],category_id=1,is_active=1,
                    price_opt=x["before_opt"],price_base=x["before_retail"],
                    price_card=x["before_retail"],prices_locked=True,
                    purchase_price=x.get("site_purchase"),price_super_opt=x.get("existing_super")))
                db.add(MobaPrice(sku=x["sku"],name="Reviewed",price=x["before_opt"],
                    our_opt=x["before_opt"],our_base=x["before_retail"],
                    price_source="manual",override_opt=x["before_opt"]))
            db.add(Product(sku="unrelated",name="Unrelated",slug="unrelated",
                onec_id="unrelated-guid",category_id=1,is_active=1,
                price_opt=999,price_base=1100,prices_locked=True))
        self.patch=patch.object(batch,"SessionLocal",self.Session)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_publish_980_without_affecting_unrelated_or_super_prices(self):
        prev=batch.run(folder=self.output,apply=False)
        self.assertEqual(prev["updated"],980)
        result=batch.run(folder=self.output,apply=True)
        self.assertEqual(result["updated"],980)
        self.assertEqual(result["skipped"],0)
        with self.Session() as db:
            for x in self.goods:
                p=db.scalar(select(Product).where(Product.sku==x["sku"]))
                m=db.scalar(select(MobaPrice).where(MobaPrice.sku==x["sku"]))
                self.assertFalse(p.prices_locked)
                self.assertEqual(p.price_opt,Decimal(x["opt"]))
                self.assertEqual(p.price_base,Decimal(x["retail"]))
                self.assertEqual(m.price_source,"moba")
                self.assertEqual(m.link,x["moba_url"])
                if x.get("site_purchase"):
                    self.assertEqual(p.purchase_price,Decimal(x["site_purchase"]))
                if x.get("existing_super"):
                    self.assertEqual(p.price_super_opt,Decimal(x["existing_super"]))
            other=db.scalar(select(Product).where(Product.sku=="unrelated"))
            self.assertEqual(other.price_opt,999)
            self.assertTrue(other.prices_locked)
        self.assertEqual(batch.run(folder=self.output,apply=True)["updated"],980)

    def test_guard_skips_a_manually_changed_price(self):
        sku=self.goods[17]["sku"]
        with self.Session.begin() as db:
            p=db.scalar(select(Product).where(Product.sku==sku))
            p.price_opt=123456
        report=batch.run(folder=self.output,apply=True)
        self.assertEqual(report["updated"],979)
        self.assertEqual(report["skipped"],1)
        with self.Session() as db:
            edited=db.scalar(select(Product).where(Product.sku==sku))
            self.assertEqual(edited.price_opt,123456)
            self.assertTrue(edited.prices_locked)


if __name__ == "__main__":
    unittest.main()
