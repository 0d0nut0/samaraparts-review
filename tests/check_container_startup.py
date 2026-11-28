"""Exercise the real image without access to production or the outside network.

Run explicitly after docker build; this is not a mocked pytest unit test.
"""
import gzip
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4


def main(image):
    name = 'parts-startup-smoke-' + uuid4().hex[:10]

    def docker(*args, check=True, timeout=45):
        result = subprocess.run(['docker', *args], capture_output=True, text=True,
                                encoding='utf-8', timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(result.stderr[-1500:])
        return result

    def ready():
        for _ in range(90):
            result = docker('exec', name, 'python', '-c',
                "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2).read().decode())",
                check=False, timeout=5)
            if result.returncode == 0:
                data = json.loads(result.stdout)
                assert data['status'] == 'ready' and all(data['dependencies'].values())
                return
            time.sleep(1)
        logs = docker('logs', '--tail', '25', name, check=False)
        raise AssertionError('Image did not start: ' + logs.stdout + logs.stderr)

    try:
        docker('run', '-d', '--name', name, '--network', 'none',
               '-e', 'SECRET_KEY=container-smoke-test-only', '-e', 'RUN_BOT=0',
               '-e', 'RUN_JOBS=0', '-e', 'BACKUP_TO_TELEGRAM=0',
               '-e', 'SITE_URL=http://localhost', image)
        ready()
        # Reproduce retained permissions on the hosting's repository mount.
        docker('exec', name, 'chmod', '700', '/app/deploy', '/app/alembic', '/app/app', '/app/scripts')
        docker('exec', name, 'chmod', '600', '/app/deploy/backup_database.sh')
        docker('restart', '-t', '30', name)
        ready()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            snapshot = folder / 'before.sql.gz'
            docker('cp', name + ':/app/data/backups/before-update.sql.gz', str(snapshot))
            assert b'PostgreSQL database dump complete' in gzip.decompress(snapshot.read_bytes())
            original = folder / 'backup.sh'
            docker('cp', name + ':/app/deploy/backup_database.sh', str(original))
            broken = folder / 'broken.sh'
            broken.write_text('#!/bin/sh\nexit 23\n', encoding='utf-8', newline='\n')
            docker('cp', str(broken), name + ':/app/deploy/backup_database.sh')
            docker('restart', '-t', '30', name)
            for _ in range(60):
                state = json.loads(docker('inspect', '--format', '{{json .State}}', name).stdout)
                if not state['Running']:
                    break
                time.sleep(1)
            assert not state['Running'] and state['ExitCode'] == 1, state
            logs = docker('logs', '--tail', '15', name)
            assert 'backup failed; refusing migrations' in logs.stdout + logs.stderr
            saved = folder / 'after.sql.gz'
            docker('cp', name + ':/app/data/backups/before-update.sql.gz', str(saved))
            assert hashlib.sha256(snapshot.read_bytes()).digest() == hashlib.sha256(saved.read_bytes()).digest()
            docker('cp', str(original), name + ':/app/deploy/backup_database.sh')
            docker('start', name)
            ready()
        docker('stop', '-t', '30', name)
        docker('start', name)
        ready()
        print('PASS: startup, restrictive permissions, backup failure, preserved copy, recovery, graceful restart')
    finally:
        # The unique disposable test container has no external network or real data.
        docker('rm', '-f', name, check=False)


if __name__ == '__main__':
    main(sys.argv[1])
