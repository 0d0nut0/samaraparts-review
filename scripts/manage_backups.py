"""Bounded, delivery-aware PostgreSQL backups for BotHost's embedded DB.

Keeps up to three daily SQL archives. With Telegram enabled, an unconfirmed
archive is never silently deleted: after three days of continuous delivery
failure, new snapshots are blocked until an operator resolves the outage.
With Telegram explicitly disabled, the oldest local archive is rotated instead.

Only writes the backup directory. No 1C access and no database mutations.
"""
from __future__ import annotations

import gzip
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from app.config import settings
from scripts.send_backup import recipients, send_backup

MAX_LOCAL_BACKUPS = 3
BACKUP_SCRIPT = Path(__file__).resolve().parents[1] / 'deploy' / 'backup_database.sh'
_BACKUP_NAME = re.compile(r'^partsbot_(\d{4}-\d{2}-\d{2})\.sql\.gz$')


def daily_backups(folder: Path) -> list[Path]:
    return sorted((p for p in folder.iterdir() if p.is_file() and _BACKUP_NAME.fullmatch(p.name)),
                  key=lambda p: p.name)


def sent_marker(backup: Path) -> Path:
    match = _BACKUP_NAME.fullmatch(backup.name)
    if not match:
        raise ValueError('Invalid backup file name')
    return backup.parent / f'.sent_{match.group(1)}'


def verify_gzip(backup: Path) -> bool:
    """Read through CRC and trailer; gzip header alone is not sufficient."""
    if not backup.is_file() or backup.stat().st_size == 0:
        return False
    try:
        with gzip.open(backup, 'rb') as source:
            if not source.read(1):
                return False
            for _ in iter(lambda: source.read(256 * 1024), b''):
                pass
        return True
    except (OSError, EOFError, ValueError):
        return False


def _default_create(path: Path, dumper: str) -> None:
    # The shell wrapper never exposes a partial archive or a plain-text dump.
    subprocess.run(['sh', str(BACKUP_SCRIPT), str(path), dumper], check=True, timeout=1200)


def _default_send(path: Path) -> bool:
    token = settings.TELEGRAM_BOT_TOKEN or os.getenv('BOT_TOKEN', '')
    return send_backup(path, token, recipients())


def _mark_sent(path: Path) -> None:
    # A delivery confirmation must be persisted before an archive may rotate.
    marker = sent_marker(path)
    temp = marker.with_name(f'{marker.name}.tmp.{os.getpid()}')
    try:
        temp.write_text('confirmed\n', encoding='ascii')
        os.replace(temp, marker)
    finally:
        temp.unlink(missing_ok=True)


def _remove(path: Path) -> None:
    # Always remove the marker along with its corresponding archive.
    path.unlink()
    sent_marker(path).unlink(missing_ok=True)


def cycle(folder: Path, dumper: str, *, day: str | None = None,
          enabled: bool | None = None, creator: Callable[[Path, str], None] = _default_create,
          sender: Callable[[Path], bool] = _default_send) -> dict:
    """Retry oldest unsent archives, rotate safe copies, then back up today."""
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    day = day or date.today().isoformat()
    # Validate the date before forming a file name.
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('Invalid ISO backup date')
    enabled = (os.getenv('BACKUP_TO_TELEGRAM', '1') == '1') if enabled is None else enabled
    outcome = {'created': False, 'delivered': 0, 'delivery_failed': 0,
               'removed': 0, 'blocked': False, 'invalid': 0}

    def deliver_existing() -> None:
        if not enabled:
            return
        for path in daily_backups(folder):
            if sent_marker(path).exists():
                continue
            if not verify_gzip(path):
                outcome['invalid'] += 1
                print(f'ERROR: invalid PostgreSQL backup {path.name}', file=sys.stderr)
                continue
            if sender(path):
                _mark_sent(path)
                outcome['delivered'] += 1
            else:
                outcome['delivery_failed'] += 1
                print(f'ERROR: Telegram has not confirmed {path.name}', file=sys.stderr)

    deliver_existing()
    target = folder / f'partsbot_{day}.sql.gz'
    files = daily_backups(folder)
    while len(files) > MAX_LOCAL_BACKUPS:
        removable = [p for p in files if p != target and (not enabled or sent_marker(p).exists())]
        if not removable:
            outcome['blocked'] = True
            print('CRITICAL: too many unconfirmed archives; manual intervention required', file=sys.stderr)
            return outcome
        oldest = removable[0]
        _remove(oldest)
        outcome['removed'] += 1
        files.remove(oldest)
    if target.exists() and not verify_gzip(target):
        print(f'ERROR: replacing invalid current-day archive {target.name}', file=sys.stderr)
        target.unlink()
        sent_marker(target).unlink(missing_ok=True)
        outcome['invalid'] += 1

    if not target.exists():
        # A stale delivery marker must not certify a newly created archive.
        sent_marker(target).unlink(missing_ok=True)
        files = daily_backups(folder)
        while len(files) >= MAX_LOCAL_BACKUPS:
            # Never evict unconfirmed Telegram delivery. If Telegram is off,
            # local-only rotation is intentionally chosen by the operator.
            removable = [p for p in files if not enabled or sent_marker(p).is_file()]
            if not removable:
                outcome['blocked'] = True
                print('CRITICAL: all backup slots contain unconfirmed Telegram archives; '
                      'new backup blocked instead of deleting unsent data', file=sys.stderr)
                return outcome
            oldest = removable[0]
            _remove(oldest)
            outcome['removed'] += 1
            files.remove(oldest)
        try:
            creator(target, dumper)
        except (subprocess.SubprocessError, OSError, TimeoutError):
            print('ERROR: PostgreSQL backup creation failed', file=sys.stderr)
            raise
        if not verify_gzip(target):
            target.unlink(missing_ok=True)
            raise ValueError('PostgreSQL backup failed integrity verification')
        outcome['created'] = True
    # A newly created backup is eligible for immediate delivery rather than
    # waiting until the next hourly pass.
    if enabled and not sent_marker(target).exists():
        if sender(target):
            _mark_sent(target)
            outcome['delivered'] += 1
        else:
            outcome['delivery_failed'] += 1
            print(f'ERROR: Telegram has not confirmed {target.name}', file=sys.stderr)
    return outcome


def main() -> int:
    if len(sys.argv) != 3:
        print('Usage: python -m scripts.manage_backups BACKUP_DIR PG_DUMP_BIN', file=sys.stderr)
        return 2
    try:
        # Old and new BotHost containers may overlap while sharing DATA_DIR.
        # A kernel advisory lock prevents double pg_dump and marker races.
        import fcntl
        folder = Path(sys.argv[1])
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / '.backup-cycle.lock').open('a+') as guard:
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('Backup cycle already running in another container')
                return 0
            result = cycle(folder, sys.argv[2])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'ERROR: backup cycle failed ({type(exc).__name__})', file=sys.stderr)
        return 1
    print('Backup cycle: ' + ', '.join(f'{key}={value}' for key, value in result.items()))
    return 1 if result['blocked'] or result['invalid'] or result['delivery_failed'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
