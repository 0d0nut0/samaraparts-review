"""Price-source decisions shared by catalogue refresh and evidence imports."""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from app.services.price_center import article_index, card_url
from app.services.pricing import _positive, reference_prices


MANIFEST = Path('deploy/price_policies.json')


def validate_snapshot(snapshot, *, now=None, max_age_hours=24):
    now = now or datetime.now(timezone.utc)
    try:
        stamp = datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00'))
        valid_age = stamp.utcoffset() == timedelta(0) and timedelta(0) <= now - stamp <= timedelta(hours=max_age_hours)
    except (KeyError, TypeError, ValueError, AttributeError):
        valid_age = False
    if not valid_age or snapshot.get('complete') is not True or snapshot.get('errors') or not snapshot.get('products'):
        raise ValueError('Нужен полный свежий снимок Moba с датой UTC')
    return snapshot


def load_policies(path=MANIFEST):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('version') != 1:
        raise ValueError('Неизвестная версия правил цен')
    rows = data['products']
    for key in ('sku', 'onec_id', 'moba_sku'):
        counts = Counter(r.get(key) for r in rows if r.get(key))
        if any(count > 1 for count in counts.values()):
            raise ValueError('Коллизия в правилах цен: ' + key)
    return {r['sku']: r for r in rows}


def checked_binding(product, policy):
    if not policy:
        return None
    if policy.get('sku') != product.sku or policy.get('onec_id') != product.onec_id:
        raise ValueError('Изменилась связь SKU/GUID 1С: ' + product.sku)
    expected_barcode = policy.get('barcode')
    if expected_barcode and expected_barcode != getattr(product, 'barcode', None):
        raise ValueError('Изменился штрихкод: ' + product.sku)
    return policy


def supplier_record(policy, index):
    if policy.get('identity_review'):
        return None, 'binding_identity_review_required'
    rows = index.get(policy.get('moba_sku'), [])
    if len(rows) != 1:
        return None, 'moba_article_missing_or_duplicate'
    row = rows[0]
    try:
        if card_url(row.get('link')) != card_url(policy.get('moba_url')):
            return None, 'moba_url_changed'
    except ValueError:
        return None, 'moba_url_invalid'
    # A changed model/name needs renewed proof even when the article was reused.
    if row.get('name') != policy.get('moba_name'):
        return None, 'moba_identity_changed'
    green = _positive(row.get('discountPrice'))
    if green is None:
        return None, 'moba_green_missing'
    if green != green.to_integral_value():
        return None, 'moba_green_not_whole'
    return row, None


def source_decision(product, mp, policy, index, *, cost=None):
    """Moba always wins for an evidenced binding, including under an old lock."""
    issue, source = None, None
    if policy and policy.get('moba_sku'):
        source, issue = supplier_record(policy, index)
    fallback = (policy or {}).get('fallback') or {}
    value = _positive(source.get('discountPrice')) if source else None
    mode = 'moba' if value else None
    if value is None:
        value = _positive(fallback.get('opt'))
        mode = fallback.get('source') if value else None
    if value is None and not policy and mp and _positive(getattr(mp, 'override_opt', None)):
        value, mode = _positive(mp.override_opt), 'manual'
    values = reference_prices(value, purchase_price=cost) if value else dict(base=None, card=None, opt=None, super_opt=None)
    warnings = []
    if issue:
        warnings.append(issue)
    if cost is None:
        warnings.append('verified_purchase_required')
    if value and cost and value < cost * Decimal('1.10'):
        warnings.append('opt_below_purchase_plus_10')
    return dict(status=mode or 'unresolved', values=values, source=source,
                locked=bool(mode in ('excel', 'manual')), warnings=warnings)


def collision_skus(bindings):
    owners = defaultdict(set)
    for sku, binding in bindings.items():
        if binding.get('moba_sku'):
            owners[binding['moba_sku']].add(sku)
    return {sku for skus in owners.values() if len(skus) > 1 for sku in skus}
