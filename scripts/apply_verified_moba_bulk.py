"""One-time, guarded publication for 980 EXACTLY verified Moba mappings.

Live 1C price documents 00-00000059 and 00-00000060 were posted and
read back before generating the manifest. A verified current 1C tariff is a
precondition: never compute arbitrary prices from fuzzy names at startup.
Only specific site selling prices, lock flags and supplier metadata may change.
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

MANIFEST = Path(__file__).resolve().parents[1] / "deploy/verified_moba_bulk_20261112.json"
FOLDER = Path("var/onec-sync")
MARKER = FOLDER / "verified-moba-bulk-20261112.done.json"


def money(v):
    return Decimal(str(v)) if v is not None else None


def save_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, default=str, indent=2).encode()
    with NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as f:
        temp = Path(f.name)
        os.chmod(temp, 0o600)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def original(p, m):
    p_fields = ("sku", "onec_id", "price_moba", "price_opt", "price_base",
                "price_card", "price_super_opt", "prices_locked", "purchase_price")
    m_fields = ("sku", "price", "discount_price", "our_base", "our_card", "our_opt",
                "our_super_opt", "price_source", "override_opt", "override_base",
                "override_super_opt", "moba_article", "link", "url", "parsed_at")
    return {
        "product": {k:getattr(p,k) for k in p_fields},
        "moba_price": {k:getattr(m,k) for k in m_fields if hasattr(m,k)} if m else None,
    }


def check(p, item):
    if p is None:
        return "product_missing"
    if p.sku != item["sku"] or p.onec_id != item["onec_id"] or p.is_active != 1:
        return "sku_guid_or_activity_changed"
    now = (money(p.price_opt), money(p.price_base))
    after = (money(item["opt"]), money(item["retail"]))
    before = (money(item["before_opt"]), money(item["before_retail"]))
    if not p.prices_locked and now == after:
        return "already_published"
    if p.prices_locked and now not in (before, after):
        return "site_price_modified"
    if not p.prices_locked:
        return "lock_removed_with_unexpected_price"
    cost = money(p.purchase_price)
    if cost and cost>0 and after[0] < cost*Decimal("1.10"):
        return "site_purchase_margin_conflict"
    super_price = money(p.price_super_opt)
    if super_price and super_price > after[0]:
        return "existing_superopt_above_new_opt"
    return "publish"


def run(*, apply=False, folder=FOLDER, manifest=MANIFEST):
    data=json.loads(manifest.read_text(encoding="utf-8"))
    goods=data.get("goods", [])
    count=len(goods)
    if data.get("batch_id")!="moba-verified-20261112-1c-price-60-and-current":
        raise ValueError("Unrecognized approved Moba price batch")
    if not 900<=count<=1000:
        raise ValueError("Unexpected number of reviewed source matches")
    if (len(set(x["sku"] for x in goods))!=count
        or len(set(x["onec_id"] for x in goods))!=count
        or len(set(x["moba_article"] for x in goods))!=count):
        raise ValueError("Duplicate SKU, 1C identity or Moba article")
    if not all(x["moba_url"].startswith("https://moba.ru/catalog/") and
               money(x["opt"]) > 0 and money(x["retail"]) > 0 for x in goods):
        raise ValueError("Invalid reviewed Moba card/price")
    marker=folder/MARKER.name
    if marker.is_file():
        info=json.loads(marker.read_text())
        print("Approved Moba bulk already published",info.get("updated",0))
        return info
    now=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ids=[x["sku"] for x in goods]
    changed=[];skipped=[];before=[];already=0
    with SessionLocal() as db:
        try:
            products={p.sku:p for p in db.scalars(select(Product).where(Product.sku.in_(ids)).order_by(Product.sku).with_for_update())}
            supplier={m.sku:m for m in db.scalars(select(MobaPrice).where(MobaPrice.sku.in_(ids)).order_by(MobaPrice.sku).with_for_update())}
            for item in goods:
                sku=item["sku"]
                p=products.get(sku)
                state=check(p,item)
                if state=="already_published":
                    already+=1
                    continue
                if state!="publish":
                    skipped.append({"sku":sku,"reason":state})
                    continue
                changed.append(sku)
                m=supplier.get(sku)
                before.append({"sku":sku,**original(p,m)})
                if not apply:
                    continue
                if m is None:
                    m=MobaPrice(sku=p.sku,name=p.name,price=money(item["opt"]))
                    db.add(m)
                opt=money(item["opt"])
                retail=money(item["retail"])
                p.price_opt=m.our_opt=opt
                p.price_base=p.price_card=m.our_base=m.our_card=retail
                p.price_moba=m.price=m.discount_price=opt
                p.prices_locked=False
                m.price_source="moba"
                m.override_opt=m.override_base=m.override_super_opt=None
                if hasattr(m,"moba_article"):
                    m.moba_article=item["moba_article"]
                m.link=m.url=item["moba_url"]
                m.parsed_at=datetime.fromisoformat(data["source_snapshot_at"])
            report={"status":"preview" if not apply else "applied",
                    "batch_id":data["batch_id"],"reviewed":count,
                    "updated":len(changed),"already":already,
                    "skipped":len(skipped),"skipped_reasons":skipped}
            if not apply:
                db.rollback()
                print(json.dumps({k:v for k,v in report.items() if k!="skipped_reasons"},ensure_ascii=False),flush=True)
                return report
            # If the site changed so much that the baseline is no longer the same,
            # do not publish an accidental mass write.
            if len(changed)+already<900:
                raise ValueError("Too many site price conflicts: batch aborted")
            backup=folder/f"verified-moba-bulk-before-{now}.json"
            save_private(backup,{"at":now,"batch_id":data["batch_id"],
                                 "1c_documents":data["proof_1c_documents"],
                                 "rows":before,"skipped":skipped})
            db.flush()
            db.commit()
        except Exception:
            db.rollback()
            raise
    report["before_backup"]=backup.name
    report["completed_at"]=now
    save_private(marker,report)
    print(json.dumps({k:v for k,v in report.items() if k!="skipped_reasons"},ensure_ascii=False),flush=True)
    return report


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--apply",action="store_true")
    opts=p.parse_args()
    run(apply=opts.apply)


if __name__=="__main__":
    main()
