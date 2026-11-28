"""Regression checks for the one-time live-1C-verified Moba batch."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Product, MobaPrice
from scripts import apply_verified_moba_batch as batch


class VerifiedMobaBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.records = json.loads(batch.BATCH_FILE.read_text())["goods"]
        with self.Session.begin() as session:
            for n, row in enumerate(self.records):
                session.add(Product(sku=row["sku"], name="Test item", slug=row["sku"],
                                    category_id=1, is_active=1, onec_id=row["onec_id"],
                                    price_opt=row["before_opt"], price_base=row["before_retail"],
                                    price_card=row["before_retail"], prices_locked=True))
                session.add(MobaPrice(sku=row["sku"], name="Test item",
                                      price=row["before_opt"], price_source="manual",
                                      override_opt=row["before_opt"], our_opt=row["before_opt"],
                                      our_base=row["before_retail"]))
        self.session_patch = patch.object(batch, "SessionLocal", self.Session)
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)

    def test_changes_exactly_20_and_unlocks_with_backup(self):
        folder = Path(self.tmp.name)
        preview = batch.apply(dry_run=True, folder=folder)
        self.assertEqual(preview["to_update"], 20)
        with self.Session() as s:
            self.assertEqual(s.scalars(select(Product).where(Product.prices_locked)).all().__len__(), 20)
        result = batch.apply(folder=folder)
        self.assertEqual(result["updated"], 20)
        self.assertTrue((folder / batch.MARKER.name).exists())
        backup = list(folder.glob("verified-moba-20-before-*.json"))
        self.assertEqual(len(backup), 1)
        self.assertEqual(len(json.loads(backup[0].read_text())["before"]), 20)
        with self.Session() as s:
            for r in self.records:
                p = s.scalar(select(Product).where(Product.sku == r["sku"]))
                m = s.scalar(select(MobaPrice).where(MobaPrice.sku == r["sku"]))
                self.assertEqual(p.price_opt, batch._money(r["opt"]))
                self.assertEqual(p.price_base, batch._money(r["retail"]))
                self.assertFalse(p.prices_locked)
                self.assertEqual(m.price_source, "moba")
                self.assertIsNone(m.override_opt)
                self.assertEqual(m.link, r["moba_url"])
        self.assertEqual(batch.apply(folder=folder)["status"], "already_completed")

    def test_any_manual_conflict_aborts_entire_batch(self):
        with self.Session.begin() as s:
            p = s.scalar(select(Product).where(Product.sku == self.records[-1]["sku"]))
            p.price_opt = 999
        with self.assertRaisesRegex(ValueError, "Unexpected site selling prices"):
            batch.apply(folder=Path(self.tmp.name))
        with self.Session() as s:
            first = s.scalar(select(Product).where(Product.sku == self.records[0]["sku"]))
            self.assertEqual(first.price_opt, batch._money(self.records[0]["before_opt"]))
            self.assertTrue(first.prices_locked)
        self.assertFalse((Path(self.tmp.name) / batch.MARKER.name).exists())


if __name__ == "__main__":
    unittest.main()
