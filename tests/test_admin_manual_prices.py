import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.routers.admin import admin_price_editor, admin_price_save, _mb_validate_products, _mb_state_digest
from app.templating import templates


class ManualPricesTest(unittest.IsolatedAsyncioTestCase):
    async def apply_after_preview(self, request, db):
        with patch('app.routers.admin.render', return_value='preview'):
            self.assertEqual(await admin_price_save(1, request, db=db, admin=object()), 'preview')
        db.commit.assert_not_awaited()
        request.form.return_value['action'] = 'apply'
        with patch('app.services.manual_price_edit.persist_fallback', new=AsyncMock()):
            return await admin_price_save(1, request, db=db, admin=object())

    async def test_editor_pages_and_uses_admin_template(self):
        count = SimpleNamespace(scalar_one=lambda: 51)
        result = SimpleNamespace(all=lambda: [])
        db = SimpleNamespace(execute=AsyncMock(side_effect=[count, result]))
        request = SimpleNamespace(session={})
        with patch('app.routers.admin.render', return_value='rendered') as render:
            response = await admin_price_editor(request, q='  товар  ', page=2, db=db, admin=object())
        self.assertEqual(response, 'rendered')
        self.assertEqual(render.call_args.args[1], 'admin_prices.html')
        self.assertEqual(render.call_args.kwargs['q'], 'товар')
        self.assertEqual(render.call_args.kwargs['pages'], 2)
        self.assertEqual(render.call_args.kwargs['page'], 2)

    async def test_invalid_price_is_rejected_before_writes(self):
        product = SimpleNamespace(sku='test')
        db = SimpleNamespace(get=AsyncMock(return_value=product), execute=AsyncMock(), commit=AsyncMock())
        request = SimpleNamespace(session={'price_editor_csrf': 'token'},
                                  form=AsyncMock(return_value={'csrf': 'token', 'base': 'NaN'}))
        response = await admin_price_save(1, request, db=db, admin=object())
        self.assertEqual(response.status_code, 303)
        self.assertIn('error=', response.headers['location'])
        db.execute.assert_not_awaited()
        db.commit.assert_not_awaited()

    async def test_rounding_cannot_overflow_database_column(self):
        db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(sku='test')),
                             execute=AsyncMock(), commit=AsyncMock())
        request = SimpleNamespace(session={'price_editor_csrf': 'token'},
                                  form=AsyncMock(return_value={'csrf': 'token', 'base': '99999999.99'}))
        response = await admin_price_save(1, request, db=db, admin=object())
        self.assertIn('error=', response.headers['location'])
        db.commit.assert_not_awaited()

    async def test_manual_price_is_saved_as_the_rounded_displayed_price(self):
        product = SimpleNamespace(sku='test', purchase_price=Decimal('100'), prices_locked=False)
        mp = SimpleNamespace(price=Decimal('200'), price_source='moba', override_base=None,
                             override_opt=None, override_super_opt=None)
        result = SimpleNamespace(scalar_one_or_none=lambda: mp)
        db = SimpleNamespace(get=AsyncMock(return_value=product), execute=AsyncMock(return_value=result),
                             commit=AsyncMock())
        request = SimpleNamespace(session={'price_editor_csrf': 'token'}, form=AsyncMock(
            return_value={'csrf': 'token', 'base': '123.45', 'opt': '', 'super_opt': ''}))
        with patch('app.routers.admin.catalog_tree.invalidate'):
            response = await self.apply_after_preview(request, db)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(mp.override_base, Decimal('123'))
        self.assertEqual(product.price_base, Decimal('123'))
        self.assertTrue(product.prices_locked)
        db.commit.assert_awaited_once()

    async def test_clearing_manual_price_without_source_clears_stale_price(self):
        product = SimpleNamespace(sku='test', purchase_price=None, prices_locked=False,
                                  price_base=Decimal('130'), price_opt=None, price_super_opt=None)
        mp = SimpleNamespace(price=Decimal('0'), price_source='manual', override_base=Decimal('130'),
                             override_opt=None, override_super_opt=None, our_base=Decimal('130'),
                             our_opt=None, our_super_opt=None)
        db = SimpleNamespace(get=AsyncMock(return_value=product),
                             execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: mp)),
                             commit=AsyncMock())
        request = SimpleNamespace(session={'price_editor_csrf': 'token'}, form=AsyncMock(
            return_value={'csrf': 'token', 'base': '', 'opt': '', 'super_opt': ''}))
        with patch('app.routers.admin.catalog_tree.invalidate'):
            await self.apply_after_preview(request, db)
        self.assertIsNone(mp.override_base)
        self.assertIsNone(product.price_base)
        self.assertIsNone(mp.our_base)

    async def test_preview_does_not_mutate_locked_prices_and_stale_apply_is_rejected(self):
        product = SimpleNamespace(sku='test', name='Part', purchase_price=Decimal('100'),
                                  prices_locked=True, price_base=240, price_card=240,
                                  price_opt=200, price_super_opt=180)
        mp = SimpleNamespace(price=200, price_source='manual', override_base=240,
                             override_opt=200, override_super_opt=180, our_base=240,
                             our_card=240, our_opt=200, our_super_opt=180)
        db = SimpleNamespace(get=AsyncMock(return_value=product),
                             execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: mp)),
                             commit=AsyncMock())
        request = SimpleNamespace(session={'price_editor_csrf':'token'}, form=AsyncMock(
            return_value={'csrf':'token','base':'300','opt':'250','super_opt':'225'}))
        with patch('app.routers.admin.render', return_value='preview'):
            await admin_price_save(1, request, db=db, admin=object())
        self.assertEqual(mp.our_base, 240)
        self.assertEqual(product.price_opt, 200)
        self.assertTrue(product.prices_locked)
        db.commit.assert_not_awaited()
        request.form.return_value['action'] = 'apply'
        product.purchase_price = Decimal('150')
        response = await admin_price_save(1, request, db=db, admin=object())
        self.assertIn('error=', response.headers['location'])
        db.commit.assert_not_awaited()
        self.assertEqual(mp.our_base, 240)

    def test_template_compiles(self):
        self.assertIsNotNone(templates.env.get_template('admin_prices.html'))
        self.assertIsNotNone(templates.env.get_template('admin_price_preview.html'))

    def test_manual_bulk_prices_preserve_explicit_brand_override(self):
        product = SimpleNamespace(name='АЗУ Breaking A11', brand=None, prices_locked=False)
        row = {'sku': '23102', 'purchase': Decimal('208'), 'opt': Decimal('280'), 'retail': Decimal('420')}
        _mb_validate_products([row], {'23102': product})

    def test_bulk_import_rejects_protected_product(self):
        product = SimpleNamespace(name='Breaking A11', brand=None, prices_locked=True)
        row = {'sku': '23102', 'purchase': Decimal('208'), 'opt': Decimal('280'), 'retail': Decimal('420')}
        with self.assertRaisesRegex(ValueError, 'защищены'):
            _mb_validate_products([row], {'23102': product})

    def test_explicit_breaking_correction_respects_cost_formula(self):
        product = SimpleNamespace(name='АЗУ Breaking A11', prices_locked=True, purchase_price=Decimal('174'))
        row = {'sku': '23102', 'purchase': Decimal('208'), 'opt': Decimal('280'), 'retail': Decimal('420')}
        _mb_validate_products([row], {'23102': product}, allow_locked_breaking=True)
        self.assertEqual(row['retail'], Decimal('420'))
        self.assertEqual(row['superopt'], Decimal('260'))
        row['retail'] = Decimal('340')
        with self.assertRaises(ValueError):
            _mb_validate_products([row], {'23102': product}, allow_locked_breaking=True)

    def test_explicit_breaking_exception_does_not_unlock_other_products(self):
        product = SimpleNamespace(name='Другой товар', prices_locked=True, purchase_price=Decimal('100'))
        row = {'sku': 'other', 'purchase': Decimal('100'), 'opt': Decimal('130'), 'retail': Decimal('160')}
        with self.assertRaisesRegex(ValueError, 'защищены'):
            _mb_validate_products([row], {'other': product}, allow_locked_breaking=True)

    def test_bulk_preview_detects_price_change_before_apply(self):
        product = SimpleNamespace(purchase_price=Decimal('208'), price_base=Decimal('420'),
                                  price_card=Decimal('420'), price_opt=Decimal('280'),
                                  price_super_opt=Decimal('260'), prices_locked=False)
        entries = [{'sku': '23102'}]
        before = _mb_state_digest(entries, {'23102': product}, {})
        product.price_opt = Decimal('290')
        self.assertNotEqual(before, _mb_state_digest(entries, {'23102': product}, {}))
