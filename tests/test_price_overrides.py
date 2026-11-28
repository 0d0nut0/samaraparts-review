from decimal import Decimal
from types import SimpleNamespace
from app.services.pricing import reference_prices, assign_prices

def test_override_opt_recalculates_other_tiers():
    p = SimpleNamespace(purchase_price=Decimal('800'))
    m = SimpleNamespace(override_base=None, override_opt=Decimal('950'), override_super_opt=None)
    assign_prices(m, p, reference_prices(1000, purchase_price=800))
    assert p.price_opt == 950
    assert p.price_base == 1140
    assert p.price_super_opt == 920

def test_retail_override_independent():
    p = SimpleNamespace(purchase_price=Decimal('800'))
    m = SimpleNamespace(override_base=Decimal('1333.45'), override_opt=None, override_super_opt=None)
    assign_prices(m, p, reference_prices(1000, purchase_price=800))
    assert p.price_base == Decimal('1333')
    assert p.price_opt == 1000
    assert p.price_super_opt == 920

def test_superopt_override_independent():
    p = SimpleNamespace(purchase_price=Decimal('800'))
    m = SimpleNamespace(override_base=None, override_opt=None, override_super_opt=Decimal('875'))
    assign_prices(m, p, reference_prices(1000, purchase_price=800))
    assert p.price_base == 1200
    assert p.price_opt == 1000
    assert p.price_super_opt == 875
