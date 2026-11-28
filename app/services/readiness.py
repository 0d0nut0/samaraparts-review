"""Dependency readiness checks, without publishing connection details."""

import asyncio

from redis.asyncio import Redis
from sqlalchemy import text

from app.config import REDIS_URL
from app.database import engine


async def check_database() -> bool:
    try:
        async with asyncio.timeout(3):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def check_redis() -> bool:
    client = Redis.from_url(REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
    try:
        async with asyncio.timeout(3):
            if not await client.ping():
                return False
            memory = await client.info(section='memory')
            maxmemory = int(memory.get('maxmemory') or 0)
            used_memory = int(memory.get('used_memory') or 0)
            # With noeviction, full Redis rejects new cart and CommerceML writes
            # even while PING still succeeds. Warn via readiness before OOM.
            return maxmemory <= 0 or used_memory < maxmemory * 0.95
    except Exception:
        return False
    finally:
        await client.aclose()


async def readiness() -> dict[str, bool]:
    database, redis = await asyncio.gather(check_database(), check_redis())
    return {"database": database, "redis": redis}
