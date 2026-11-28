"""A durable checkout key cannot create two orders or consume stock twice."""
import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Category, City, MobaPrice, Order, Product, Stock, User
from app.services.order_service import OrderError, create_order


class Adapter:
    def __init__(self, session):
        self.session = session

    async def get(self, *args):
        return self.session.get(*args)

    async def execute(self, *args):
        return self.session.execute(*args)

    async def flush(self):
        self.session.flush()

    async def rollback(self):
        self.session.rollback()

    def add(self, instance):
        self.session.add(instance)


def test_duplicate_checkout_token_is_unique_and_rolls_back_stock():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            city = City(name='Самара', slug='samara')
            category = Category(name='Parts', slug='parts')
            user = User(username='buyer', password_hash='test')
            db.add_all([city, category, user])
            db.flush()
            part = Product(sku='TEST', name='Part', slug='part', category_id=category.id,
                           is_active=1, price_base=120, price_opt=100)
            db.add(part)
            db.flush()
            db.add_all([Stock(product_id=part.id, city_id=city.id, quantity=3),
                        MobaPrice(sku='TEST', price=100, price_source='manual',
                                  our_base=120, our_opt=100)])
            db.commit()
            args = dict(user_id=user.id, city_id=city.id,
                        cart_items=[{'sku': 'TEST', 'qty': 1, 'price': 120}],
                        customer_name='Buyer', customer_phone='89990000000',
                        checkout_token='a' * 32)
            first = asyncio.run(create_order(Adapter(db), **args))
            db.commit()
            assert first.checkout_token == 'a' * 32
            with pytest.raises(OrderError):
                asyncio.run(create_order(Adapter(db), **args))
            assert db.scalar(select(func.count(Order.id))) == 1
            assert db.scalar(select(Stock.quantity)) == 2
    finally:
        engine.dispose()


def test_legacy_bot_or_admin_orders_remain_compatible_without_token():
    order = Order(city_id=1, total_amount=0, customer_name='Buyer',
                  customer_phone='test', source='bot')
    assert order.checkout_token is None
