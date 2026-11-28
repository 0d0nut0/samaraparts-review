import html
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.database import Base
from app.models import Category, City, Product, Stock, MobaPrice
from app.routers.catalog import _in_stock_filter
from app.bot.shop import _category_list, _product_list, PAGE
from tests.test_onec_price_cycle import AsyncAdapter


class CatalogAvailability(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.cat = Category(name='Детали', slug='parts')
        self.cities = [City(name='Самара', slug='samara', is_active=True),
                       City(name='Казань', slug='kazan', is_active=True),
                       City(name='Закрытый', slug='closed', is_active=False)]
        self.db.add_all([self.cat, *self.cities]); self.db.flush()

    def tearDown(self):
        self.db.close(); self.engine.dispose()

    def add(self, sku, city, qty, name='Деталь'):
        p = Product(sku=sku, slug=sku, name=name, category_id=self.cat.id, is_active=1)
        self.db.add(p); self.db.flush()
        self.db.add_all([MobaPrice(sku=sku, name=name, price=100, our_base=120),
                         Stock(product_id=p.id, city_id=city.id, quantity=qty)])
        self.db.flush()

    def test_filter_uses_positive_stock_in_active_samara_warehouse(self):
        for sku, city, qty in [('yes', self.cities[0], 3), ('zero', self.cities[0], 0),
                               ('negative', self.cities[0], -1), ('other', self.cities[1], 5),
                               ('closed', self.cities[2], 8)]:
            self.add(sku, city, qty)
        result = self.db.scalars(select(MobaPrice.sku).where(_in_stock_filter())).all()
        self.assertEqual(result, ['yes'])
        self.cities[0].is_active = False; self.db.flush()
        self.assertEqual(self.db.scalars(select(MobaPrice.sku).where(_in_stock_filter())).all(), [])

    async def test_bot_original_collection_filters_by_sku_instead_of_virtual_category_id(self):
        self.add('service-sku', self.cities[0], 253, 'Дисплей Samsung - OR (SP)')
        self.add('ordinary-sku', self.cities[0], 8, 'Дисплей Samsung - OR')
        node = SimpleNamespace(id=-1001, name='Дисплеи', sku_members=('service-sku',))
        cb = SimpleNamespace(message=SimpleNamespace(edit_text=AsyncMock()), answer=AsyncMock())
        user = SimpleNamespace(is_wholesale=False, effective_price_type='retail')
        with patch('app.bot.shop.catalog_tree.get_tree', new=AsyncMock(return_value=None)):
            await _category_list(cb, AsyncAdapter(self.db), user, node, 0, 'sec')
        text = cb.message.edit_text.await_args.args[0]
        assert 'Дисплей Samsung - OR (SP)' in text
        assert '253' not in text
        buttons = cb.message.edit_text.await_args.kwargs['reply_markup'].inline_keyboard
        products = [b for row in buttons for b in row if (b.callback_data or '').startswith('p:')]
        assert len(products) == 1

    async def test_bot_full_names_fit_message_and_buttons_open_matching_products(self):
        names = []
        for index in range(PAGE + 1):
            name = f'Товар {index} ' + '&<>"' * 120
            names.append(name)
            self.add(str(index), self.cities[0], 2, name)
        user = SimpleNamespace(is_wholesale=False, effective_price_type='retail')
        text, keyboard = await _product_list(AsyncAdapter(self.db), user, [], [MobaPrice.id], 0, 'Каталог', 's')
        plain = html.unescape(text)
        for name in names[:PAGE]:
            self.assertIn(name, plain)
        self.assertNotIn(names[PAGE], plain)
        self.assertLess(len(plain), 4096)
        buttons = [b for row in keyboard.inline_keyboard for b in row if (b.callback_data or '').startswith('p:')]
        self.assertEqual(len(buttons), PAGE)
        self.assertEqual([b.callback_data for b in buttons], [f'p:{i + 1}' for i in range(PAGE)])
