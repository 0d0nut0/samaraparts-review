"""Opt-in disposable PostgreSQL HTTP flow, using the same guard as shop integration."""
import asyncio
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import NullPool
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.database import get_db
from app.models import Product, Category, MobaPrice, PriceImportBatch, ProductPriceEvidence, City, Stock
from app.models.user import UserRole
from app.routers import excel_prices as routes
from app.services import excel_prices as excel
from test_excel_price_master import entry

TEST_DB = os.environ.get('PARTS_TEST_DATABASE_URL')
if TEST_DB:
    from sqlalchemy.engine import make_url
    if not make_url(TEST_DB).database.endswith('_test'):
        raise RuntimeError('Disposable integration database must end in _test')


class LegacyGuard(unittest.IsolatedAsyncioTestCase):
    async def test_enabled_excel_blocks_legacy_price_and_csv_writes(self):
        from unittest.mock import AsyncMock
        from app.routers.admin import admin_price_save, manual_bulk_prices_action, product_prices_lock
        from fastapi import HTTPException
        request=SimpleNamespace(session={'price_editor_csrf':'test','manual_bulk_csrf':'test','prices_lock_csrf':'test'},
                                form=AsyncMock(return_value={'csrf':'test','token':'test','action':'apply'}))
        db=SimpleNamespace(get=AsyncMock(),execute=AsyncMock(),commit=AsyncMock())
        with patch.object(settings,'EXCEL_PRICES_WRITE_ENABLED',True):
            a=await admin_price_save(1,request,db=db,admin=object())
            b=await manual_bulk_prices_action(request,db=db,admin=object())
            with self.assertRaises(HTTPException) as error:
                await product_prices_lock(1,request,db=db,admin=object())
            self.assertEqual(error.exception.status_code,409)
        self.assertIn('/admin/excel-prices',a.headers['location'])
        self.assertIn('/admin/excel-prices',b.headers['location'])
        db.get.assert_not_awaited(); db.execute.assert_not_awaited(); db.commit.assert_not_awaited()


