from decimal import Decimal
from types import SimpleNamespace
import unittest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.database import Base
from app.models import Category, Product, MobaPrice
from app.services.catalog_sync import sync_snapshot
from app.services.pricing import reference_prices, assign_prices
from app.routers.admin import _mb_parse, _mb_validate_products
from app.services.onec_odata import changed_price_rows
from app.templating import templates


class CurrentPricePolicy(unittest.TestCase):
    def test_moba_opt_preserved_but_derived_tiers_use_tens_and_cost_fallback_is_22_percent(self):
        self.assertEqual(reference_prices(826, purchase_price=400),
                         dict(base=Decimal(1000), card=Decimal(1000), opt=Decimal(826), super_opt=Decimal(750)))
        self.assertEqual(reference_prices(None, purchase_price=200)['opt'], 250)
        self.assertIsNone(reference_prices(None)['opt'])

    def test_all_locked_tiers_survive_new_moba(self):
        p = SimpleNamespace(prices_locked=True, price_opt=Decimal(3910), price_base=Decimal(4700),
                            price_super_opt=Decimal(4250), purchase_price=Decimal(3930))
        mp = SimpleNamespace(override_opt=Decimal(3910), override_base=4700,
                             override_super_opt=4250, our_opt=3910)
        assign_prices(mp, p, reference_prices(9999, purchase_price=3930))
        self.assertEqual(p.price_opt, 3910)
        self.assertEqual(p.price_base, 4700)
        self.assertEqual(p.price_super_opt, 4250)
        self.assertTrue(p.prices_locked)

    def test_old_honor_20_alias_receives_exact_moba_wholesale_not_purchase_markup(self):
        engine = create_engine('sqlite:///:memory:'); Base.metadata.create_all(engine)
        with Session(engine) as db:
            cat = Category(name='Displays', slug='displays'); db.add(cat); db.flush()
            p = Product(sku='2000000030944', name='Дисплейный модуль для Huawei Honor 20/Nova 5T (YAL-L21/YALe-L71A) (Черный) - в рамке OR',
                        slug='honor20', category_id=cat.id, purchase_price=Decimal('1376.92'))
            db.add(p); db.flush()
            snapshot = {'complete': True, 'products': [{'article': 'LCD-HUW-HNR-20-FR-B-OR',
                 'name': 'Дисплей для Huawei Honor 20/Nova 5T (YAL-L21) модуль с рамкой Черный - OR (Full HD, 300 Кд/м², 60 Гц)',
                 'price': 1900, 'discountPrice': 1590, 'link': '/catalog/example/'}]}
            aliases = {p.sku: {'moba_name': 'Дисплей для Huawei Honor 20/Nova 5T модуль Черный - OR'}}
            # This fixture models an owner-verified SKU/GUID/Moba binding.  An
            # unverified historical alias must not override the identity gate.
            p.onec_id = '11111111-1111-4111-8111-111111111111'
            policy = {p.sku: dict(sku=p.sku, onec_id=p.onec_id,
                                  moba_sku=snapshot['products'][0]['article'],
                                  moba_name=snapshot['products'][0]['name'],
                                  moba_url=snapshot['products'][0]['link'])}
            result = sync_snapshot(db, snapshot, apply=True, aliases=aliases, policies=policy)
            db.flush()
            mp = db.scalar(select(MobaPrice).where(MobaPrice.sku == p.sku))
            self.assertEqual(p.price_opt, Decimal('1590'))
            # Current retail tariff rounds 1590 * 1.20 upwards to the nearest 10 ₽.
            self.assertEqual(p.price_base, Decimal('1910'))
            self.assertEqual(mp.discount_price, Decimal('1590'))
            self.assertEqual(mp.price_source, 'moba')
            self.assertEqual(result['products'][0]['status'], 'moba')
        engine.dispose()

    def test_unmatched_goods_get_purchase_fallback_and_unpriced_goods_remain_in_catalogue(self):
        engine = create_engine('sqlite:///:memory:'); Base.metadata.create_all(engine)
        with Session(engine) as db:
            cat = Category(name='Other', slug='other'); db.add(cat); db.flush()
            p = Product(sku='cost', name='Unmatched part', slug='cost', category_id=cat.id, purchase_price=200)
            q = Product(sku='unknown', name='Unknown part', slug='unknown', category_id=cat.id)
            db.add_all([p, q]); db.flush()
            result = sync_snapshot(db, {'complete': True, 'products': [
                {'article': 'OTHER', 'name': 'Different part', 'price': 999, 'discountPrice': 800}]}, apply=True, policies={})
            db.flush()
            self.assertEqual(p.price_opt, 250)
            self.assertEqual(p.price_base, 300)
            self.assertEqual(p.price_super_opt, 230)
            self.assertEqual(q.is_active, 1)
            self.assertIsNone(q.price_opt)
            self.assertEqual(db.scalar(select(MobaPrice.price_source).where(MobaPrice.sku == 'cost')), 'cost_plus_22')
        engine.dispose()

    def test_simple_bulk_template_only_changes_filled_prices(self):
        raw = 'Артикул;Наименование;Текущий ОПТ;Новый ОПТ\na;Товар;100;\nb;Другой;200;333\n'.encode()
        rows = _mb_parse(raw)
        self.assertEqual([r['sku'] for r in rows], ['b'])
        _mb_validate_products(rows, {'b': SimpleNamespace(prices_locked=False, purchase_price=Decimal(300))})
        self.assertEqual(rows[0]['retail'], 400)
        self.assertEqual(rows[0]['superopt'], 350)

    def test_purchase_can_have_kopecks_but_selling_prices_cannot(self):
        rows = changed_price_rows([dict(id='p', purchase=994.15)], {'purchase': 'c'}, {}, 'rub')
        self.assertEqual(rows[0]['Цена'], 994.15)
        with self.assertRaises(ValueError):
            changed_price_rows([dict(id='p', retail=994.15)], {'retail': 'r'}, {}, 'rub')

    def test_operator_templates_compile(self):
        for name in ('admin_base.html', 'admin_integration_1c.html', 'admin_manual_bulk_prices.html', 'admin_guide.html', 'invoice.html'):
            self.assertIsNotNone(templates.env.get_template(name))
