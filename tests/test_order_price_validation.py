from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.order_service import OrderError, create_order, validate_current_price


@pytest.fixture
def goods():
    product = SimpleNamespace(name='Товар', price_base=Decimal('120'), price_card=Decimal('120'),
                              price_opt=Decimal('100'), price_super_opt=Decimal('90'))
    price = SimpleNamespace(price_source='manual', our_base=Decimal('120'),
                            our_opt=Decimal('100'), our_super_opt=Decimal('90'))
    return product, price


def test_current_tariff_is_used(goods):
    product, mp = goods
    user = SimpleNamespace(effective_price_type='super_wholesale')
    assert validate_current_price({'price': '90'}, product, mp, wholesale=True, user=user) == Decimal('90')
    with pytest.raises(OrderError, match='изменилась'):
        validate_current_price({'price': '100'}, product, mp, wholesale=True, user=user)


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-1', '0', 'bad'])
def test_invalid_amount_is_rejected(goods, value):
    product, mp = goods
    with pytest.raises(OrderError):
        validate_current_price({'price': value}, product, mp, wholesale=False, user=None)


def test_unconfirmed_source_must_match_saved_price(goods):
    product, mp = goods
    mp.price_source = 'unknown'
    assert validate_current_price({'price': '120'}, product, mp, wholesale=False, user=None) == Decimal('120')
    product.price_base = product.price_card = Decimal('130')
    with pytest.raises(OrderError, match='не подтверждена'):
        validate_current_price({'price': '120'}, product, mp, wholesale=False, user=None)


def test_stale_cart_rolls_back_without_changing_stock():
    import asyncio
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session
    from app.database import Base
    from app.models import Category, City, MobaPrice, Order, Product, Stock, User

    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        city = City(name='Самара', slug='samara')
        category = Category(name='Детали', slug='parts')
        user = User(username='buyer', password_hash='test')
        session.add_all([city, category, user])
        session.flush()
        product = Product(sku='sku', name='Товар', slug='sku', category_id=category.id, is_active=1)
        session.add(product)
        session.flush()
        session.add_all([Stock(product_id=product.id, city_id=city.id, quantity=3),
                         MobaPrice(sku='sku', price=100, price_source='manual', our_base=120, our_opt=100)])
        session.commit()
        user_id, city_id = user.id, city.id

        class Adapter:
            async def get(self, *args): return session.get(*args)
            async def execute(self, *args): return session.execute(*args)
            async def flush(self): session.flush()
            async def rollback(self): session.rollback()
            def add(self, value): session.add(value)

        async def check():
            with pytest.raises(OrderError, match='изменилась'):
                await create_order(Adapter(), user_id, city_id, [{'sku': 'sku', 'qty': 1, 'price': 90}],
                                   'Покупатель', '89990000000', wholesale=True)
        asyncio.run(check())
        assert session.scalar(select(Stock.quantity)) == 3
        assert session.scalar(select(func.count(Order.id))) == 0

        async def place_current_order():
            return await create_order(Adapter(), user_id, city_id,
                                      [{'sku': 'sku', 'qty': 1, 'price': 100}],
                                      'Покупатель', '89990000000', wholesale=True)
        order = asyncio.run(place_current_order())
        session.commit()
        assert order.total_amount == Decimal('100')
        assert session.scalar(select(Stock.quantity)) == 2
        assert session.scalar(select(func.count(Order.id))) == 1
    engine.dispose()
