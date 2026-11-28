"""Exercise the POSIX backup wrapper without touching a real PostgreSQL DB."""
import gzip
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'deploy' / 'backup_database.sh'


@unittest.skipUnless(os.name == 'posix' and shutil.which('sh'), 'POSIX shell required')
class BackupScriptTests(unittest.TestCase):
    def test_streamed_backup_and_failed_dump_never_publish_partial_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            dumper = folder / 'fake_pg_dump.sh'
            dumper.write_text('#!/bin/sh\n'
                              'printf "valid sql\\n"\n'
                              'exit "${FAKE_EXIT:-0}"\n', encoding='utf-8')
            dumper.chmod(0o700)
            output = folder / 'database.sql.gz'
            env = {**os.environ, 'FAKE_EXIT': '1'}
            failed = subprocess.run(['sh', str(SCRIPT), str(output), str(dumper)],
                                    env=env, capture_output=True, timeout=10)
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse(output.exists())
            self.assertFalse(list(folder.glob('*.tmp.*')))
            self.assertFalse(list(folder.glob('*.pipe.*')))
            succeeded = subprocess.run(['sh', str(SCRIPT), str(output), str(dumper)],
                                       capture_output=True, timeout=10)
            self.assertEqual(succeeded.returncode, 0, succeeded.stderr.decode(errors='replace'))
            with gzip.open(output, 'rb') as backup:
                self.assertEqual(backup.read(), b'valid sql\n')
            previous = output.read_bytes()
            # An update backup is reused by name. A failed replacement must
            # preserve the preceding verified recovery point byte-for-byte.
            failed_replacement = subprocess.run(['sh', str(SCRIPT), str(output), str(dumper)],
                                                env=env, capture_output=True, timeout=10)
            self.assertNotEqual(failed_replacement.returncode, 0)
            self.assertEqual(output.read_bytes(), previous)
            self.assertFalse(list(folder.glob('*.tmp.*')))
            self.assertFalse(list(folder.glob('*.pipe.*')))
