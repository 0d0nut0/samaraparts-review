"""Единые цены ПАРТС в целых рублях с приоритетом подтверждённого Moba ОПТ."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, ROUND_CEILING
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import MobaPrice, Product

# Версия правил: поменялась — контейнер при запуске пересчитает цены по последнему снимку Moba
RULE = '2026-11-11-v4: verified Moba discountPrice > approved Excel > reserve OPT; retail=ceil10(opt*1.20); super=ceil10(max(opt*.90,verified_cost*1.15)); unknown cost has no SuperOPT'


def breaking_prices(product):
    """Breaking: cost +30% wholesale, cost +100% retail, rounded up to 10."""
    import re
    if not re.search(r'\b(?:breaking|breking)\b', getattr(product, 'name', '') or '', re.I):
        return None
    cost = _positive(product.purchase_price)
    if cost is None:
        return dict(base=None, card=None, opt=None, super_opt=None)
    opt = round_up_10(cost * Decimal('1.30'))
    retail = round_up_10(cost * 2)
    super_opt = round_up_10(max(opt * Decimal('0.90'), cost * Decimal('1.15')))
    return dict(base=retail, card=retail, opt=opt, super_opt=super_opt)


def round_money(value: Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)


def _positive(value) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() and number > 0 else None


def moba_wholesale(price, discount_price=None) -> Decimal | None:
    """Only Moba's explicit wholesale/loyalty price is a wholesale reference.

    The regular Moba price is retail. Missing wholesale falls back to a verified
    purchase cost in reference_prices, never to the supplier's retail price.
    """
    return _positive(discount_price)


def round_up_10(value: Decimal) -> Decimal:
    """Round up to the next ten rubles, including for Breaking prices."""
    return (Decimal(str(value)) / 10).quantize(Decimal('1'), rounding=ROUND_CEILING) * 10


def selling_price(value) -> Decimal | None:
    """Final selling unit price, without rewriting source prices or manual locks.

    Catalogue, cart, bot and new orders all use this same upward ten-ruble step.
    Stored supplier/purchase prices and historical order lines remain untouched.
    """
    amount = _positive(value)
    return round_up_10(amount) if amount is not None else None


def reference_prices(source, opt_coefficient=None, *, purchase_price=None) -> dict:
    """Moba OPT, or purchase +22% rounded upwards to ten when no matching source exists.

    Preserve integer Moba OPT; round derived prices upwards to tens, including SuperOPT,
    so its purchase margin can never fall below 15%. Without purchase
    cost SuperOPT remains unknown rather than asserting an unverified margin.
    """
    cost = _positive(purchase_price)
    value = _positive(source) or (round_up_10(cost * Decimal('1.22')) if cost else None)
    if value is None or round_money(value) <= 0:
        return dict(base=None, card=None, opt=None, super_opt=None)
    opt = round_money(value)
    retail = round_up_10(opt * Decimal('1.20'))
    super_opt = None
    if cost is not None:
        floor = (cost * Decimal('1.15')).quantize(Decimal('1'), rounding=ROUND_CEILING)
        super_opt = round_up_10(max(opt * Decimal('0.90'), floor))
    return dict(base=retail, card=retail, opt=opt, super_opt=super_opt)


def buyer_prices(mp, wholesale: bool, *, authenticated=False, pickup=False, price_type=None) -> dict:
    """Одобренный тариф аккаунта; способ доставки не меняет цену."""
    if getattr(mp, 'sp_source', None) and mp.sp_retail is not None:
        retail = selling_price(mp.sp_retail)
        value = selling_price(mp.sp_wholesale) if authenticated else retail
        return dict(price=value, card=value, regular_price=retail, pickup_price=value,
                    discount=False, wholesale=bool(authenticated),
                    price_type='wholesale' if authenticated else 'retail')
    base = _positive(mp.our_base)
    opt = _positive(mp.our_opt)
    super_opt = _positive(getattr(mp, 'our_super_opt', None))
    tier = 'super_wholesale' if authenticated and price_type == 'super_wholesale' else ('wholesale' if authenticated and wholesale else 'retail')
    value = base
    if tier == 'super_wholesale' and super_opt:
        value = super_opt
    elif tier in ('wholesale', 'super_wholesale') and opt:
        value, tier = opt, 'wholesale'
    else:
        tier = 'retail'
    value = selling_price(value)
    return dict(price=value, card=value, regular_price=selling_price(base),
                pickup_price=value, discount=False, wholesale=tier != 'retail', price_type=tier)


async def calculate_prices(db: AsyncSession, moba_price: MobaPrice, *, purchase_price=None) -> dict:
    if purchase_price is None and db is not None:
        purchase_price = (await db.execute(select(Product.purchase_price).where(Product.sku == moba_price.sku))).scalar_one_or_none()
    return reference_prices(moba_wholesale(moba_price.price, moba_price.discount_price), purchase_price=purchase_price)


def existing_super_opt(product, mp=None):
    """Keep the private tariff independent from regular OPT and retail."""
    return (_positive(getattr(mp, 'override_super_opt', None))
            or _positive(getattr(mp, 'our_super_opt', None))
            or _positive(getattr(product, 'price_super_opt', None)))


def assign_prices(mp, product, values, *, manual=False, confirmed_moba=False):
    """Keep auto-sync away from locked products; allow an explicit admin edit."""
    confirmed_moba = confirmed_moba or (not manual and getattr(mp, 'price_source', None) == 'moba'
                                        and bool(getattr(mp, 'moba_article', None)))
    if getattr(product, "prices_locked", False) and not manual and not confirmed_moba:
        return
    private_super = existing_super_opt(product, mp)
    if confirmed_moba:
        product.prices_locked = False
        mp.our_base = mp.our_card = product.price_base = product.price_card = values['base']
        mp.our_opt = product.price_opt = values['opt']
        mp.our_super_opt = product.price_super_opt = private_super or values['super_opt']
        mp.price_source = 'moba'
        return
    brand_values = breaking_prices(product) if not manual else None
    if brand_values is not None:
        mp.override_base = mp.override_opt = None
        mp.our_base = mp.our_card = product.price_base = product.price_card = brand_values['base']
        mp.our_opt = product.price_opt = brand_values['opt']
        mp.our_super_opt = product.price_super_opt = private_super or brand_values['super_opt']
        mp.price_source = 'breaking_cost'
        return
    manual_opt = _positive(getattr(mp, 'override_opt', None))
    if manual_opt is not None:
        values = reference_prices(manual_opt, purchase_price=getattr(product, 'purchase_price', None))
    retail = _positive(getattr(mp, 'override_base', None)) or values['base']
    opt = manual_opt or values['opt']
    super_opt = _positive(getattr(mp, 'override_super_opt', None)) or private_super or values['super_opt']
    if values['opt'] is None:
        # No Moba reference: an edit to one tier must not erase other tiers.
        retail = retail or _positive(mp.our_base) or _positive(product.price_base)
        opt = opt or _positive(mp.our_opt) or _positive(product.price_opt)
        super_opt = super_opt or _positive(mp.our_super_opt) or _positive(product.price_super_opt)
    retail = round_money(retail) if retail is not None else None
    opt = round_money(opt) if opt is not None else None
    super_opt = round_money(super_opt) if super_opt is not None else None
    mp.our_base, mp.our_card, mp.our_opt, mp.our_super_opt = retail, retail, opt, super_opt
    product.price_base, product.price_card, product.price_opt, product.price_super_opt = retail, retail, opt, super_opt


async def recalculate_all(db: AsyncSession) -> int:
    rows = (await db.execute(select(MobaPrice, Product).join(Product, Product.sku == MobaPrice.sku)
                            .where(MobaPrice.price_source.in_(("moba", "manual"))))).all()
    updated = 0
    for mp, product in rows:
        if not product.prices_locked:
            assign_prices(mp, product, reference_prices(mp.price, purchase_price=product.purchase_price))
            updated += 1
    await db.commit()
    return updated


def invalidate_config_cache():
    pass  # фиксированная политика вместо прежних коэффициентов
