import hashlib
import json
import unittest
from datetime import datetime, timezone, timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import AsyncMock

from scripts.fetch_moba_catalog import CatalogFetcher, put_unique_product
from app.services.moba_parser import extract_products_from_html


def row(price=700):
    return dict(id=1,article='0012',name='Учебный дисплей',link='/catalog/example',price=1000,discountPrice=price)


class SourceFreshness(unittest.IsolatedAsyncioTestCase):
    async def test_previous_run_cache_is_reloaded_even_in_the_same_directory(self):
        with TemporaryDirectory() as folder:
            path=Path(folder);url='https://moba.ru/catalog/test/'
            cached=path/(hashlib.sha256(url.encode()).hexdigest()[:24]+'.json')
            cached.write_text(json.dumps(dict(fetched_at=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat(),products=[row(1)])))
            fetcher=CatalogFetcher(path)
            fetcher.request=AsyncMock(return_value=type('Response',(),{'text':json.dumps([row(700)]),'content':b'fresh'})())
            result=await fetcher.page(object(),'/catalog/test/',1)
            self.assertEqual(result['products'][0]['discountPrice'],700)
            fetcher.request.assert_awaited_once()
            await fetcher.page(object(),'/catalog/test/',1)
            fetcher.request.assert_awaited_once()  # same-run reuse only
            self.assertGreaterEqual(min(fetcher.page_times),fetcher.started_at)

    async def test_unicode_supplier_page_is_written_and_read_as_utf8(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            product = dict(row(), name='Дисплей OLED × 2')
            fetcher = CatalogFetcher(path)
            response = type('Response', (), {'text': json.dumps([product], ensure_ascii=False), 'content': b'data'})()
            fetcher.request = AsyncMock(return_value=response)
            result = await fetcher.page(object(), '/catalog/unicode/', 1)
            self.assertEqual(result['products'][0]['name'], 'Дисплей OLED × 2')
            url = 'https://moba.ru/catalog/unicode/'
            cache = path / (hashlib.sha256(url.encode()).hexdigest()[:24] + '.json')
            self.assertIn('×'.encode('utf-8'), cache.read_bytes())
            self.assertEqual(json.loads(cache.read_text(encoding='utf-8'))['products'][0]['name'], product['name'])
            await fetcher.page(object(), '/catalog/unicode/', 1)
            fetcher.request.assert_awaited_once()

    def test_conflicts_on_one_page_or_between_pages_cannot_be_hidden_by_dedup(self):
        with self.assertRaises(ValueError):
            extract_products_from_html(json.dumps([row(700),row(701)]),reject_conflicts=True)
        target={};put_unique_product(target,row(700))
        with self.assertRaises(ValueError):put_unique_product(target,row(701))
        put_unique_product(target,dict(row(700),_category='Другая категория'))
        self.assertEqual(len(target),1)
