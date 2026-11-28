import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import run_onec_sync as sync


class PublicationOrder(unittest.TestCase):
    def exercise(self, fail):
        events = []
        source = dict(catalog=[], receipts=[], purchase_prices=[], rub='rub')
        items = [dict(id='goods', sku='a', retail=1200, wholesale=1000, super_wholesale=900)]
        types = [dict(Description=name, Ref_Key=f'44444444-4444-4444-8444-{i:012}',
                      ВалютаЦены_Key='rub', СпособЗаданияЦены='Вручную') for i,name in enumerate(sync.TIERS)]
        fake = SimpleNamespace(snapshot=lambda: source, current_prices=lambda: {}, price_types=lambda: types, close=lambda: None)
        async def prepare(*args, **kw):
            if kw['apply']:
                self.assertEqual(kw['verified_items'], items)
                events.append('publish-site')
            else:
                events.append('plan-with-rollback')
            return items, {}
        def write(*args, **kw):
            events.append('verify-1c')
            if fail:
                raise ValueError('1C write failed')
            return []
        async def backup(*args):
            events.append('backup-site')
        cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            try:
                Path('moba.json').write_text(json.dumps(dict(complete=True, errors=[], products=[{'sku': 'a'}],
                    fetched_at=datetime.now(timezone.utc).isoformat())))
                settings = SimpleNamespace(MOBA_AUTO_PRICING_ENABLED=True, MOBA_SNAPSHOT_PATH='moba.json', ONEC_ODATA_URL='https://onec.example',
                    ONEC_ODATA_LOGIN='api', ONEC_ODATA_PASSWORD='test', ONEC_SOURCE_ONLY=True,
                    ONEC_PRICE_TYPE_PURCHASE='Закупочная')
                with patch.object(sync, 'settings', settings), patch.object(sync, 'OneCClient', return_value=fake), \
                     patch.object(sync, 'prepare', side_effect=prepare), patch.object(sync, 'return_prices', side_effect=write), \
                     patch.object(sync, 'save_site_backup', side_effect=backup), \
                     patch.object(sync, 'changed_price_rows', return_value=[]), patch('sys.argv', ['sync', '--apply']):
                    if fail:
                        with self.assertRaisesRegex(ValueError, '1C write failed'):
                            sync.main()
                    else:
                        sync.main()
            finally:
                os.chdir(cwd)
        return events

    def test_website_is_published_only_after_1c_verification(self):
        self.assertEqual(self.exercise(False), ['plan-with-rollback', 'backup-site', 'verify-1c', 'publish-site'])

    def test_failed_1c_write_never_publishes_site_prices(self):
        self.assertEqual(self.exercise(True), ['plan-with-rollback', 'backup-site', 'verify-1c'])
