import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from datetime import datetime

from run_onec_sync import sync_saved_prices_only
from app.services.invoice import invoice_data


class Fake1C:
    def __init__(self):
        self.writes = 0
        self.rub = 'rub-guid'
    def rows(self, resource, params=None):
        assert resource == 'Catalog_Валюты'
        return [{'Ref_Key': self.rub, 'Code': '643'}]
    def price_types(self):
        return [dict(Description=name, Ref_Key=name, ВалютаЦены_Key=self.rub, СпособЗаданияЦены='Вручную')
                for name in ('Розница', 'ОПТ', 'СуперОПТ')]
    def current_prices(self):
        return {}


class PriceOnlyTest(unittest.TestCase):
    def setUp(self):
        self.goods = [dict(id='guid-1', sku='SKU-1', retail=1800, wholesale=1500,
                           super_wholesale=1400, prices_locked=True)]
    def test_preview_never_writes_and_preserves_all_tiers(self):
        with tempfile.TemporaryDirectory() as d, patch('run_onec_sync.current_site_price_items') as load, patch('run_onec_sync.return_prices') as put:
            async def read(): return self.goods
            load.side_effect = read
            report = sync_saved_prices_only(Fake1C(), apply=False, folder=Path(d), stamp='test')
            self.assertEqual(report['changed_price_rows'], 3)
            self.assertFalse(report['applied'])
            put.assert_not_called()
            import json
            plan = json.loads((Path(d) / 'price-only-plan-test.json').read_text(encoding='utf-8'))
            self.assertEqual({r['Цена'] for r in plan['rows']}, {1800, 1500, 1400})
    def test_missing_1c_link_aborts_even_preview(self):
        with tempfile.TemporaryDirectory() as d, patch('run_onec_sync.current_site_price_items') as load:
            async def read(): return [dict(self.goods[0], id='')]
            load.side_effect = read
            with self.assertRaisesRegex(ValueError, 'без Ид 1С'):
                sync_saved_prices_only(Fake1C(), apply=False, folder=Path(d), stamp='test')
    def test_unchanged_prices_do_not_create_large_backup(self):
        with tempfile.TemporaryDirectory() as d, patch('run_onec_sync.current_site_price_items') as load, \
                patch('run_onec_sync.changed_price_rows', return_value=[]), \
                patch('run_onec_sync.return_prices', return_value=[]):
            async def read(): return self.goods
            load.side_effect = read
            report = sync_saved_prices_only(Fake1C(), apply=True, folder=Path(d), stamp='test')
            self.assertTrue(report['verified'])
            self.assertEqual(report['changed_price_rows'], 0)
            self.assertFalse((Path(d) / 'before-1c-prices-only-test.json').exists())
    def test_mismatched_currency_aborts(self):
        with tempfile.TemporaryDirectory() as d, patch('run_onec_sync.current_site_price_items') as load:
            async def read(): return self.goods
            load.side_effect = read
            fake = Fake1C()
            fake.rub = 'wrong-currency'
            with patch.object(fake, 'price_types', return_value=[dict(Description=n, Ref_Key=n, ВалютаЦены_Key='unrelated', СпособЗаданияЦены='Вручную') for n in ('Розница','ОПТ','СуперОПТ')]):
                with self.assertRaisesRegex(ValueError, 'не использует рубли'):
                    sync_saved_prices_only(fake, apply=False, folder=Path(d), stamp='test')
    def test_nonmanual_price_type_aborts(self):
        with tempfile.TemporaryDirectory() as d, patch('run_onec_sync.current_site_price_items') as load:
            async def read(): return self.goods
            load.side_effect = read
            fake = Fake1C()
            with patch.object(fake, 'price_types', return_value=[dict(Description=n, Ref_Key=n, ВалютаЦены_Key=fake.rub, СпособЗаданияЦены='Формула') for n in ('Розница','ОПТ','СуперОПТ')]):
                with self.assertRaisesRegex(ValueError, 'не настроен на ручную установку'):
                    sync_saved_prices_only(fake, apply=False, folder=Path(d), stamp='test')
    def test_invoice_keeps_order_snapshot(self):
        p = SimpleNamespace(name='Товар', sku='123')
        order = SimpleNamespace(id=17, created_at=datetime(2026,11,8), customer_name='Покупатель',
            customer_phone='', total_amount=Decimal('3000'),
            items=[SimpleNamespace(product=p, price_at_time=Decimal('1500'), quantity=2)])
        result = invoice_data(order)
        self.assertEqual(result['total'], Decimal('3000'))
        self.assertEqual(result['rows'][0]['price'], Decimal('1500'))
