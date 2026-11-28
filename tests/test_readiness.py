import unittest
from unittest.mock import AsyncMock, patch

from app.services import readiness


class ReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_dependencies_available(self):
        with patch.object(readiness, 'check_database', new_callable=AsyncMock, return_value=True), \
             patch.object(readiness, 'check_redis', new_callable=AsyncMock, return_value=True):
            self.assertEqual(await readiness.readiness(), {'database': True, 'redis': True})

    async def test_unavailable_redis_marks_not_ready(self):
        with patch.object(readiness, 'check_database', new_callable=AsyncMock, return_value=True), \
             patch.object(readiness, 'check_redis', new_callable=AsyncMock, return_value=False):
            self.assertEqual(await readiness.readiness(), {'database': True, 'redis': False})

    async def test_failed_database_probe_returns_false(self):
        with patch.object(readiness, 'engine') as engine:
            engine.connect.side_effect = OSError('private database URL')
            self.assertFalse(await readiness.check_database())
