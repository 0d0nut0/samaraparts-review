"""One-time, guarded publication of the 20 Moba prices already verified in live 1C.

This is NOT a generic supplier scraper. The approved exact SKU/GUID/article mappings
and 1C price document are recorded in deploy/verified_moba_batch_20261112.json.
Only the specified selling prices and supplier price metadata may be updated.
"""
import argparse
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import select

from app.database import SessionLocal
from app.models import MobaPrice, Product

BATCH_FILE = Path(__file__).resolve().parents[1] / "deploy/verified_moba_batch_20261112.json"
STATE_DIR = Path("var/onec-sync")
MARKER = STATE_DIR / "verified-moba-20-20261112.done.json"


def _money(value):
    return Decimal(str(value)) if value is not None else None


def _snapshot(obj, fields):
    return {name: str(getattr(obj, name)) if getattr(obj, name) is not None else None
            for name in fields} if obj else None


def _persist(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, default=str).encode()
    with NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as output:
        temporary = Path(output.name)
        os.chmod(temporary, 0o600)
        output.write(payload)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


def decide(product, record):
    """Fail closed for renamed/relinked or manually modified products."""
    if product.sku != record["sku"] or product.onec_id != record["onec_id"] or product.is_active != 1:
        raise ValueError("SKU, 1C identity or activity changed for " + record["sku"])
    old = (_money(record["before_opt"]), _money(record["before_retail"]))
    new = (_money(record["opt"]), _money(record["retail"]))
    seen = (_money(product.price_opt), _money(product.price_base))
    if seen == new and not product.prices_locked:
        return "already"
    if seen == old and product.prices_locked:
        return "update"
    if seen == new and product.prices_locked:
        return "unlock"
    raise ValueError("Unexpected site selling prices/lock for " + record["sku"])


def apply(*, dry_run=False, folder=STATE_DIR, manifest=BATCH_FILE):
    batch = json.loads(manifest.read_text(encoding="utf-8"))
    if batch.get("batch_id") != "moba-live-1c-document-00-00000059-20261112":
        raise ValueError("Unexpected approved 1C document")
    goods = batch["goods"]
    if len(goods) != 20 or len({g["sku"] for g in goods}) != 20 or len({g["onec_id"] for g in goods}) != 20:
        raise ValueError("Exactly 20 unique, approved products required")
    for g in goods:
        if not g["moba_url"].startswith("https://moba.ru/catalog/"):
            raise ValueError("Invalid verified Moba card URL")
        if _money(g["opt"]) <= 0 or _money(g["retail"]) <= 0:
            raise ValueError("Invalid confirmed selling prices")
    marker = folder / MARKER.name
    if marker.is_file():
        print("Verified Moba price batch already applied; no further writes")
        return {"status": "already_completed", "count": 20}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    before = []
    changed = []
    with SessionLocal() as db:
        try:
            for g in goods:
                p = db.scalars(select(Product).where(Product.sku == g["sku"]).with_for_update()).one_or_none()
                if p is None:
                    raise ValueError("Product missing from working site: " + g["sku"])
                mode = decide(p, g)
                mp = db.scalars(select(MobaPrice).where(MobaPrice.sku == g["sku"]).with_for_update()).one_or_none()
                p_fields = ("sku", "onec_id", "price_moba", "price_opt", "price_base", "price_card",
                            "price_super_opt", "prices_locked", "purchase_price")
                mp_fields = ("sku", "price", "discount_price", "our_base", "our_card", "our_opt",
                             "our_super_opt", "price_source", "override_opt", "override_base",
                             "override_super_opt", "moba_article", "link", "url", "parsed_at")
                before.append({"sku": g["sku"], "mode": mode,
                               "product": _snapshot(p, p_fields),
                               "moba_price": _snapshot(mp, [x for x in mp_fields if hasattr(mp, x)] if mp else ())})
                if mode == "already":
                    continue
                changed.append(g["sku"])
                if dry_run:
                    continue
                if mp is None:
                    mp = MobaPrice(sku=p.sku, name=p.name, price=_money(g["opt"]))
                    db.add(mp)
                opt = _money(g["opt"])
                retail = _money(g["retail"])
                p.price_opt = mp.our_opt = opt
                p.price_base = p.price_card = mp.our_base = mp.our_card = retail
                p.price_moba = mp.price = mp.discount_price = opt
                p.prices_locked = False
                mp.price_source = "moba"
                mp.override_base = mp.override_opt = mp.override_super_opt = None
                if hasattr(mp, "moba_article"):
                    mp.moba_article = g["moba_article"]
                mp.link = mp.url = g["moba_url"]
                mp.parsed_at = datetime.fromisoformat(batch["source_snapshot_at"])
                # No change to cost, SuperOPT, stocks, orders or other products.
            if dry_run:
                db.rollback()
                return {"status": "preview", "to_update": len(changed), "unchanged": 20-len(changed)}
            backup = folder / f"verified-moba-20-before-{stamp}.json"
            _persist(backup, {"batch_id": batch["batch_id"], "created_at": stamp,
                              "onec_document": batch["onec_document"], "before": before})
            db.flush()
            # These are the authoritative, approved site prices to publish.
            db.commit()
        except Exception:
            db.rollback()
            raise
    _persist(marker, {"batch_id": batch["batch_id"], "at": stamp, "applied": len(changed),
                      "unchanged": 20-len(changed), "before": backup.name})
    print(f"Verified Moba prices published: {len(changed)} changed, "
          f"{20-len(changed)} already current; 20 exact bindings checked")
    return {"status": "applied", "updated": len(changed), "unchanged": 20-len(changed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Perform the guarded, one-time publication")
    args = parser.parse_args()
    print(json.dumps(apply(dry_run=not args.apply), ensure_ascii=False))


if __name__ == "__main__":
    main()
