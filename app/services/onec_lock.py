"""Shared lock with the OData command on the persistent exchange volume."""
from contextlib import contextmanager
from pathlib import Path
import json


def assert_publications_reconciled(folder):
    for path in folder.glob('publication-*.json'):
        state = json.loads(path.read_text(encoding='utf-8')).get('state')
        if state not in ('complete', 'rolled_back'):
            raise ValueError('Предыдущая публикация требует сверки перед следующей записью — ' + path.name)


@contextmanager
def sync_lock():
    import fcntl
    folder = Path('var/onec-sync')
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'sync.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Сейчас идёт обмен с 1С; повторите после завершения') from None
        assert_publications_reconciled(folder)
        yield folder