@unittest.skipUnless(TEST_DB,'Needs disposable PARTS_TEST_DATABASE_URL')
class ExcelHTTPFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine=create_async_engine(TEST_DB.replace('postgresql://','postgresql+psycopg://'),poolclass=NullPool)
        self.session=async_sessionmaker(self.engine,expire_on_commit=False)
        self.sku='excel-test-'+uuid4().hex
        self.owner=-int(uuid4().hex[:6],16)
        self.admin=SimpleNamespace(id=self.owner,display_name='Тест',role=UserRole.ADMIN,is_superuser=True)
        async with self.session() as db:
            category=Category(name=self.sku,slug=self.sku); db.add(category); await db.flush()
            self.category_id=category.id
            p=Product(sku=self.sku,name=entry()['name'],slug=self.sku,category_id=category.id,
                onec_id=str(uuid4()),purchase_price=500,is_active=1,price_base=700,price_card=700,
                price_opt=600,price_super_opt=550,prices_locked=False)
            city = City(name=self.sku, slug=self.sku)
            db.add_all([p, city]); await db.flush()
            self.city_id = city.id
            db.add(Stock(product_id=p.id, city_id=city.id, quantity=17))
            await db.commit(); self.p=p
        self.app=FastAPI()
        self.app.add_middleware(SessionMiddleware,secret_key='isolated-excel-test-key')
        self.app.include_router(routes.router)
        async def database():
            async with self.session() as db: yield db
        self.app.dependency_overrides[get_db]=database
        for route in routes.router.routes:
            for dep in route.dependant.dependencies:
                if getattr(dep.call,'__name__','')=='dependency':
                    self.app.dependency_overrides[dep.call]=lambda:self.admin
        @self.app.get('/test-session')
        async def session(request: __import__('fastapi').Request):
            return {'csrf':routes.csrf(request)}
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://testserver')
        self.token=(await self.client.get('/test-session')).json()['csrf']
        self.tmp=tempfile.TemporaryDirectory()
        @contextmanager
        def lock(): yield Path(self.tmp.name)
        self.lock_patch=patch.object(routes,'sync_lock',lock); self.lock_patch.start()
        initial = entry(sku=self.sku, onec_id=self.p.onec_id, moba_at=datetime.now(timezone.utc).isoformat())
        self.supplier = dict(complete=True, errors=[], fetched_at=initial['moba_at'], products=[dict(
            article=initial['moba_sku'],name=initial['moba_name'],link=initial['moba_url'],price=9999,discountPrice=560)])
        self.supplier_patch=patch('app.services.price_center.load_supplier',side_effect=lambda *a,**kw:self.supplier)
        self.supplier_patch.start()

    async def asyncTearDown(self):
        self.supplier_patch.stop()
        self.lock_patch.stop(); self.tmp.cleanup(); await self.client.aclose()
        async with self.session() as db:
            await db.execute(delete(ProductPriceEvidence).where(ProductPriceEvidence.sku==self.sku))
            await db.execute(delete(PriceImportBatch).where(PriceImportBatch.owner_id==self.owner))
            await db.execute(delete(MobaPrice).where(MobaPrice.sku==self.sku))
            await db.execute(delete(Stock).where(Stock.product_id==self.p.id))
            await db.execute(delete(Product).where(Product.sku==self.sku))
            await db.execute(delete(City).where(City.id==self.city_id))
            await db.execute(delete(Category).where(Category.id==self.category_id))
            await db.commit()
        await self.engine.dispose()

    async def preview(self, *, csv=False, supplied_price=560, snapshot_price=560):
        stamp = datetime.now(timezone.utc).isoformat()
        row = entry(sku=self.sku, onec_id=self.p.onec_id, moba_at=stamp, moba_opt=supplied_price)
        snapshot = dict(fetched_at=stamp, products=[dict(article=row['moba_sku'], link=row['moba_url'],
            name=row['moba_name'], price=9999, discountPrice=snapshot_price)])
        self.supplier = snapshot
        data = excel.csv_bytes([row]) if csv else excel.workbook_bytes([row])
        with patch('app.services.price_center.load_supplier', return_value=snapshot):
            response = await self.client.post('/admin/excel-prices/preview', data={'csrf':self.token},
                files={'file':('prices.csv' if csv else 'prices.xlsx', data)})
        self.assertEqual(response.status_code,303,response.text)
        return response.headers['location'].rsplit('/',1)[1]

    async def test_csv_preview_rejects_regular_moba_price_even_with_checkbox(self):
        key = await self.preview(csv=True, supplied_price=9999)
        row = (await self.batch(key)).payload['preview'][0]
        self.assertIn('discountPrice', ' '.join(row['errors']))
        self.assertEqual((await self.confirm(key)).status_code, 409)
        self.assertEqual((await self.current_product()).price_opt, 600)

    async def test_below_cost_wholesale_is_blocked(self):
        key = await self.preview(supplied_price=490, snapshot_price=490)
        self.assertTrue((await self.batch(key)).payload['preview'][0]['errors'])
        self.assertEqual((await self.confirm(key)).status_code, 409)
        self.assertEqual((await self.current_product()).price_opt, 600)

    async def test_old_batches_cannot_be_confirmed_after_pricing_policy_update(self):
        key = await self.preview()
        async with self.session() as db:
            batch = await db.get(PriceImportBatch, key)
            batch.state_hash = 'previous-policy'
            await db.commit()
        self.assertEqual((await self.confirm(key)).status_code, 409)

    async def batch(self,key):
        async with self.session() as db: return await db.get(PriceImportBatch,key)

    async def current_product(self):
        async with self.session() as db:
            return (await db.execute(select(Product).where(Product.sku==self.sku))).scalar_one()

    async def confirm(self,key):
        return await self.client.post(f'/admin/excel-prices/{key}/confirm',data={'csrf':self.token,'approve':'ДА'})

    def enabled(self):
        from contextlib import ExitStack
        stack=ExitStack()
        for key,value in dict(EXCEL_PRICES_WRITE_ENABLED=True,ONEC_SOURCE_ONLY=True,MOBA_AUTO_PRICING_ENABLED=False).items():
            stack.enter_context(patch.object(settings,key,value))
        stack.enter_context(patch('app.services.onec_odata.OneCClient',return_value=MagicMock()))
        return stack

    async def test_preview_confirm_publish_and_retry_are_distinct(self):
        key=await self.preview()
        self.assertEqual((await self.current_product()).price_opt,600)
        self.assertEqual((await self.batch(key)).state,'preview')
        self.assertEqual((await self.confirm(key)).status_code,303)
        self.assertEqual((await self.batch(key)).state,'confirmed')
        def publish(*args,**kw):
            # Called only after durable applying state is committed.
            journal = Path(self.tmp.name) / f'publication-excel-{key}.json'
            journal.write_text(json.dumps(dict(state='onec_verified')))
            return dict(products=1,documents=[],verified_at=datetime.now(timezone.utc).isoformat(),publication_journal=journal.name)
        with self.enabled(), patch('app.services.excel_price_publication.publish',side_effect=publish) as send:
            response=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
            self.assertEqual(response.status_code,303,response.text)
            repeated=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
            self.assertEqual(repeated.status_code,409)
            self.assertEqual(send.call_count,1)
        p=await self.current_product()
        self.assertEqual((p.price_opt,p.price_super_opt,p.price_base,p.purchase_price),(560,550,680,500))
        self.assertFalse(p.prices_locked)
        self.assertEqual(json.loads((Path(self.tmp.name)/f'publication-excel-{key}.json').read_text())['state'],'complete')
        async with self.session() as db:
            self.assertEqual(await db.scalar(select(Stock.quantity).where(Stock.product_id == p.id)), 17)
        self.assertEqual((await self.batch(key)).state,'verified')

    async def test_changed_cost_between_preview_and_confirm_is_rejected(self):
        key=await self.preview()
        async with self.session() as db:
            p=(await db.execute(select(Product).where(Product.sku==self.sku))).scalar_one()
            p.purchase_price=600; await db.commit()
        self.assertEqual((await self.confirm(key)).status_code,409)
        self.assertEqual((await self.batch(key)).state,'preview')

    async def test_changed_guid_between_confirmation_and_publish_is_rejected(self):
        key=await self.preview(); await self.confirm(key)
        async with self.session() as db:
            p=(await db.execute(select(Product).where(Product.sku==self.sku))).scalar_one()
            p.onec_id=str(uuid4()); await db.commit()
        with self.enabled(),patch('app.services.excel_price_publication.publish') as send:
            response=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
            self.assertEqual(response.status_code,409); send.assert_not_called()

    async def test_timeout_keeps_site_old_and_requires_review_without_retry(self):
        key=await self.preview(); await self.confirm(key)
        with self.enabled(),patch('app.services.excel_price_publication.publish',side_effect=TimeoutError('possibly posted')) as send:
            for _ in range(2):
                response=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
                self.assertEqual(response.status_code,409)
            self.assertEqual(send.call_count,1)
        self.assertEqual((await self.current_product()).price_opt,600)
        self.assertEqual((await self.batch(key)).state,'review_required')

    async def test_default_write_switch_blocks_before_network(self):
        key=await self.preview(); await self.confirm(key)
        with patch.object(settings,'EXCEL_PRICES_WRITE_ENABLED',False),patch('app.services.excel_price_publication.publish') as send:
            response=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
            self.assertEqual(response.status_code,409); send.assert_not_called()
        self.assertEqual((await self.batch(key)).state,'confirmed')

    async def test_crash_left_in_applying_is_never_retried(self):
        key=await self.preview(); await self.confirm(key)
        async with self.session() as db:
            batch=await db.get(PriceImportBatch,key); batch.state='applying'; await db.commit()
        with self.enabled(),patch('app.services.excel_price_publication.publish') as send:
            response=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
            self.assertEqual(response.status_code,409); send.assert_not_called()

    async def test_csrf_owner_and_confirmation_checks(self):
        key=await self.preview()
        response=await self.client.post(f'/admin/excel-prices/{key}/confirm',data={'csrf':'wrong','approve':'ДА'})
        self.assertEqual(response.status_code,403)
        response=await self.client.post(f'/admin/excel-prices/{key}/confirm',data={'csrf':self.token})
        self.assertEqual(response.status_code,409)
        self.admin.id-=1
        response=await self.client.post(f'/admin/excel-prices/{key}/confirm',data={'csrf':self.token,'approve':'ДА'})
        self.assertEqual(response.status_code,404)
        self.admin.id+=1

    async def test_expired_batch_cannot_be_confirmed(self):
        key=await self.preview()
        async with self.session() as db:
            batch=await db.get(PriceImportBatch,key); batch.expires_at=datetime.now(timezone.utc)-timedelta(seconds=1)
            await db.commit()
        self.assertEqual((await self.confirm(key)).status_code,409)

    async def test_html_preview_renders_actual_old_and_new_prices(self):
        key=await self.preview()
        response=await self.client.get(f'/admin/excel-prices/{key}')
        self.assertEqual(response.status_code,200,response.text)
        self.assertIn('Подтвердить пакет',response.text)
        self.assertIn('600.00',response.text)
        self.assertIn('680',response.text)

    async def test_mapping_change_after_preview_invalidates_confirmation(self):
        key=await self.preview()
        async with self.session() as db:
            db.add(ProductPriceEvidence(sku=self.sku,barcode='2000000000022',moba_sku='changed-supplier',batch_id='another-batch',evidence={}))
            await db.commit()
        self.assertEqual((await self.confirm(key)).status_code,409)

    async def test_existing_mapping_to_other_sku_blocks(self):
        async with self.session() as db:
            db.add(ProductPriceEvidence(sku=self.sku+'-other',barcode='2000000000022',
                moba_sku='example-moba-001',batch_id='test',evidence={}))
            await db.commit()
        try:
            key=await self.preview()
            self.assertEqual((await self.confirm(key)).status_code,409)
        finally:
            async with self.session() as db:
                await db.execute(delete(ProductPriceEvidence).where(ProductPriceEvidence.sku==self.sku+'-other')); await db.commit()

    def editor_form(self, mode='Ручная'):
        return dict(csrf=self.token,mode=mode,manual_opt='1750',markup_percent='30',
                    super_factor='0.95',retail_factor='1.5',barcode='2000000000022',
                    cost_source='Учебное поступление',cost_confirmed='ДА',reviewer='Тест')

    async def publish_fake(self,key):
        with self.enabled(),patch('app.services.excel_price_publication.publish',return_value=dict(products=1,documents=[],verified_at='test')):
            return await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})

    async def test_site_editor_saves_manual_without_moba_and_refresh_skips_it(self):
        response=await self.client.post(f'/admin/excel-prices/product/{self.p.id}/preview',data=self.editor_form())
        self.assertEqual(response.status_code,303,response.text);key=response.headers['location'].rsplit('/',1)[1]
        self.assertFalse((await self.batch(key)).payload['preview'][0]['errors'])
        self.assertEqual((await self.current_product()).price_opt,600)
        self.assertEqual((await self.confirm(key)).status_code,303)
        self.assertEqual((await self.publish_fake(key)).status_code,303)
        async with self.session() as db:
            policy=await db.get(ProductPriceEvidence,self.sku)
            self.assertEqual(policy.pricing_mode,'manual');self.assertIsNone(policy.moba_sku)
        p=await self.current_product();self.assertEqual((p.price_opt,p.price_super_opt,p.price_base),(1750,550,2100))
        with patch.object(routes,'read_onec_source') as read:
            response=await self.client.post('/admin/excel-prices/refresh-preview',data={'csrf':self.token})
            self.assertEqual(response.status_code,409);read.assert_not_called()

    async def test_cost_refresh_reads_new_cost_and_keeps_it_staged_until_verified(self):
        from unittest.mock import AsyncMock
        from test_excel_price_publication import OneCFake
        response=await self.client.post(f'/admin/excel-prices/product/{self.p.id}/preview',data=self.editor_form('По закупке'))
        key=response.headers['location'].rsplit('/',1)[1];await self.confirm(key);await self.publish_fake(key)
        source=OneCFake().source
        source['catalog'][0]['Ref_Key']=self.p.onec_id
        source['barcodes'][0]['Номенклатура_Key']=self.p.onec_id
        source['receipts'][0]['Товары'][0].update(Номенклатура_Key=self.p.onec_id,Сумма=1200)
        with patch.object(routes,'read_onec_source',new=AsyncMock(return_value=source)):
            response=await self.client.post('/admin/excel-prices/refresh-preview',data={'csrf':self.token})
        self.assertEqual(response.status_code,303,response.text);key=response.headers['location'].rsplit('/',1)[1]
        row=(await self.batch(key)).payload['preview'][0]
        self.assertFalse(row['errors']);self.assertEqual(row['prices']['opt'],'740')
        self.assertEqual((await self.current_product()).purchase_price,500)
        self.assertEqual((await self.confirm(key)).status_code,303)
        self.assertEqual((await self.publish_fake(key)).status_code,303)
        p=await self.current_product()
        self.assertEqual((p.purchase_price,p.price_opt,p.price_super_opt,p.price_base),(600,740,550,890))

    async def test_catalogue_and_site_editor_render_without_excel(self):
        page=await self.client.get('/admin/excel-prices',params={'q':self.sku})
        self.assertEqual(page.status_code,200,page.text);self.assertIn('Настроить цену',page.text)
        page=await self.client.get(f'/admin/excel-prices/product/{self.p.id}')
        self.assertEqual(page.status_code,200,page.text);self.assertIn('Ручной ОПТ',page.text)

    async def test_mode_change_of_locked_manual_needs_explicit_permission(self):
        async with self.session() as db:
            p=(await db.execute(select(Product).where(Product.sku==self.sku))).scalar_one()
            p.prices_locked=True
            db.add(ProductPriceEvidence(sku=self.sku,barcode='2000000000022',pricing_mode='manual',moba_sku=None,batch_id='old',evidence={}))
            await db.commit()
        response=await self.client.post(f'/admin/excel-prices/product/{self.p.id}/preview',data=self.editor_form('По закупке'))
        key=response.headers['location'].rsplit('/',1)[1]
        self.assertEqual((await self.confirm(key)).status_code,409)
        response=await self.client.post(f'/admin/excel-prices/{key}/confirm',data={'csrf':self.token,'approve':'ДА','allow_locked':'ДА'})
        self.assertEqual(response.status_code,303,response.text)

    async def test_change_after_durable_intent_is_refreshed_before_network_write(self):
        key=await self.preview();await self.confirm(key)
        original=routes.owned_batch;calls=0
        async def interleave(*args,**kwargs):
            nonlocal calls
            calls+=1
            if calls==2:
                async with self.session() as other:
                    p=(await other.execute(select(Product).where(Product.sku==self.sku))).scalar_one()
                    p.price_opt=601;await other.commit()
            return await original(*args,**kwargs)
        with self.enabled(),patch.object(routes,'owned_batch',side_effect=interleave),patch('app.services.excel_price_publication.publish') as send:
            response=await self.client.post(f'/admin/excel-prices/{key}/publish',data={'csrf':self.token,'publish':'ДА'})
            self.assertEqual(response.status_code,409);send.assert_not_called()
        self.assertEqual((await self.current_product()).price_opt,601)
        self.assertEqual((await self.batch(key)).state,'review_required')
