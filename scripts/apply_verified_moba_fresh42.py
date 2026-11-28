"""Guarded publication of 42 EXACT Moba matches read back from live 1C.

20 existing verified source products have a new green supplier price, 22
additional display exact matches had no selling price. For each SKU, publish
only if its original site values, 1C GUID, and source identity still match.
Conflicts are skipped; stocks, cost, orders, and SuperOPT are untouched.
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
from app.models import MobaPrice, Product

MANIFEST=Path(__file__).resolve().parents[1]/'deploy/verified_moba_fresh_prices_20261112.json'
STORAGE=Path('var/onec-sync')
DONE='verified-moba-fresh42-20261112.done.json'


def money(v):
    return Decimal(str(v)) if v is not None else None


def backup(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile(dir=path.parent,prefix=path.name,delete=False) as f:
        tmp=Path(f.name);os.chmod(tmp,0o600)
        f.write(json.dumps(data,ensure_ascii=False,indent=2,default=str).encode())
        f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)


def decide(item,p,m):
    if p is None or p.onec_id!=item['guid'] or p.sku!=item['sku'] or p.is_active!=1:
        return 'site_sku_guid_inactive'
    target=(money(item['new_opt']),money(item['new_retail']))
    old=(money(item['old_site_opt']),money(item['old_site_retail']))
    current=(money(p.price_opt),money(p.price_base))
    if current==target and not p.prices_locked:
        return 'already_published'
    if item['source']=='moba_price_change':
        if p.prices_locked or current!=old:
            return 'site_old_sale_price_or_lock_changed'
        if m is None or m.price_source!='moba' or (m.link!=item['moba_url'] and m.url!=item['moba_url']):
            return 'saved_supplier_source_changed'
    elif item['source']=='moba_new_exact_display':
        if p.price_opt is not None or p.price_base is not None:
            return 'new_product_now_has_manual_price'
    else:
        return 'source_unknown'
    cost=money(p.purchase_price)
    super_price=money(p.price_super_opt)
    if cost and target[0]<cost*Decimal('1.10'):
        return 'purchase_margin_conflict'
    if super_price and super_price>target[0]:
        return 'existing_superopt_higher_than_opt'
    return 'apply'


def publish(*,apply=False,folder=STORAGE,manifest=MANIFEST):
    data=json.loads(manifest.read_text())
    goods=data['goods']
    if data.get('batch_id')!='moba-fresh-20261112-42' or data.get('1c_price_document')!='00-00000061':
        raise ValueError('Unexpected live-1C-verified Moba batch')
    if len(goods)!=42 or len(set(x['sku'] for x in goods))!=42 or len(set(x['guid'] for x in goods))!=42 or len(set(x['moba_article'] for x in goods))!=42:
        raise ValueError('Supplier/1C identity collision')
    if any(money(x['new_opt'])<=0 or money(x['new_retail'])<=0 or
           not x['moba_url'].startswith('https://moba.ru/catalog/') for x in goods):
        raise ValueError('Unverified supplier price or card')
    if sum(x['source']=='moba_price_change' for x in goods)!=20 or sum(x['source']=='moba_new_exact_display' for x in goods)!=22:
        raise ValueError('Unexpected breakdown of approved price updates')
    marker=folder/DONE
    if marker.is_file():
        info=json.loads(marker.read_text())
        print('Verified 42 Moba price corrections already applied',flush=True)
        return info
    now=datetime.now().strftime('%Y%m%dT%H%M%S')
    changed=[];skipped=[];before=[];already=0
    with SessionLocal() as db:
        try:
            ids=[x['sku'] for x in goods]
            products={p.sku:p for p in db.scalars(select(Product).where(Product.sku.in_(ids)).order_by(Product.sku).with_for_update())}
            mprices={m.sku:m for m in db.scalars(select(MobaPrice).where(MobaPrice.sku.in_(ids)).order_by(MobaPrice.sku).with_for_update())}
            for r in goods:
                p=products.get(r['sku']);m=mprices.get(r['sku'])
                status=decide(r,p,m)
                if status=='already_published':already+=1;continue
                if status!='apply':
                    skipped.append({'sku':r['sku'],'reason':status})
                    continue
                before.append({'sku':r['sku'],'old_opt':p.price_opt,'old_retail':p.price_base,
                               'old_card':p.price_card,'old_lock':p.prices_locked,
                               'old_cost':p.purchase_price,'old_super':p.price_super_opt,
                               'old_supplier_price':m.our_opt if m else None,
                               'old_supplier_link':m.link if m else None,
                               'old_source':m.price_source if m else None})
                changed.append(r['sku'])
                if not apply:continue
                if m is None:
                    m=MobaPrice(sku=p.sku,name=p.name,price=money(r['new_opt']))
                    db.add(m)
                opt,retail=money(r['new_opt']),money(r['new_retail'])
                p.price_opt=m.our_opt=opt
                p.price_base=p.price_card=m.our_base=m.our_card=retail
                p.price_moba=m.price=m.discount_price=opt
                p.prices_locked=False
                m.price_source='moba'
                m.override_opt=m.override_base=m.override_super_opt=None
                if hasattr(m,'moba_article'):m.moba_article=r['moba_article']
                m.link=m.url=r['moba_url']
                m.parsed_at=datetime.fromisoformat(data['source_snapshot_at'])
            result={'updated':len(changed),'already':already,'skipped':skipped}
            if not apply:
                db.rollback();return result
            if len(changed)+already<38:
                raise ValueError('Too many conflicts with current live site; abort')
            path=folder/f'before-moba-fresh42-{now}.json'
            backup(path,{'batch_id':data['batch_id'],'1c_document':data['1c_price_document'],
                         'fresh_snapshot':data['source_snapshot_at'],
                         'old_rows':before,'skipped':skipped})
            db.flush();db.commit()
        except Exception:
            db.rollback()
            raise
    result['backup']=path.name
    backup(marker,result)
    print('FRESH_MOBA_42_RESULT',json.dumps(result,ensure_ascii=False),flush=True)
    return result


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--apply',action='store_true')
    args=p.parse_args()
    print(json.dumps(publish(apply=args.apply),ensure_ascii=False))


if __name__=='__main__':
    main()
