"""A conflicting 17 Pro/Pro Max barcode must not block unrelated inventory."""
import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Product, MobaPrice, Category, City, Stock
from app.services import onec_exchange
from app.services.onec_identity import plan_catalog
from app.services.onec_inventory import stock_quantities
from tests.test_inventory_without_supplier import Adapter
import run_onec_sync as sync


def xml(*nodes):
    from xml.etree.ElementTree import Element, SubElement, tostring
    root = Element('Каталог')
    goods = SubElement(root, 'Товары')
    for guid, sku, name, deleted in nodes:
        item = SubElement(goods, 'Товар', {'Статус': 'Удален'} if deleted else {})
        for key, value in [('Ид', guid), ('Артикул', sku), ('Наименование', name)]:
            SubElement(item, key).text = value
    return tostring(root, encoding='utf-8')


class IdentityQuarantineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.temporary = TemporaryDirectory()
        self.mapping = Path(self.temporary.name) / 'mapping.json'
        self.mapping.write_text('{}', encoding='utf-8')
        category = Category(name='Parts', slug='parts')
        self.city = City(name='Самара', slug='samara', onec_warehouse_id='wh')
        self.db.add_all([category, self.city]); self.db.flush()
        self.glass = Product(sku='6954851255932', name='REMAX GL-27 iPhone 17 Pro Max',
                             slug='glass', category_id=category.id, onec_id='17-max',
                             purchase_price=175, price_base=270, price_card=270,
                             price_opt=220, price_super_opt=210, prices_locked=False)
        self.phone = Product(sku='phone', name='Battery', slug='phone', category_id=category.id,
                             onec_id='battery', purchase_price=100, price_base=420, price_card=420,
                             price_opt=280, price_super_opt=260, prices_locked=False)
        self.db.add_all([self.glass, self.phone]); self.db.flush()
        for p, quantity in ((self.glass, 7), (self.phone, 2)):
            self.db.add_all([Stock(product_id=p.id, city_id=self.city.id, quantity=quantity),
                            MobaPrice(sku=p.sku, name=p.name, price=200, our_base=p.price_base,
                                      our_card=p.price_card, our_opt=p.price_opt, our_super_opt=p.price_super_opt)])
        self.db.commit()
        self.adapter = Adapter(self.db)
        self.settings = SimpleNamespace(ONEC_CATALOG_MAP=str(self.mapping),
                                        ONEC_IMPORT_STOCKS=True, ONEC_IDENTITY_QUARANTINE_LIMIT=5)
        self.source = dict(catalog=[
            {'Ref_Key': '17-max', 'Description': self.glass.name, 'Артикул': self.glass.sku},
            {'Ref_Key': '17-pro', 'Description': 'REMAX GL-27 iPhone 17 Pro', 'Артикул': self.glass.sku},
            {'Ref_Key': 'battery', 'Description': 'Battery updated', 'Артикул': 'phone'}],
            barcodes=[], receipts=[], rub='rub', stock=dict(complete=True,
            warehouses=[{'Ref_Key': 'wh'}], balances=[
                {'Номенклатура_Key': '17-pro', 'Склад_Key': 'wh', 'ВНаличииBalance': 10},
                {'Номенклатура_Key': 'battery', 'Склад_Key': 'wh', 'ВНаличииBalance': 9}]))

    def tearDown(self):
        self.db.close(); self.engine.dispose(); self.temporary.cleanup()

    async def run_import(self, *, apply=True):
        with patch.object(sync, 'settings', self.settings), \
             patch.object(sync, 'AsyncSessionLocal', return_value=self.adapter), \
             patch.object(onec_exchange, '_catalog_maps', return_value=({}, {})), \
             patch.object(sync, 'save_private'), \
             patch.object(sync, 'purchase_costs', return_value=({
                 '17-max': {'cost': Decimal('900')}, '17-pro': {'cost': Decimal('800')},
                 'battery': {'cost': Decimal('150')}}, 0)):
            return await sync.update_inventory_without_pricing(self.source, apply=apply)

    async def test_real_collision_freezes_both_models_and_updates_unrelated_goods(self):
        before = await sync.business_snapshot(self.adapter)
        result = await self.run_import()
        after = await sync.business_snapshot(self.adapter)
        self.assertEqual(result['quarantine']['count'], 1)
        self.assertEqual(result['quarantine']['excluded_onec_ids'], ['17-max', '17-pro'])
        self.assertEqual(before['products'][self.glass.id], after['products'][self.glass.id])
        self.assertEqual(self.db.scalar(select(Stock.quantity).where(Stock.product_id == self.glass.id)), 7)
        self.assertEqual(self.db.scalar(select(Stock.quantity).where(Stock.product_id == self.phone.id)), 9)
        self.assertEqual(self.phone.purchase_price, 150)
        self.assertEqual(self.phone.name, 'Battery updated')
        self.assertEqual(before['moba_prices'][1], after['moba_prices'][1])
        self.assertTrue(result['selling_prices_preserved'])
        repeat = await self.run_import()
        self.assertEqual(repeat['stock_changed_rows'], 0)
        self.assertEqual(repeat['quarantine']['fingerprint'], result['quarantine']['fingerprint'])

    async def test_preview_rolls_back_catalog_cost_and_stock(self):
        before = await sync.business_snapshot(self.adapter)
        result = await self.run_import(apply=False)
        self.assertEqual(result['quarantine']['count'], 1)
        self.assertEqual(before, await sync.business_snapshot(self.adapter))

    async def test_cap_aborts_before_any_mutation(self):
        self.settings.ONEC_IDENTITY_QUARANTINE_LIMIT = 0
        before = await sync.business_snapshot(self.adapter)
        with patch.object(onec_exchange, 'import_catalog', side_effect=AssertionError('must not import')):
            with self.assertRaisesRegex(ValueError, 'quarantine limit'):
                await self.run_import()
        self.assertEqual(before, await sync.business_snapshot(self.adapter))

    async def test_corrected_source_clears_quarantine_without_persisted_skip_list(self):
        await self.run_import()
        self.source['catalog'][1]['Артикул'] = '6954851255933'
        result = await self.run_import()
        self.assertEqual(result['quarantine']['count'], 0)
        pro = self.db.scalar(select(Product).where(Product.onec_id == '17-pro'))
        self.assertIsNotNone(pro)
        self.assertEqual(pro.sku, '6954851255933')
        self.assertEqual(self.db.scalar(select(Stock.quantity).where(Stock.product_id == self.glass.id)), 0)
        self.assertEqual(self.db.scalar(select(Stock.quantity).where(Stock.product_id == pro.id)), 10)

    async def test_duplicate_new_batch_sku_and_unbound_first_binding_are_not_created(self):
        for unbound in (False, True):
            with self.subTest(unbound=unbound):
                if unbound:
                    self.glass.onec_id = None; self.db.commit()
                    sku = self.glass.sku
                else:
                    sku = 'new-sku'
                content = xml(('new-a', sku, 'Model A', False), ('new-b', sku, 'Model B', False))
                plan = await plan_catalog(self.adapter, content)
                self.assertEqual(plan.excluded_onec_ids, {'new-a', 'new-b'})
                before = await sync.business_snapshot(self.adapter)
                result = await onec_exchange.import_catalog(self.adapter, content, plan=plan)
                self.assertEqual(len(result.quarantined), 2)
                self.assertEqual(before, await sync.business_snapshot(self.adapter))
                if unbound:
                    self.assertIn(self.glass.id, plan.excluded_product_ids)

    async def test_mapped_sku_fallback_and_deleted_node_share_strict_identity_rules(self):
        content = xml(('incoming', 'unknown', 'Mapped name', False))
        with patch.object(onec_exchange, '_catalog_maps', return_value=({'mapped name': self.glass.sku}, {})):
            plan = await plan_catalog(self.adapter, content)
            self.assertEqual(plan.conflicts[0]['matched_by'], 'mapped_sku')
            result = await onec_exchange.import_catalog(self.adapter, content, plan=plan)
            self.assertEqual(result.quarantined, ['incoming'])
        deleted = xml(('incoming', self.glass.sku, 'Delete wrong model', True))
        plan = await plan_catalog(self.adapter, deleted)
        self.assertTrue(plan.conflicts[0]['deleted_node'])
        await onec_exchange.import_catalog(self.adapter, deleted, plan=plan)
        self.assertEqual(self.glass.is_active, 1)
        with self.assertRaises(ValueError):
            await onec_exchange.import_catalog(self.adapter, deleted)

    async def test_plan_rejects_a_different_source_and_duplicate_guid(self):
        content = xml(('incoming', self.glass.sku, 'Other model', False))
        plan = await plan_catalog(self.adapter, content)
        with self.assertRaises(ValueError):
            await onec_exchange.import_catalog(self.adapter, content + b' ', plan=plan)
        with self.assertRaises(ValueError):
            await plan_catalog(self.adapter, xml(('same', 'x', 'A', False), ('same', 'y', 'B', False)))

    def test_excluded_balances_still_validate_warehouses_quantities_and_variants(self):
        base = dict(complete=True, warehouses=[{'Ref_Key': 'wh'}])
        row = {'Номенклатура_Key': 'excluded', 'Склад_Key': 'wh', 'ВНаличииBalance': 10}
        for changes in ({'ВНаличииBalance': -1}, {'ВНаличииBalance': '1.5'},
                        {'ВНаличииBalance': 'NaN'}, {'КОтгрузкеBalance': 11},
                        {'Склад_Key': 'unknown'}, {'Характеристика_Key': 'variant'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                stock_quantities({**base, 'balances': [{**row, **changes}]}, {'wh': 1}, {},
                                 excluded_onec_ids={'excluded'})
        self.assertEqual(stock_quantities({**base, 'balances': [row]}, {'wh': 1}, {},
                                          excluded_onec_ids={'excluded'}), {})
        with self.assertRaises(ValueError):
            stock_quantities({**base, 'balances': [row]}, {'wh': 1}, {})

    async def test_accidental_price_or_quarantined_cost_change_rolls_back(self):
        original_import = onec_exchange.import_catalog
        for product, field in ((self.phone, 'price_opt'), (self.glass, 'purchase_price')):
            with self.subTest(field=field):
                before = await sync.business_snapshot(self.adapter)
                async def altered_import(*args, **kwargs):
                    result = await original_import(*args, **kwargs)
                    setattr(product, field, Decimal('9999'))
                    return result
                with patch.object(onec_exchange, 'import_catalog', side_effect=altered_import):
                    with self.assertRaisesRegex(ValueError, 'rolled back'):
                        await self.run_import()
                self.assertEqual(before, await sync.business_snapshot(self.adapter))

    def test_partial_report_never_claims_full_success(self):
        report = sync.inventory_result({'quarantine': {'count': 1}}, apply=True)
        self.assertEqual(report['status'], 'partial')
        self.assertFalse(report['prices_updated'])
        preview = sync.inventory_result({'quarantine': {'count': 1}}, apply=False)
        self.assertFalse(preview['inventory_applied'])
        self.assertIn('без записи', preview['message'])
        self.assertEqual(sync.inventory_result({'quarantine': {'count': 0}}, apply=True)['status'], 'ok')
