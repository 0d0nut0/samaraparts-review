"""Fixed administrative exchange worker. No shell or user-supplied commands."""
try:
    import fcntl
except ImportError:
    fcntl = None
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from app.config import settings

FOLDER = Path('var/onec-sync')


def execute_exchange(preview=False):
    """A supplier failure must not prevent live 1C inventory synchronization."""
    from run_onec_sync import load_moba_snapshot
    supplier_failed = False
    if not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False) and settings.MOBA_AUTO_PRICING_ENABLED and load_moba_snapshot(settings.MOBA_SNAPSHOT_PATH) is None:
        supplier_failed = subprocess.run(
            [sys.executable, 'run_parser.py', '--fetch-only'], check=False).returncode != 0
    result_path = FOLDER / 'latest-result.json'
    previous = result_path.stat().st_mtime_ns if result_path.exists() else None
    completed = subprocess.run(
        [sys.executable, 'run_onec_sync.py'] + ([] if preview else ['--apply']), check=False,
        env={**__import__('os').environ, 'MOBA_AUTO_PRICING_ENABLED':'false'}
        if getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False) else None)
    if completed.returncode == 75:
        return dict(state='busy', message='Сейчас выполняется другой обмен или подтверждённая публикация цен. Данные не изменены; повторите после завершения.')
    if not result_path.exists() or result_path.stat().st_mtime_ns == previous:
        raise ValueError('Обмен не вернул новый отчёт. Проверьте подключение к 1С и журнал обмена.')
    result = json.loads(result_path.read_text(encoding='utf-8'))
    if completed.returncode == 2 and result.get('status') == 'partial':
        return dict(state='partial' if result.get('applied') else 'preview',
                    message=result['message'], summary=result)
    if completed.returncode:
        raise ValueError('Обмен завершился с ошибкой. Данные об успешной записи не подтверждены.')
    if result.get('applied') is False:
        return dict(state='preview', summary=result,
                    message='Проверка завершена без записи. Автоматическая запись выключена.')
    if not preview and result.get('mode') == 'inventory-only':
        if not result.get('inventory_applied'):
            raise ValueError('Запись номенклатуры 1С не подтверждена')
        return dict(state='success', summary=result, message=result['message'])
    if not preview and (not result.get('verified') or not result.get('site_published')):
        raise ValueError('Запись не выполнена: проверьте режим предварительного просмотра и журнал обмена')
    status = dict(state='preview' if preview else 'success', summary=result)
    if supplier_failed:
        status['message'] = 'Moba недоступна; использован ранее полученный актуальный прайс.'
    return status


def main():
    if fcntl is None:
        raise RuntimeError('Задание обмена запускается на сервере Linux с поддержкой блокировки файлов.')
    FOLDER.mkdir(parents=True, exist_ok=True)
    from run_onec_sync import save_private
    with (FOLDER / 'manual-job.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        status = {'started_at': datetime.now(timezone.utc).isoformat(), 'state': 'running'}
        save_private(FOLDER / 'manual-job.json', status)
        try:
            status.update(execute_exchange(preview='--preview' in sys.argv))
        except Exception as exc:
            status.update(state='error', message=str(exc)[:400])
        finally:
            status['finished_at'] = datetime.now(timezone.utc).isoformat()
            save_private(FOLDER / 'manual-job.json', status)


if __name__ == '__main__':
    main()
