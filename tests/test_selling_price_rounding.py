from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import MobaPrice
from app.routers.catalog import _catalog_filters, _catalog_price
from app.routers.feed import _positive_price
from app.services.cart import _make_item
from app.services.order_service import OrderError, validate_current_price
from app.services.pricing import buyer_prices, selling_price


@pytest.mark.parametrize('source,expected', [
    ('414', '420'), ('492', '500'), ('274', '280'), ('265', '270'),
    ('420', '420'), ('420.01', '430'), ('0.01', '10'),
    (None, None), ('0', None), ('-1', None), ('NaN', None), ('Infinity', None),
])
def test_final_selling_unit_rounds_up_without_making_up_missing_prices(source, expected):
    assert selling_price(source) == (Decimal(expected) if expected is not None else None)


@pytest.mark.parametrize('tier,wholesale,expected', [
    ('retail', False, Decimal('420')),
    ('wholesale', True, Decimal('270')),
    ('super_wholesale', True, Decimal('250')),
])
def test_catalog_cart_bot_and_new_order_agree_without_rewriting_locked_sources(tier, wholesale, expected):
    mp = SimpleNamespace(sku='glass', name='Стекло', price_source='manual',
                         our_base=Decimal('414'), our_opt=Decimal('265'), our_super_opt=Decimal('244'))
    product = SimpleNamespace(name='Стекло', prices_locked=True, purchase_price=Decimal('175.25'),
                              price_base=mp.our_base, price_card=mp.our_base,
                              price_opt=mp.our_opt, price_super_opt=mp.our_super_opt)
    before_mp, before_product = vars(mp).copy(), vars(product).copy()
    user = SimpleNamespace(effective_price_type=tier)
    assert buyer_prices(mp, wholesale, authenticated=True, price_type=tier)['price'] == expected
    item = _make_item(mp, 3, wholesale, authenticated=True, price_type=tier)
    assert (item['price'], item['sum']) == (expected, expected * 3)
    assert validate_current_price(item, product, mp, wholesale=wholesale, user=user) == expected
    assert vars(mp) == before_mp
    assert vars(product) == before_product
    with pytest.raises(OrderError, match='изменилась'):
        validate_current_price({'price': str(expected - 1)}, product, mp, wholesale=wholesale, user=user)


def test_unconfirmed_price_checks_the_rounded_stored_value_without_cross_tariff_fallback():
    mp = SimpleNamespace(price_source='breaking_cost', our_base=Decimal('492'), our_opt=265, our_super_opt=None)
    product = SimpleNamespace(name='Стекло', price_base=492, price_card=492, price_opt=265, price_super_opt=None)
    assert validate_current_price({'price': '500'}, product, mp, wholesale=False, user=None) == 500
    product.price_base = product.price_card = 501
    with pytest.raises(OrderError, match='не подтверждена'):
        validate_current_price({'price': '500'}, product, mp, wholesale=False, user=None)


def test_filter_sort_and_public_feed_use_the_same_rounded_price():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            db.add_all([MobaPrice(sku='a', name='A', price=1, our_base=414, our_opt=265, our_super_opt=244),
                        MobaPrice(sku='b', name='B', price=1, our_base=421),
                        MobaPrice(sku='unknown', name='?', price=1)])
            db.flush()
            price = _catalog_price(None)
            assert db.scalars(select(MobaPrice.sku).where(*_catalog_filters(
                price, min_price=420, max_price=420)).order_by(price.asc().nulls_last())).all() == ['a', 'unknown']
            for user in (None, SimpleNamespace(is_wholesale=True, effective_price_type='wholesale'),
                         SimpleNamespace(is_wholesale=True, effective_price_type='super_wholesale')):
                row = db.scalar(select(MobaPrice).where(MobaPrice.sku == 'a'))
                assert db.scalar(select(_catalog_price(user)).where(MobaPrice.id == row.id)) == buyer_prices(
                    row, bool(user), authenticated=bool(user),
                    price_type=user.effective_price_type if user else None)['price']
            assert _positive_price(414) == 420
            assert _positive_price(None, 265) == 270
            assert _positive_price(None, 0) is None
    finally:
        engine.dispose()
