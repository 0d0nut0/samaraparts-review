from decimal import Decimal
import unittest
from xml.etree.ElementTree import fromstring

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Category, City, InventoryTransaction, MobaPrice, Product, Stock
from app.models.order import OrderStatus
from app.models.product import ProductBarcode
from app.services.barcode_sync import reconcile, xml_codes
from app.services.order_service import create_order, change_order_status, OrderError
from app.services.pricing import buyer_prices
from tests.test_inventory_without_supplier import Adapter


class Database(Adapter):
    async def get(self, entity, key):
        return self.db.get(entity, key)


class ServiceOriginalFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.db = Database(self.session)
        self.city = City(name='Самара', slug='samara')
        category = Category(name='Дисплеи', slug='screens')
        self.session.add_all([self.city, category])
        self.session.flush()
        self.product = Product(name='Дисплей SP', sku='sp-screen', slug='screen',
                               onec_id='stable-guid', category_id=category.id)
        self.other = Product(name='Шлейф', sku='cable', slug='cable',
                             onec_id='other-guid', category_id=category.id)
        self.session.add_all([self.product, self.other])
        self.session.flush()
        self.offer = MobaPrice(sku='sp-screen', name='Дисплей SP', price=0,
                               sp_source='https://sota78.ru/catalog/example/',
                               sp_retail=Decimal('5880.55'), sp_wholesale=Decimal('4950.45'),
                               sp_delivery='3–4 дня')
        self.stock = Stock(product_id=self.product.id, city_id=self.city.id, quantity=1)
        self.session.add_all([self.offer, self.stock])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_rounded_supplier_prices_for_all_account_roles(self):
        self.assertEqual(buyer_prices(self.offer, False)['price'], Decimal('5890'))
        for tier in ('retail', 'wholesale', 'super_wholesale'):
            self.assertEqual(buyer_prices(self.offer, False, authenticated=True,
                                          price_type=tier)['price'], Decimal('4960'))

    async def test_mixed_order_cancel_restore_only_moves_physical_stock(self):
        lines = [dict(sku='sp-screen', qty=3, price='5890', quoted_preorder=2)]
        order = await create_order(self.db, None, self.city.id, lines, 'Проверка', '00000000000')
        self.assertEqual(order.total_amount, Decimal('17670'))
        self.assertEqual((order.items[0].preorder_quantity, order.items[0].preorder_delivery), (2, '3–4 дня'))
        self.assertEqual(self.stock.quantity, 0)
        await change_order_status(self.db, order.id, OrderStatus.CANCELLED, None)
        self.assertEqual(self.stock.quantity, 1)
        await change_order_status(self.db, order.id, OrderStatus.CANCELLED, None)
        await change_order_status(self.db, order.id, OrderStatus.PENDING, None)
        self.assertEqual(self.stock.quantity, 0)
        deltas = self.session.scalars(select(InventoryTransaction.quantity).order_by(InventoryTransaction.id))
        self.assertEqual(list(deltas), [-1, 1, -1])

    async def test_checkout_requires_current_split(self):
        with self.assertRaises(OrderError):
            await create_order(self.db, None, self.city.id,
                               [dict(sku='sp-screen', qty=3, price='5890', quoted_preorder=3)], 'Тест', '000')
        self.assertEqual(self.stock.quantity, 1)

    async def test_barcode_change_conflict_and_idempotence(self):
        self.assertIsNone(xml_codes(fromstring('<Товар/>')))
        self.assertEqual(xml_codes(fromstring('<Товар><Штрихкоды/></Товар>')), [])
        incoming = [('stable-guid', ['00001', '00002'])]
        await reconcile(self.db, incoming, apply=True)
        self.assertEqual((await reconcile(self.db, incoming))[0]['status'], 'совпадает')
        conflicts = await reconcile(self.db, [('other-guid', ['00002'])], apply=True)
        self.assertEqual(conflicts[0]['status'], 'конфликт')
        await reconcile(self.db, [('stable-guid', ['00002', '00003'])], apply=True)
        self.session.flush()
        self.assertEqual(list(self.session.scalars(select(ProductBarcode.value).order_by(ProductBarcode.value))),
                         ['00002', '00003'])
        self.assertEqual(self.product.sku, 'sp-screen')
        await reconcile(self.db, [('stable-guid', [])], apply=True)
        self.assertIsNone(self.product.barcode)
        self.assertFalse(self.session.scalars(select(ProductBarcode)).first())

    async def test_removed_supplier_line_withdraws_offer_without_altering_store_prices(self):
        from pathlib import Path
        from unittest.mock import patch
        from datetime import datetime
        import json
        from tempfile import TemporaryDirectory
        from app.services import sp_offers

        self.product.price_base = Decimal('7200')
        self.offer.our_base = Decimal('7200')
        self.offer.sp_checked_at = datetime.now(sp_offers.MOSCOW)
        row = dict(sku=self.product.sku, guid=self.product.onec_id,
                   name=self.product.name, url=self.offer.sp_source)
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / 'verified.json'
            manifest.write_text(json.dumps([row]))
            with patch.object(sp_offers, 'MANIFEST', manifest), patch.object(
                    sp_offers, 'read_feed', return_value=(datetime.now(sp_offers.MOSCOW), {})):
                changes, _ = await sp_offers.prepare(self.db, b'')
                self.assertEqual(changes[0]['status'], 'снять предложение')
                await sp_offers.apply(self.db, changes)
                self.assertIsNone(self.offer.sp_delivery)
                self.assertIsNone(self.offer.sp_retail)
                self.assertEqual(self.stock.quantity, 1)
                self.assertEqual(buyer_prices(self.offer, False)['price'], 7200)
                repeated, _ = await sp_offers.prepare(self.db, b'')
                self.assertIsNone(repeated[0]['new'])

    async def test_paused_preorder_survives_supplier_refresh(self):
        from pathlib import Path
        from unittest.mock import patch
        from datetime import datetime
        import json
        from tempfile import TemporaryDirectory
        from app.services import sp_offers

        self.offer.sp_preorder_paused = True
        self.offer.sp_delivery = None
        row = dict(sku=self.product.sku, guid=self.product.onec_id,
                   name=self.product.name, url=self.offer.sp_source)
        feed = {sp_offers.norm(self.product.name): [([Decimal('1000'), Decimal('900')], True)]}
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / 'verified.json'
            manifest.write_text(json.dumps([row]))
            with patch.object(sp_offers, 'MANIFEST', manifest), patch.object(
                    sp_offers, 'read_feed', return_value=(datetime.now(sp_offers.MOSCOW), feed)):
                changes, _ = await sp_offers.prepare(self.db, b'')
                self.assertEqual(changes[0]['new'], ['1000.00', '900.00', None])
                await sp_offers.apply(self.db, changes)
                self.assertIsNone(self.offer.sp_delivery)
                self.assertEqual(self.offer.sp_wholesale, 900)
