import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services import price_publication


class ManualPurchasePublicationTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_purchase_type_prevents_all_1c_price_writes(self):
        client = SimpleNamespace(
            rows=lambda *args: [{'Ref_Key': 'rub', 'Code': '643'}],
            price_types=lambda: [],
            ensure_types=lambda *args: self.fail('must validate purchase type before creating types'),
            close=lambda: None,
        )
        settings = SimpleNamespace(ONEC_SOURCE_ONLY=True, ONEC_ODATA_URL='https://example.invalid',
                                   ONEC_ODATA_LOGIN='test', ONEC_ODATA_PASSWORD='test',
                                   ONEC_PRICE_TYPE_PURCHASE='Закупочная')
        locking = SimpleNamespace(flock=lambda *args: None, LOCK_EX=1, LOCK_NB=2)
        feed = {'items': [{'sku': '23102', 'id': 'id', 'purchase': 208}]}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(price_publication, 'settings', settings), \
                 patch.object(price_publication, 'fcntl', locking), \
                 patch.object(price_publication, 'Path', return_value=Path(directory)), \
                 patch.object(price_publication.onec_exchange, 'price_feed', AsyncMock(return_value=feed)), \
                 patch('run_onec_sync.save_site_backup', new=AsyncMock()), \
                 patch('app.services.onec_odata.OneCClient', return_value=client):
                with self.assertRaisesRegex(ValueError, 'закупочной цены'):
                    async with price_publication.verified_publication(
                        SimpleNamespace(flush=AsyncMock()), ['23102'], require_purchase=True
                    ):
                        self.fail('must not publish the site without 1C purchase validation')

    async def test_only_explicit_purchase_cells_are_published(self):
        from contextlib import ExitStack
        from unittest.mock import Mock
        feed = {'items': [dict(sku='a', id='a', purchase=100, retail=156, wholesale=130, super_wholesale=117),
                          dict(sku='b', id='b', purchase=None, retail=240, wholesale=200, super_wholesale=None)]}
        settings = SimpleNamespace(ONEC_SOURCE_ONLY=True, ONEC_ODATA_URL='https://example.invalid',
                                   ONEC_ODATA_LOGIN='test', ONEC_ODATA_PASSWORD='test', ONEC_PRICE_TYPE_PURCHASE='Закупочная')
        from app.services.onec_odata import TIERS
        types = [{'Description':name,'Ref_Key':f'44444444-4444-4444-8444-{i:012}',
                  'ВалютаЦены_Key':'rub','СпособЗаданияЦены':'Вручную'} for i, name in enumerate(TIERS)]
        current = {}
        client = SimpleNamespace(rows=lambda *args: [{'Ref_Key':'rub','Code':'643'}],
            price_types=lambda: types + [{'Description':'Закупочная','Ref_Key':'cost','ВалютаЦены_Key':'rub','СпособЗаданияЦены':'Вручную'}],
            ensure_types=lambda *args: {'retail':'ret','wholesale':'opt','super_wholesale':'sup'},
            current_prices=lambda: current, close=lambda: None)
        locking = SimpleNamespace(flock=lambda *args: None, LOCK_EX=1, LOCK_NB=2)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(patch.object(price_publication,'settings',settings))
            stack.enter_context(patch.object(price_publication,'fcntl',locking))
            stack.enter_context(patch.object(price_publication,'Path',return_value=Path(directory)))
            stack.enter_context(patch.object(price_publication.onec_exchange,'price_feed',AsyncMock(return_value=feed)))
            stack.enter_context(patch('app.services.onec_odata.OneCClient',return_value=client))
            stack.enter_context(patch('run_onec_sync.save_private'))
            stack.enter_context(patch('run_onec_sync.save_site_backup',new=AsyncMock()))
            def posted(client, rows, **kwargs):
                for row in rows:
                    current[(row['Номенклатура_Key'],row['ВидЦены_Key'])] = row
                return []
            publish=stack.enter_context(patch('run_onec_sync.return_prices',side_effect=posted))
            async with price_publication.verified_publication(SimpleNamespace(flush=AsyncMock()),['a','b'],purchase_skus={'a'}):
                publish.assert_called_once()  # 1C verification must precede site commit
            costs=[r for r in publish.call_args.args[1] if r['ВидЦены_Key']=='cost']
            self.assertEqual([(r['Номенклатура_Key'], r['Цена']) for r in costs], [('a',100)])
            self.assertIsNone(feed['items'][1]['purchase'])
