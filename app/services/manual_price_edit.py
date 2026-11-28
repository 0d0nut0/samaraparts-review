"""Shared calculation for a read-only preview and its explicit application."""
import hashlib
import json
from types import SimpleNamespace
from app.services.pricing import assign_prices, reference_prices

PRODUCT_FIELDS = ('wholesale_locked', 'retail_locked', 'sku', 'name', 'purchase_price', 'prices_locked', 'price_base',
                  'price_card', 'price_opt', 'price_super_opt')
PRICE_FIELDS = ('price', 'price_source', 'override_base', 'override_opt',
                'override_super_opt', 'our_base', 'our_card', 'our_opt', 'our_super_opt',
                'moba_article', 'discount_price', 'parsed_at')


def fingerprint(product, mp):
    state = [[str(getattr(product, f, None)) for f in PRODUCT_FIELDS],
             [str(getattr(mp, f, None)) for f in PRICE_FIELDS] if mp else None]
    return hashlib.sha256(json.dumps(state, ensure_ascii=False).encode('utf-8')).hexdigest()


def apply_values(product, mp, values):
    from app.config import settings
    from datetime import datetime, timezone, timedelta
    stamp = getattr(mp, 'parsed_at', None)
    if stamp is not None and stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if (getattr(mp, 'moba_article', None) and mp.price_source == 'moba' and stamp is not None
            and timedelta(0) <= datetime.now(timezone.utc)-stamp <= timedelta(hours=24)):
        for field, value in values.items():
            setattr(mp, 'override_' + field, value)
        product.prices_locked = False
        return
    if not settings.MOBA_AUTO_PRICING_ENABLED:
        # Explicit site/1C values only. Never synthesize a different tariff from
        # stale Moba data when an administrator edits one of the three prices.
        for field, mp_col, product_col in (
            ('base', 'our_base', 'price_base'), ('opt', 'our_opt', 'price_opt'),
            ('super_opt', 'our_super_opt', 'price_super_opt'),
        ):
            value = values[field]
            setattr(mp, 'override_' + field, value)
            setattr(mp, mp_col, value)
            setattr(product, product_col, value)
        mp.our_card = product.price_card = values['base']
        mp.price_source = 'manual' if any(v is not None for v in values.values()) else 'unknown'
        product.prices_locked = any(v is not None for v in values.values())
        return
    automatic = reference_prices(values['opt'] or mp.price, purchase_price=product.purchase_price)
    for field, mp_col, product_col in (
        ('base', 'our_base', 'price_base'), ('opt', 'our_opt', 'price_opt'),
        ('super_opt', 'our_super_opt', 'price_super_opt'),
    ):
        if getattr(mp, 'override_' + field, None) is not None and values[field] is None and automatic[field] is None:
            setattr(mp, mp_col, None)
            setattr(product, product_col, None)
    for field, value in values.items():
        setattr(mp, 'override_' + field, value)
    if any(v is not None for v in values.values()):
        mp.price_source = 'manual'
        product.prices_locked = True
    elif mp.price_source == 'manual':
        mp.price_source = 'unknown'
        product.prices_locked = False
    assign_prices(mp, product, reference_prices(mp.price, purchase_price=product.purchase_price), manual=True)


async def persist_fallback(db, product, opt):
    from datetime import datetime, timezone
    from app.models import ProductPriceEvidence
    from app.services.price_policy import load_policies
    saved = await db.get(ProductPriceEvidence, product.sku)
    policy = dict(saved.evidence or {}) if saved else dict(load_policies().get(product.sku) or {})
    if saved is None:
        saved = ProductPriceEvidence(sku=product.sku, barcode=product.barcode or None,
                                     moba_sku=policy.get('moba_sku'))
        db.add(saved)
    saved.batch_id = 'manual-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    saved.pricing_mode = 'moba' if saved.moba_sku else 'manual'
    saved.evidence = {**policy, 'sku':product.sku, 'onec_id':product.onec_id,
                      'fallback':dict(opt=str(opt), source='manual', approved_at=datetime.now(timezone.utc).isoformat()) if opt else None}


def preview(product, mp, values):
    p = SimpleNamespace(**{f: getattr(product, f, None) for f in PRODUCT_FIELDS})
    price = SimpleNamespace(**{f: getattr(mp, f, None) for f in PRICE_FIELDS}) if mp else SimpleNamespace(
        **{f: None for f in PRICE_FIELDS})
    if mp is None:
        price.price, price.price_source = 0, 'unknown'
    apply_values(p, price, values)
    return p


def backup_before_edit(product, mp, values):
    from datetime import datetime, timezone
    from pathlib import Path
    from run_onec_sync import save_private
    folder = Path('var/onec-sync')
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    save_private(folder / f'before-manual-site-{stamp}.json', dict(
        product={f: getattr(product, f, None) for f in PRODUCT_FIELDS},
        prices={f: getattr(mp, f, None) for f in PRICE_FIELDS} if mp else None,
        requested=values))
