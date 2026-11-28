"""Editing prices in 1C-first mode must not use untrusted Moba values."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from app.services.manual_price_edit import apply_values


def test_manual_prices_never_import_old_moba_tiers():
    product = SimpleNamespace(
        purchase_price=Decimal('100'), prices_locked=False,
        price_base=Decimal('1800'), price_card=Decimal('1800'),
        price_opt=Decimal('1500'), price_super_opt=Decimal('1300'))
    mp = SimpleNamespace(
        price=Decimal('1790'), price_source='moba',
        override_base=None, override_opt=None, override_super_opt=None,
        our_base=Decimal('1800'), our_card=Decimal('1800'),
        our_opt=Decimal('1500'), our_super_opt=Decimal('1300'))
    with patch('app.config.settings.MOBA_AUTO_PRICING_ENABLED', False):
        apply_values(product, mp, dict(base=Decimal('1900'), opt=Decimal('1500'),
                                       super_opt=Decimal('1300')))
    assert (product.price_base, product.price_opt, product.price_super_opt) == (1900, 1500, 1300)
    assert mp.price == 1790  # historical supplier observation cannot change the published price
    assert (mp.our_base, mp.our_opt, mp.our_super_opt) == (1900, 1500, 1300)
    assert product.prices_locked


def test_blank_price_is_explicitly_not_a_supplier_fallback():
    product = SimpleNamespace(prices_locked=True, price_base=1000, price_card=1000,
                              price_opt=800, price_super_opt=700)
    mp = SimpleNamespace(price=7000, price_source='moba', override_base=1000,
                         override_opt=800, override_super_opt=700, our_base=1000,
                         our_card=1000, our_opt=800, our_super_opt=700)
    with patch('app.config.settings.MOBA_AUTO_PRICING_ENABLED', False):
        apply_values(product, mp, dict(base=None, opt=800, super_opt=700))
    assert product.price_base is None
    assert mp.our_base is None
    assert product.price_opt == 800
    assert product.price_super_opt == 700
    assert product.prices_locked
