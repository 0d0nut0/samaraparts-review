"""Private tariff boundaries across assignment, legacy flags and selling paths."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.config import settings
from app.models import User, UserCart, MobaPrice, Product, WholesaleApplication
from app.models.user import UserRole
from app.models.wholesale_application import ApplicationStatus
from app.services import wholesale
from app.services.pricing import assign_prices, reference_prices
from app.services.order_service import OrderError, validate_current_price
from app.services.cart import user_cart_items
from test_admin_ui_smoke import Adapter, shop


@pytest.mark.parametrize('owner_id', [None, 0, -1])
def test_unconfigured_private_tariff_is_closed_even_for_administrators(monkeypatch, owner_id):
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', owner_id)
    user = User(id=2, username='admin', password_hash='test', role=UserRole.ADMIN,
                is_admin=True, price_type='super_wholesale')
    assert not user.is_super_opt_owner
    assert user.effective_price_type == 'wholesale'
    assert wholesale.available_tariffs(user) == {'wholesale': 'ОПТ'}


def test_only_configured_account_gets_private_tariff_not_role_username_or_telegram(monkeypatch):
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', 2)
    owner = User(id=2, username='owner', password_hash='test', price_type='super_wholesale')
    assert owner.is_super_opt_owner and owner.effective_price_type == 'super_wholesale'
    for user in [
        User(id=1, username='admin', is_admin=True, role=UserRole.ADMIN, price_type='super_wholesale'),
        User(id=3, username='tg6139301544', telegram_id=6139301544, price_type='super_wholesale'),
        User(id=4, username='buyer', price_type='super_wholesale'),
    ]:
        assert not user.is_super_opt_owner
        assert user.effective_price_type == 'wholesale'


def test_nonowner_cannot_request_or_receive_legacy_private_application(shop, monkeypatch):
    _, _, db, _ = shop
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', 999)
    buyer = User(username='legacy-private', password_hash='test', role=UserRole.RETAIL,
                 price_type='super_wholesale')
    db.add(buyer); db.flush()
    legacy = WholesaleApplication(user_id=buyer.id, company_details='Existing request',
                                  tariff='super_wholesale', status=ApplicationStatus.PENDING)
    db.add(legacy); db.commit()
    adapter = Adapter(db)

    async def flow():
        with pytest.raises(ValueError, match='личному аккаунту владельца'):
            await wholesale.submit(adapter, buyer.id, 'super_wholesale', 'Forged request')
        with pytest.raises(ValueError, match='личному аккаунту владельца'):
            await wholesale.decide(adapter, legacy.id, 'APPROVED')
        assert legacy.status == ApplicationStatus.PENDING
        assert buyer.role == UserRole.RETAIL
        ordinary = await wholesale.submit(adapter, buyer.id, 'wholesale', 'Ordinary wholesale')
        await wholesale.decide(adapter, ordinary.id, 'APPROVED')
        assert buyer.price_type == 'wholesale'
    asyncio.run(flow())


def test_admin_assignment_and_options_are_owner_only(shop, monkeypatch):
    client, _, db, _ = shop
    owner = User(username='private-owner', password_hash='test', role=UserRole.WHOLESALE,
                 price_type='wholesale')
    other = User(username='private-other', password_hash='test', role=UserRole.WHOLESALE,
                 price_type='wholesale')
    db.add_all([owner, other]); db.commit()
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', owner.id)
    denied = client.post(f'/admin/users/{other.id}/price-type', data={'price_type':'super_wholesale'},
                         follow_redirects=False)
    assert denied.status_code == 303 and 'error=' in denied.headers['location']
    assert db.get(User, other.id).price_type == 'wholesale'
    approved = client.post(f'/admin/users/{owner.id}/price-type', data={'price_type':'super_wholesale'},
                           follow_redirects=False)
    assert approved.status_code == 303
    assert db.get(User, owner.id).effective_price_type == 'super_wholesale'
    page = client.get('/admin/users')
    assert page.status_code == 200
    assert page.text.count('value="super_wholesale"') == 1


def test_catalog_cart_checkout_do_not_trust_nonowner_legacy_flag_or_cached_owner_prices(shop, monkeypatch):
    client, identity, db, order = shop
    owner = User(username='catalog-owner', password_hash='test', role=UserRole.WHOLESALE,
                 price_type='super_wholesale')
    other = User(username='catalog-other', password_hash='test', role=UserRole.WHOLESALE,
                 price_type='super_wholesale')
    db.add_all([owner, other]); db.flush()
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', owner.id)
    mp = db.query(MobaPrice).one(); product = db.query(Product).one()
    mp.our_base = product.price_base = 120
    mp.our_opt = product.price_opt = 100
    mp.our_super_opt = product.price_super_opt = 80
    mp.price_source = 'manual'
    for user in (owner, other): db.add(UserCart(user_id=user.id, product_id=product.id, quantity=2))
    db.commit()
    history = (order.total_amount, order.items[0].price_at_time)
    with patch('app.routers.catalog.search.conditions', return_value=[MobaPrice.sku == product.sku]), \
         patch('app.routers.catalog.search.order_by', return_value=[MobaPrice.id]):
        for user, expected in [(owner, 80), (other, 100), (None, 120), (other, 100)]:
            identity['user'] = user
            response = client.get('/catalog/suggest?q=Remax&price_type=super_wholesale')
            assert response.status_code == 200
            assert response.json()['items'][0]['price'] == expected
    for user, expected in [(owner, 80), (other, 100)]:
        items = asyncio.run(user_cart_items(Adapter(db), user.id, user.is_wholesale,
                                           price_type=user.effective_price_type))
        assert items[0]['price'] == expected and items[0]['sum'] == expected * 2
        assert validate_current_price(items[0], product, mp, wholesale=True, user=user) == expected
    with pytest.raises(OrderError):
        validate_current_price({'price':'80'}, product, mp, wholesale=True, user=other)
    assert history == (order.total_amount, order.items[0].price_at_time)


def test_stale_superopt_bot_button_cannot_open_application_for_nonowner(monkeypatch):
    from app.bot.shop import wholesale_request
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', 2)
    user = User(id=3, username='other', price_type='super_wholesale')
    cb = SimpleNamespace(data='ws:req:super', answer=AsyncMock(), message=SimpleNamespace(answer=AsyncMock()))
    state = SimpleNamespace(update_data=AsyncMock(), set_state=AsyncMock())
    asyncio.run(wholesale_request(cb, state, user))
    state.update_data.assert_not_awaited()
    state.set_state.assert_not_awaited()
    assert cb.answer.await_args.kwargs['show_alert'] is True


@pytest.mark.parametrize('confirmed_moba,name', [(True,'Display'),(False,'Breaking cable'),(False,'Battery')])
def test_standard_price_refresh_preserves_higher_private_superopt(confirmed_moba, name):
    product = SimpleNamespace(name=name, prices_locked=False, purchase_price=Decimal('500'),
                              price_base=1200, price_card=1200, price_opt=1000, price_super_opt=950)
    mp = SimpleNamespace(price_source='manual', moba_article=None, override_opt=None, override_base=None,
                         override_super_opt=None, our_base=1200, our_card=1200, our_opt=1000, our_super_opt=950)
    assign_prices(mp, product, reference_prices(Decimal('600'), purchase_price=product.purchase_price),
                  confirmed_moba=confirmed_moba)
    assert product.price_super_opt == mp.our_super_opt == 950
    assert product.price_opt < product.price_super_opt


def test_excel_does_not_raise_common_opt_to_private_tariff():
    from test_excel_price_master import entry, product, PARAMS, NOW
    from app.services import excel_prices
    row = excel_prices.validate([entry(moba_opt=600)], {'own-001':product(price_super_opt=800)},
                                 PARAMS, now=NOW)[0]
    assert not row['errors']
    assert row['prices']['opt'] == '600' and row['prices']['super_opt'] == '800'


def test_manual_opt_change_keeps_private_price_without_an_explicit_private_override():
    product = SimpleNamespace(name='Battery', prices_locked=True, purchase_price=Decimal('500'),
                              price_base=1200, price_card=1200, price_opt=1000, price_super_opt=950)
    mp = SimpleNamespace(price_source='manual', moba_article=None, override_opt=Decimal('700'),
                         override_base=None, override_super_opt=None,
                         our_base=1200, our_card=1200, our_opt=1000, our_super_opt=950)
    assign_prices(mp, product, reference_prices(Decimal('700'), purchase_price=Decimal('500')), manual=True)
    assert product.price_opt == 700
    assert product.price_super_opt == mp.our_super_opt == 950
