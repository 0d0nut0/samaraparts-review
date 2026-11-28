"""One-time guard to fill six missing site price pairs from VERIFIED existing 1C tariffs.

These six items do not have a confirmed Moba identity; keep manual locks
in place. Never alter an already priced SKU or change cost, stocks or orders.
"""
import argparse
import json
import os
from decimal import Decimal
from pathlib import Path
from datetime import datetime
from tempfile import NamedTemporaryFile
from sqlalchemy import select
from app.database import SessionLocal
from app.models import Product, MobaPrice

MANIFEST=Path(__file__).resolve().parents[1]/'deploy/verified_1c_six_missing_site_20261112.json'
FOLDER=Path('var/onec-sync')
DONE='1c-existing-six-site-20261112.done.json'


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=path.name, delete=False) as fh:
        tmp=Path(fh.name);os.chmod(tmp,0o600)
        fh.write(json.dumps(payload,ensure_ascii=False,indent=2,default=str).encode())
        fh.flush();os.fsync(fh.fileno())
    os.replace(tmp,path)


def apply(*, publish=False, folder=FOLDER, manifest=MANIFEST):
    doc=json.loads(manifest.read_text())
    goods=doc.get('goods',[])
    if doc.get('batch_id')!='1c-existing-6-prices-site-20261112' or len(goods)!=6:
        raise ValueError('Unexpected 1C source list')
    if len({x['sku'] for x in goods})!=6 or len({x['guid'] for x in goods})!=6:
        raise ValueError('Conflicting SKU or GUID')
    marker=folder/DONE
    if marker.exists():
        print('Existing six 1C site prices already processed')
        return json.loads(marker.read_text())
    stamp=datetime.now().strftime('%Y%m%dT%H%M%S')
    changed=[];exceptions=[];before=[]
    with SessionLocal() as db:
        try:
            products={x.sku:x for x in db.scalars(select(Product).where(Product.sku.in_([x['sku'] for x in goods])).order_by(Product.sku).with_for_update())}
            mprices={x.sku:x for x in db.scalars(select(MobaPrice).where(MobaPrice.sku.in_([x['sku'] for x in goods])).order_by(MobaPrice.sku).with_for_update())}
            for item in goods:
                sku=item['sku'];p=products.get(sku);m=mprices.get(sku)
                opt,retail=Decimal(item['opt']),Decimal(item['retail'])
                if p is None or p.onec_id!=item['guid'] or p.is_active!=1:
                    exceptions.append((sku,'missing_guid_or_inactive'));continue
                if p.price_opt is not None or p.price_base is not None:
                    if p.price_opt==opt and p.price_base==retail:
                        continue
                    exceptions.append((sku,'site_price_changed'));continue
                if p.price_super_opt is not None or p.purchase_price is not None:
                    exceptions.append((sku,'other_site_price_or_purchase_present'));continue
                if opt<=0 or retail<=0 or retail<opt:
                    exceptions.append((sku,'invalid_tariff_values'));continue
                before.append({'sku':sku,'old_price_opt':p.price_opt,'old_price_retail':p.price_base,
                               'old_locked':p.prices_locked,'old_moba':m.price_source if m else None})
                changed.append(sku)
                if not publish:continue
                if m is None:
                    m=MobaPrice(sku=sku,name=p.name,price=opt)
                    db.add(m)
                p.price_opt=m.our_opt=opt
                p.price_base=p.price_card=m.our_base=m.our_card=retail
                # Explicitly keep a lock: this isn't an approved Moba supplier mapping.
                p.prices_locked=True
                m.price_source='onec_existing'
            if not publish:
                db.rollback()
                return {'preview':len(changed),'skipped':exceptions}
            if len(changed)<5:raise ValueError('Bulk stale: abort rather than overwrite')
            backup=folder/f'1c-existing-six-before-{stamp}.json'
            save(backup,{'previous':before,'skipped':exceptions,'batch':doc['batch_id']})
            db.flush();db.commit()
        except Exception:
            db.rollback();raise
    out={'updated':len(changed),'skipped':exceptions,'backup':backup.name}
    save(marker,out)
    print('PUBLISHED_EXISTING_1C_SIX',json.dumps(out,ensure_ascii=False))
    return out


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    print(json.dumps(apply(publish=args.apply),ensure_ascii=False))


if __name__=='__main__':
    main()
