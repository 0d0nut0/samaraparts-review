import unittest
from decimal import Decimal
from types import SimpleNamespace
from app.routers.admin import _mb_parse, _mb_validate_products


class ApprovedOptImportTest(unittest.TestCase):
    def rows(self, cost=''):
        return _mb_parse(('Артикул;Утверждённый ОПТ;Закупка, ₽\n24500;140;' + cost + '\n').encode())

    def test_locked_breaking_takes_approved_opt_and_generic_derived_prices(self):
        rows = self.rows('86')
        product = SimpleNamespace(name='Адаптер Breaking', purchase_price=Decimal('103'), prices_locked=True)
        with self.assertRaisesRegex(ValueError, 'защищены'):
            _mb_validate_products(rows, {'24500': product})
        _mb_validate_products(rows, {'24500': product}, allow_locked_manual=True)
        self.assertEqual((rows[0]['purchase'], rows[0]['opt'], rows[0]['retail'], rows[0]['superopt']),
                         (Decimal('86'), Decimal('140'), Decimal('170'), Decimal('130')))
        self.assertTrue(product.prices_locked)
        self.assertEqual(product.purchase_price, Decimal('103'))  # preview never mutates source

    def test_empty_purchase_preserves_existing_cost_and_marks_no_1c_cost_write(self):
        rows = self.rows()
        _mb_validate_products(rows, {'24500': SimpleNamespace(name='Товар', purchase_price=Decimal('130'), prices_locked=False)})
        self.assertFalse(rows[0]['purchase_supplied'])
        self.assertEqual(rows[0]['purchase'], Decimal('130'))
        self.assertEqual(rows[0]['superopt'], Decimal('150'))

    def test_unknown_purchase_does_not_invent_superopt(self):
        rows = self.rows()
        _mb_validate_products(rows, {'24500': SimpleNamespace(name='Товар', purchase_price=None, prices_locked=False)})
        self.assertIsNone(rows[0]['purchase'])
        self.assertIsNone(rows[0]['superopt'])

    def test_explicit_permission_does_not_override_legacy_locked_rows(self):
        rows = _mb_parse('Артикул;Новый ОПТ\n24500;140\n'.encode())
        with self.assertRaisesRegex(ValueError, 'защищены'):
            _mb_validate_products(rows, {'24500': SimpleNamespace(name='Товар', purchase_price=86, prices_locked=True)},
                                  allow_locked_manual=True)

    def test_duplicate_and_fractional_sale_prices_rejected(self):
        for text in ['Артикул;Утверждённый ОПТ\n1;100\n1;200\n',
                     'Артикул;Утверждённый ОПТ\n1;100.50\n']:
            with self.assertRaises(ValueError): _mb_parse(text.encode())
