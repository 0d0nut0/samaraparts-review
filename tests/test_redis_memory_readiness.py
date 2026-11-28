"""A responsive but exhausted Redis is not ready for cart or 1C writes."""
import unittest
from unittest.mock import AsyncMock, patch

from app.services import readiness


class RedisMemoryReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def probe(self, used: int, limit: int, ping=True):
        redis = AsyncMock()
        redis.ping.return_value = ping
        redis.info.return_value = {'used_memory': used, 'maxmemory': limit}
        with patch.object(readiness.Redis, 'from_url', return_value=redis):
            value = await readiness.check_redis()
        redis.aclose.assert_awaited_once()
        if ping:
            redis.info.assert_awaited_once_with(section='memory')
        else:
            redis.info.assert_not_awaited()
        return value

    async def test_redis_without_memory_limit_is_ready(self):
        self.assertTrue(await self.probe(500, 0))

    async def test_redis_with_enough_headroom_is_ready(self):
        self.assertTrue(await self.probe(940, 1000))

    async def test_redis_almost_full_is_not_ready_even_if_ping_works(self):
        self.assertFalse(await self.probe(950, 1000))
        self.assertFalse(await self.probe(1000, 1000))

    async def test_failed_ping_marks_redis_unavailable(self):
        self.assertFalse(await self.probe(0, 1000, ping=False))
