"""Resolve selling prices for existing PARTS identities in one transaction."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import json

from sqlalchemy import select

from app.models import Product, MobaPrice, ProductPriceEvidence
from app.services.price_matching import PriceMatcher
from app.services.price_policy import (load_policies, checked_binding, collision_skus,
                                       source_decision, validate_snapshot)
from app.services.price_center import article_index
from app.services.pricing import _positive, reference_prices, assign_prices, breaking_prices, existing_super_opt


def sync_snapshot(db, snapshot, *, apply=False, aliases=None, policies=None,
                  verified_costs=None, require_fresh=False, allow_fallback=False, excluded_skus=()):
    if snapshot is None and allow_fallback:
        snapshot = dict(complete=True, products=[], fetched_at=None, errors=[])
    elif require_fresh:
        validate_snapshot(snapshot)
    if snapshot.get('complete') is not True or snapshot.get('errors') or (not snapshot.get('products') and not allow_fallback):
        raise ValueError('Неполный снимок Moba: цены не меняются')
    products = list(db.scalars(select(Product)))
    prices = {m.sku: m for m in db.scalars(select(MobaPrice))}
    evidence = {e.sku: e for e in db.scalars(select(ProductPriceEvidence))}
    policies = load_policies() if policies is None else policies
    configured = bool(policies)
    index = article_index(snapshot)
    matcher = PriceMatcher(snapshot['products'])
    names_path = Path('deploy/catalog_source_names.json')
    source_names = json.loads(names_path.read_text(encoding='utf-8')) if names_path.is_file() else {}
    known_owners = {row['moba_sku']:sku for sku,row in policies.items() if row.get('moba_sku')}
    known_owners.update({row.moba_sku:row.sku for row in evidence.values() if row.moba_sku})
    from app.services.catalog_aliases import catalog_aliases
    alias_map = {**catalog_aliases(products), **(aliases or {})}
    bindings, approved_binding = {}, {}
    for p in products:
        policy = dict(policies.get(p.sku) or {})
        saved = evidence.get(p.sku)
        # Only an existing manifest/evidence article is an approved link.
        # Newly inferred name matches must not unlock historical manual prices.
        approved_binding[p.sku] = bool(policy.get('moba_sku') or (saved and saved.moba_sku))
        if saved:
            approved = saved.evidence
            policy.update(sku=p.sku, onec_id=approved.get('onec_id') or p.onec_id, barcode=saved.barcode)
            if saved.moba_sku:
                policy.update(sku=p.sku, onec_id=approved.get('onec_id'), barcode=saved.barcode,
                              moba_sku=saved.moba_sku, moba_name=approved.get('moba_name'),
                              moba_url=approved.get('moba_url'))
            if approved.get('fallback'):
                policy['fallback'] = approved['fallback']
        if policy:
            checked_binding(p, policy)
        # An existing binding can only be renewed explicitly after identity loss.
        if not policy.get('moba_sku') and not policy.get('matching_review'):
            historical = source_names.get(p.onec_id, {})
            original = historical.get('original', p.name) if historical.get('display') == p.name else p.name
            hit = matcher.strict_match(original) if configured else matcher.match({**alias_map.get(p.sku, {}), 'name': original})
            if hit.product and hit.product.get('link'):
                src = hit.product
                from app.services.price_matching import identity_conflicts
                if known_owners.get(src['article'], p.sku) == p.sku and not identity_conflicts(p.name, src['name']):
                    policy.update(sku=p.sku, onec_id=p.onec_id, moba_sku=src['article'],
                                  moba_name=src['name'], moba_url=src['link'], match_reason=hit.reason)
        bindings[p.sku] = policy
    collisions = collision_skus(bindings)
    result = []
    for p in products:
        mp, policy = prices.get(p.sku), bindings[p.sku]
        # Manual approval evidence is SKU-specific, not the saved row left
        # over from the earlier binding pass for the last product.
        saved = evidence.get(p.sku)
        if p.sku in excluded_skus:
            result.append(dict(sku=p.sku, onec_id=p.onec_id, name=p.name, status='superopt_requires_cost',
                               warnings=['existing_onec_superopt_without_verified_cost']))
            continue
        cost = (_positive(verified_costs.get(p.onec_id, {}).get('cost')) if verified_costs is not None
                else _positive(p.purchase_price))
        cost_record = verified_costs.get(p.onec_id, {}) if verified_costs is not None else {}
        cost_evidence = dict(cost=str(cost), document=cost_record.get('document'), date=cost_record.get('date')) if cost else None
        if p.sku in collisions:
            result.append(dict(sku=p.sku, onec_id=p.onec_id, name=p.name, status='binding_collision', warnings=['moba_article_owned_by_multiple_skus']))
            continue
        # A saved, deliberately approved manual lock is different from a
        # legacy automatic lock. Never reprice it from a stale manifest.
        if saved is not None and saved.pricing_mode == 'manual' and p.prices_locked:
            result.append(dict(sku=p.sku, onec_id=p.onec_id, name=p.name,
                               status='owner_manual_protected', warnings=['explicit_manual_price_locked']))
            continue
        if p.prices_locked and not approved_binding[p.sku]:
            result.append(dict(sku=p.sku, onec_id=p.onec_id, name=p.name,
                               status='unbound_lock_protected',
                               warnings=['locked_without_preapproved_supplier_binding']))
            continue
        decision = source_decision(p, mp, policy, index, cost=cost)
        values = decision['values']
        # An OPT below available purchase cost +10% must not overwrite current prices.
        unsafe = 'opt_below_purchase_plus_10' in decision['warnings']
        if apply and unsafe:
            decision['status'] = 'unsafe_price_blocked'
            decision['warnings'].append('price_publication_blocked')
        # The owner manifest defines fallback explicitly for production SKUs.
        if not policy and not configured and decision['status'] == 'unresolved':
            if p.prices_locked:
                result.append(dict(sku=p.sku, onec_id=p.onec_id, name=p.name, status='locked'))
                continue
            values = breaking_prices(p) or reference_prices(None, purchase_price=cost)
            decision['status'] = 'cost_plus_22' if values['opt'] else 'needs_cost'
        private_super = existing_super_opt(p, mp)
        if private_super is not None:
            values = {**values, 'super_opt': private_super}
        result.append(dict(sku=p.sku, onec_id=p.onec_id, name=p.name,
                           status=decision['status'], cost=str(cost) if cost else None,
                           reference=str(values['opt']) if values['opt'] else None,
                           moba_sku=policy.get('moba_sku'), moba_url=policy.get('moba_url'),
                           warnings=decision['warnings'],
                           purchase_evidence=cost_evidence,
                           **{k: str(v) if v is not None else None for k, v in values.items()}))
        if not apply or unsafe:
            continue
        if mp is None:
            mp = MobaPrice(sku=p.sku, name=p.name, price=0)
            db.add(mp)
        if values['opt'] is None:
            # Keep unresolved values available for explicit reconciliation.
            continue
        if decision['status'] == 'moba':
            src = decision['source']
            assign_prices(mp, p, values, confirmed_moba=True)
            mp.price = p.price_moba = mp.discount_price = values['opt']
            mp.moba_article = policy['moba_sku']
            mp.link = mp.url = 'https://moba.ru' + src['link'] if src['link'].startswith('/') else src['link']
            mp.parsed_at = datetime.fromisoformat(snapshot['fetched_at']) if snapshot.get('fetched_at') else datetime.now(timezone.utc)
        else:
            p.price_opt = mp.our_opt = values['opt']
            p.price_base = p.price_card = mp.our_base = mp.our_card = values['base']
            p.price_super_opt = mp.our_super_opt = values['super_opt']
            p.prices_locked = decision['locked']
            mp.price_source = decision['status']
        if policy:
            saved = evidence.get(p.sku)
            if saved is None:
                saved = ProductPriceEvidence(sku=p.sku, batch_id='policy-20261111')
                db.add(saved)
            saved.barcode = policy.get('barcode') or None
            saved.moba_sku = policy.get('moba_sku') or None
            saved.pricing_mode = 'moba' if saved.moba_sku else 'manual'
            saved.evidence = {**policy, 'moba_at': snapshot.get('fetched_at') if decision['status'] == 'moba' else policy.get('moba_at'),
                              'source_checked_at':snapshot.get('fetched_at'),
                              'purchase_evidence':cost_evidence,
                              'active_source': decision['status'], 'warnings': decision['warnings'],
                              'prices': {k: str(v) if v is not None else None for k, v in values.items()}}
    return dict(fetched_at=snapshot.get('fetched_at'),
                policy='Moba discountPrice > approved Excel > reserve OPT',
                summary=dict(Counter(r['status'] for r in result)), products=result)
