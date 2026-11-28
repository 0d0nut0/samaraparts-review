"""Protective glass selling prices come directly from 1C, independently of competitors."""
import re
from decimal import Decimal
from app.services.competitive_pricing import locked
from app.services.pricing import _positive


def protective_glass(name, category=''):
    if re.search(r'переклей|основной камеры|стекло камеры|oca', name, re.I):
        return False
    return bool(re.search(r'защитн.{0,25}(?:ст[её]кл|линз)|бронестекл', name + ' ' + category, re.I)
                or ('стекл' in name.casefold() and re.search(r'remax|breaking|hoco', name, re.I)))


def import_glass_prices(product, listing, prices):
    changes, blocked = {}, []
    for tier, field, mp_field, key in [('retail','price_base','our_base','base'),
                                     ('wholesale','price_opt','our_opt','opt')]:
        value = _positive(prices.get(tier))
        if value is None:
            continue
        value = Decimal(str(value))
        if locked(product, tier):
            if getattr(product, field) != value or getattr(listing, mp_field) != value:
                blocked.append(tier)
            continue
        if getattr(product, field) != value or getattr(listing, mp_field) != value:
            changes[tier] = str(value)
        setattr(product, field, value)
        setattr(listing, mp_field, value)
        setattr(listing, 'override_' + key, value)
        setattr(listing, 'onec_seen_' + key, value)
        if tier == 'retail':
            product.price_card = listing.our_card = value
    if changes:
        listing.price_source = 'onec'
    return changes, blocked
