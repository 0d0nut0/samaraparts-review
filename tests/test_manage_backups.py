"""No unconfirmed Telegram archive is silently rotated out of the last 3 slots."""
import gzip
import tempfile
import unittest
from pathlib import Path

from scripts.manage_backups import cycle, daily_backups, sent_marker, verify_gzip


class BackupRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.created = []
        self.delivered = []

    def archive(self, day, confirmed=False, *, valid=True):
        path = self.folder / f'partsbot_{day}.sql.gz'
        if valid:
            with gzip.open(path, 'wb') as dest:
                dest.write(f'-- SQL {day}\n'.encode())
        else:
            path.write_bytes(b'bad archive')
        if confirmed:
            sent_marker(path).write_text('confirmed\n', encoding='ascii')
        return path

    def creator(self, path, dumper):
        self.created.append(path.name)
        with gzip.open(path, 'wb') as dest:
            dest.write(b'-- SQL test\n')

    def sender(self, path):
        self.delivered.append(path.name)
        return True

    def run_cycle(self, day='2026-11-10', *, enabled=True, sender=None):
        return cycle(self.folder, 'pg_dump', day=day, enabled=enabled,
                     creator=self.creator, sender=self.sender if sender is None else sender)

    def test_rotates_oldest_confirmed_archives_but_keeps_three(self):
        older = self.archive('2026-11-07', confirmed=True)
        self.archive('2026-11-08', confirmed=True)
        self.archive('2026-11-09', confirmed=True)
        result = self.run_cycle()
        self.assertFalse(older.exists())
        self.assertFalse(sent_marker(older).exists())
        self.assertEqual(len(daily_backups(self.folder)), 3)
        self.assertTrue(sent_marker(self.folder / 'partsbot_2026-11-10.sql.gz').exists())
        self.assertEqual(result['removed'], 1)
        self.assertEqual(result['delivered'], 1)

    def test_failed_telegram_prevents_deletion_and_reports_blocked_cycle(self):
        paths = [self.archive(f'2026-11-0{day}') for day in (7, 8, 9)]
        result = self.run_cycle(sender=lambda path: False)
        self.assertTrue(result['blocked'])
        self.assertEqual(result['delivery_failed'], 3)
        self.assertEqual(len(daily_backups(self.folder)), 3)
        self.assertFalse(self.created)
        self.assertTrue(all(path.exists() for path in paths))

    def test_delayed_delivery_retries_oldest_first_then_creates_today(self):
        old = self.archive('2026-11-07')
        self.archive('2026-11-08')
        self.archive('2026-11-09')
        result = self.run_cycle()
        self.assertEqual(self.delivered[:3], [
            'partsbot_2026-11-07.sql.gz', 'partsbot_2026-11-08.sql.gz',
            'partsbot_2026-11-09.sql.gz'])
        self.assertEqual(result['delivered'], 4)
        self.assertFalse(old.exists())
        self.assertTrue(sent_marker(self.folder / 'partsbot_2026-11-10.sql.gz').exists())

    def test_explicit_local_only_mode_rotates_without_telegram(self):
        old = self.archive('2026-11-07')
        self.archive('2026-11-08')
        self.archive('2026-11-09')
        result = self.run_cycle(enabled=False)
        self.assertFalse(old.exists())
        self.assertEqual(result['removed'], 1)
        self.assertEqual(result['delivered'], 0)
        self.assertEqual(len(daily_backups(self.folder)), 3)
        self.assertFalse(self.delivered)

    def test_repeat_hourly_cycle_does_not_recreate_or_resend_confirmed_backup(self):
        first = self.run_cycle()
        second = self.run_cycle()
        self.assertTrue(first['created'])
        self.assertFalse(second['created'])
        self.assertEqual(self.created, ['partsbot_2026-11-10.sql.gz'])
        self.assertEqual(self.delivered, ['partsbot_2026-11-10.sql.gz'])

    def test_corrupt_today_is_recreated_and_resends_even_if_marked_sent(self):
        previous = self.archive('2026-11-10', confirmed=True, valid=False)
        result = self.run_cycle()
        self.assertEqual(result['invalid'], 1)
        self.assertTrue(result['created'])
        self.assertTrue(verify_gzip(previous))
        self.assertIn(previous.name, self.delivered)
        self.assertTrue(sent_marker(previous).exists())

    def test_stale_marker_never_marks_new_archive_sent(self):
        stale = self.folder / '.sent_2026-11-10'
        stale.write_text('old unrelated archive', encoding='ascii')
        result = self.run_cycle()
        self.assertEqual(result['delivered'], 1)
        self.assertEqual(stale.read_text(encoding='ascii'), 'confirmed\n')

    def test_invalid_older_archive_is_not_deleted_as_unconfirmed(self):
        invalid = self.archive('2026-11-07', valid=False)
        self.archive('2026-11-08')
        self.archive('2026-11-09')
        result = self.run_cycle(sender=lambda path: False)
        self.assertTrue(result['blocked'])
        self.assertEqual(result['invalid'], 1)
        self.assertTrue(invalid.exists())

    def test_legacy_more_than_three_archives_prunes_confirmed_only(self):
        older = self.archive('2026-11-06', confirmed=True)
        self.archive('2026-11-07')
        self.archive('2026-11-08')
        self.archive('2026-11-10', confirmed=True)
        result = self.run_cycle(sender=lambda path: False)
        self.assertEqual(result['removed'], 1)
        self.assertFalse(older.exists())
        self.assertEqual(len(daily_backups(self.folder)), 3)

    def test_invalid_day_cannot_write_custom_filename(self):
        with self.assertRaises(ValueError):
            self.run_cycle(day='../../bad')
