"""Read 1C selling prices and publish unlocked protective-glass tiers only."""
import json, os
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import select
from app.config import settings
from app.database import SessionLocal
from app.models import Product, MobaPrice, Category
from app.services.onec_odata import OneCClient
from app.services.onec_lock import sync_lock
from app.services.onec_glass_prices import protective_glass, import_glass_prices
from run_onec_sync import save_private


def run():
    os.umask(0o077)
    folder = Path('var/competitive-prices'); folder.mkdir(parents=True, exist_ok=True)
    with sync_lock(), SessionLocal() as db:
        c = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
        try:
            kinds = c.price_types()
            types = {}
            for tier, names in [('retail',('Розница','Розничная')),('wholesale',('ОПТ','Оптовая'))]:
                found = [r for r in kinds if r['Description'] in names]
                if len(found) != 1: raise ValueError('Неоднозначный тариф 1С')
                types[tier] = found[0]['Ref_Key']
            current = c.current_prices()
            cats = {x.id:x for x in db.scalars(select(Category))}
            listings = {x.sku:x for x in db.scalars(select(MobaPrice).with_for_update())}
            backup, updates, blocked, assessed = [], [], [], 0
            for p in db.scalars(select(Product).where(Product.is_active==1).with_for_update()):
                cat, names, seen = cats.get(p.category_id), [], set()
                while cat and cat.id not in seen:
                    seen.add(cat.id); names.append(cat.name); cat = cats.get(cat.parent_id)
                if not protective_glass(p.name, ' '.join(names)): continue
                assessed += 1
                mp = listings.get(p.sku)
                if not p.onec_id or mp is None: continue
                before = dict(sku=p.sku, product={k:getattr(p,k) for k in ('price_base','price_card','price_opt')},
                    listing={k:getattr(mp,k) for k in ('our_base','our_card','our_opt','override_base','override_opt','onec_seen_base','onec_seen_opt','price_source')})
                prices = {t:current.get((p.onec_id,k),{}).get('Цена') for t,k in types.items()}
                changed, closed = import_glass_prices(p, mp, prices)
                after = dict(sku=p.sku, product={k:getattr(p,k) for k in before['product']},
                    listing={k:getattr(mp,k) for k in before['listing']})
                if before != after: backup.append(before)
                if changed: updates.append(dict(sku=p.sku,prices=changed))
                if closed: blocked.append(dict(sku=p.sku,tiers=closed))
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
            save_private(folder / ('glass-backup-'+stamp+'.json'),backup)
            db.commit()
            result = dict(time=stamp, assessed=assessed, updated=len(updates),changes=updates,locked_conflicts=blocked)
            save_private(folder/'glass-latest.json',result)
            return result
        finally: c.close()


if __name__ == '__main__':
    print(json.dumps(run(),ensure_ascii=False))
