"""One-time publication of 12 missing site prices already verified in live 1C.

Only active, exactly GUID-matched products with *both* selling prices absent
may be filled. Existing prices, manually reviewed goods, stocks and purchases
are not overwritten.
"""
import argparse
import json
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import select
from app.database import SessionLocal
from app.models import Product, MobaPrice

MANIFEST = Path(__file__).resolve().parents[1] / 'deploy/verified_moba_missing_prices_20261112.json'
FOLDER = Path('var/onec-sync')
DONE = 'verified-moba-12-new-prices-20261112.done.json'


def amount(v):
    return Decimal(str(v)) if v is not None else None


def save_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=path.name, delete=False) as f:
        tmp=Path(f.name)
        os.chmod(tmp,0o600)
        f.write(json.dumps(data,ensure_ascii=False,indent=2,default=str).encode('utf8'))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp,path)


def publish(*, apply=False, folder=FOLDER, manifest=MANIFEST):
    doc=json.loads(manifest.read_text())
    goods=doc['goods']
    if doc.get('batch_id')!='moba-verified-12-new-prices-20261112' or len(goods)!=12:
        raise ValueError('Incorrect verified 1C source')
    if len({r['sku'] for r in goods})!=12 or len({r['guid'] for r in goods})!=12 or len({r['moba_article'] for r in goods})!=12:
        raise ValueError('Duplicate product identity')
    marker=folder/DONE
    if marker.is_file():
        return json.loads(marker.read_text())
    changes=[];skip=[];before=[]
    with SessionLocal() as db:
        try:
            names=[x['sku'] for x in goods]
            products={p.sku:p for p in db.scalars(select(Product).where(Product.sku.in_(names)).order_by(Product.sku).with_for_update())}
            moba={m.sku:m for m in db.scalars(select(MobaPrice).where(MobaPrice.sku.in_(names)).order_by(MobaPrice.sku).with_for_update())}
            for r in goods:
                sku=r['sku']
                p=products.get(sku)
                opt=amount(r['moba_discountPrice'])
                retail=amount(r['retail'])
                if p is None or p.onec_id!=r['guid'] or p.is_active!=1:
                    skip.append((sku,'identity_or_activity_changed'));continue
                if not (r['moba_url'].startswith('https://moba.ru/catalog/') and opt>0 and retail>0):
                    skip.append((sku,'bad_source'));continue
                if p.price_opt is not None or p.price_base is not None:
                    # An administrator could have entered a price while we were working.
                    if amount(p.price_opt)==opt and amount(p.price_base)==retail and not p.prices_locked:
                        continue
                    skip.append((sku,'already_priced_or_manually_changed'));continue
                cost=amount(p.purchase_price)
                sup=amount(p.price_super_opt)
                if (cost and opt<cost*Decimal('1.10')) or (sup and sup>opt):
                    skip.append((sku,'margin_or_superopt_conflict'));continue
                mp=moba.get(sku)
                before.append({'sku':sku,'product':{'opt':p.price_opt,'retail':p.price_base,'locked':p.prices_locked,
                    'cost':p.purchase_price,'super_opt':p.price_super_opt},
                    'moba':{'opt':mp.our_opt,'retail':mp.our_base,'source':mp.price_source} if mp else None})
                changes.append(sku)
                if not apply:continue
                if mp is None:
                    mp=MobaPrice(sku=sku,name=p.name,price=opt)
                    db.add(mp)
                p.price_opt=mp.our_opt=opt
                p.price_base=p.price_card=mp.our_base=mp.our_card=retail
                p.price_moba=mp.price=mp.discount_price=opt
                p.prices_locked=False
                mp.price_source='moba'
                mp.override_opt=mp.override_base=mp.override_super_opt=None
                if hasattr(mp,'moba_article'):mp.moba_article=r['moba_article']
                mp.link=mp.url=r['moba_url']
                mp.parsed_at=datetime.fromisoformat(doc['source_snapshot_at'])
            if not apply:
                db.rollback()
                return {'preview':len(changes),'skipped':skip}
            if len(changes)<10:
                raise ValueError('Insufficient reviewed unpriced goods; abort')
            now=datetime.now().strftime('%Y%m%dT%H%M%S')
            backup=folder/f'before-moba-missing-12-{now}.json'
            save_private(backup,{'batch':doc['batch_id'],'rows':before,'skipped':skip})
            db.flush();db.commit()
        except Exception:
            db.rollback()
            raise
    result={'applied':len(changes),'skipped':skip,'backup':backup.name}
    save_private(marker,result)
    print('VERIFIED_MOBA_MISSING_PRICES',json.dumps(result,ensure_ascii=False),flush=True)
    return result


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--apply',action='store_true')
    x=p.parse_args()
    print(json.dumps(publish(apply=x.apply),ensure_ascii=False))


if __name__=='__main__':
    main()
