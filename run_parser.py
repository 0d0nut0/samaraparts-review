"""Цены Moba для нашего каталога: снимок публичного каталога (без браузера) → сверка → цены на сайте.

    python run_parser.py                       # новый снимок и план без записи
    python run_parser.py --snapshot FILE       # готовый снимок вместо загрузки

Полный снимок без ошибок сохраняется в MOBA_SNAPSHOT_PATH (var/prices/latest.json) — его же берёт обмен
через центр цен. Продажные цены публикуются только из подтверждённого пакета.
"""
import argparse
import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.config import settings
from app.database import SessionLocal
from app.services.catalog_sync import sync_snapshot
from app.services.price_center import load_supplier
from scripts.fetch_moba_catalog import collect
from scripts.sync_catalog_prices import read_catalog


def fetch(folder: Path, stamp: str) -> Path:
    """Новый снимок во временный файл; кэш страниц — свой на каждый запуск (иначе продолжится старый снимок)."""
    output, cache = folder / f'snapshot-{stamp}.json', folder / f'pages-{stamp}'
    try:
        asyncio.run(collect(output, cache))
    finally:
        shutil.rmtree(cache, ignore_errors=True)
        output.with_suffix('.partial.json').unlink(missing_ok=True)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--fetch-only', action='store_true', help='Save the source snapshot without publishing site prices')
    args = parser.parse_args()
    if args.apply:
        parser.error('Используйте предпросмотр и публикацию в центре цен')
    latest = Path(settings.MOBA_SNAPSHOT_PATH)
    folder = latest.parent
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')

    source = args.snapshot or fetch(folder, stamp)
    try:
        snapshot = load_supplier(source)
    except ValueError as exc:
        raise SystemExit(f"{exc} — сохранённый снимок не меняется") from None
    if source.resolve() != latest.resolve():
        if args.snapshot:
            with NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8", delete=False) as staged:
                staged_path = Path(staged.name)
                try:
                    json.dump(snapshot, staged, ensure_ascii=False)
                    staged.close()
                    staged_path.replace(latest)
                finally:
                    staged_path.unlink(missing_ok=True)
        else:
            source.replace(latest)

    if args.fetch_only:
        print(json.dumps({'fetched_at': snapshot['fetched_at'], 'products': len(snapshot['products']), 'site_published': False}))
        return
    # Старые названия из catalog.xlsx (если файл есть) помогают сопоставлению, как и в обмене с 1С
    aliases = {p['sku']: p for p in read_catalog(Path('catalog.xlsx'))} if Path('catalog.xlsx').exists() else {}
    with SessionLocal() as db:
        result = sync_snapshot(db, snapshot, aliases=aliases)
    print(json.dumps({'applied': args.apply, 'fetched_at': result['fetched_at'], 'products': len(snapshot['products']),
                      'summary': result['summary']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
