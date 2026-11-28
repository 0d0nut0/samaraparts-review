"""Offline checks: Telegram backups are marked sent only after every recipient confirms."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import send_backup


class BackupDeliveryTest(unittest.TestCase):
    def test_recipients_from_configured_admin(self):
        with patch.dict(os.environ, {'BACKUP_CHAT_IDS': '42, -10021, 42', 'ADMIN_ID': ''}):
            self.assertEqual(send_backup.recipients(), [-10021, 42])

    def test_admin_ids_never_grant_database_backup_access(self):
        with patch.dict(os.environ, {'BACKUP_CHAT_IDS': '', 'ADMIN_ID': '42', 'ADMIN_IDS': '43,44'}):
            self.assertEqual(send_backup.recipients(), [])

    def test_invalid_backup_recipient_is_not_partially_accepted(self):
        with patch.dict(os.environ, {'BACKUP_CHAT_IDS': '42, other43', 'ADMIN_ID': '99'}):
            self.assertEqual(send_backup.recipients(), [])
        with patch.dict(os.environ, {'BACKUP_CHAT_IDS': '42, 43', 'ADMIN_ID': '99'}):
            self.assertEqual(send_backup.recipients(), [42, 43])

    def test_missing_recipient_or_token_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'backup.sql.gz'
            path.write_bytes(b'fake sample')
            self.assertFalse(send_backup.send_backup(path, '', [42]))
            self.assertFalse(send_backup.send_backup(path, 'test-token', []))

    def test_partial_delivery_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'backup.sql.gz'
            path.write_bytes(b'fake sample')
            success = Mock(status_code=200)
            success.json.return_value = {'ok': True}
            failure = Mock(status_code=429)
            with patch.object(send_backup.httpx, 'post', side_effect=[success, failure]) as post:
                self.assertFalse(send_backup.send_backup(path, 'test-token', [42, 43]))
            self.assertEqual(post.call_count, 2)

    def test_all_deliveries_confirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'backup.sql.gz'
            path.write_bytes(b'fake sample')
            response = Mock(status_code=200)
            response.json.return_value = {'ok': True}
            with patch.object(send_backup.httpx, 'post', return_value=response):
                self.assertTrue(send_backup.send_backup(path, 'test-token', [42]))

    def test_network_error_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'backup.sql.gz'
            path.write_bytes(b'fake sample')
            with patch.object(send_backup.httpx, 'post', side_effect=OSError('network down')):
                self.assertFalse(send_backup.send_backup(path, 'test-token', [42]))
