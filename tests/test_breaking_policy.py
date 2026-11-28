from types import SimpleNamespace
from decimal import Decimal
from app.services.pricing import assign_prices, breaking_prices


def test_breaking_cost_rule_rounds_up_to_ten():
    p = SimpleNamespace(name='СЗУ Breaking WC04', purchase_price=Decimal('174'), prices_locked=False)
    mp = SimpleNamespace(override_opt=None, override_base=None, override_super_opt=None)
    assign_prices(mp, p, {})
    assert p.price_opt == Decimal('230')
    assert p.price_base == Decimal('350')
    assert p.price_super_opt == Decimal('210')
    assert mp.override_opt is None


def test_breaking_locked_prices_are_not_overwritten():
    p = SimpleNamespace(name='АЗУ Breaking', purchase_price=Decimal('208'), prices_locked=True,
                        price_opt=Decimal('280'), price_base=Decimal('420'), price_super_opt=Decimal('260'))
    mp = SimpleNamespace(override_opt=Decimal('280'), override_base=Decimal('420'), override_super_opt=Decimal('260'))
    assign_prices(mp, p, {})
    assert (p.price_opt, p.price_base, p.price_super_opt) == (Decimal('280'), Decimal('420'), Decimal('260'))
    assert mp.override_base == Decimal('420')


def test_missing_breaking_cost_cannot_be_sold_at_stale_price():
    p = SimpleNamespace(name='Кабель Breking', purchase_price=None)
    assert all(v is None for v in breaking_prices(p).values())
