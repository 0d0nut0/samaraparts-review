"""One existing admin setting, no connection to price or inventory settings."""
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo
from sqlalchemy import select
from app.models.config import SystemConfig

KEY = 'NEW_YEAR_DECOR_ENABLED'
_cache = (0.0, True)


def in_season(day=None):
    day = day or datetime.now(ZoneInfo('Europe/Moscow')).date()
    return date(2026,12,2) <= day <= date(2027,1,14)


def invalidate():
    global _cache
    _cache = (0.0, True)


async def enabled(db):
    global _cache
    if not in_season(): return False
    if time.monotonic() - _cache[0] > 5:
        value = await db.scalar(select(SystemConfig.value).where(SystemConfig.key == KEY))
        _cache = (time.monotonic(), value != '0')
    return _cache[1]
