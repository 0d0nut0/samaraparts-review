"""Failed CommerceML file uploads cannot corrupt the previously received bytes."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.config import settings
from app.routers.onec import exchange
from app.services import onec_sessions
from tests.test_onec_sessions import FakeRedis, request


class UploadAtomicityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.redis = FakeRedis()
        for patcher in (patch.object(onec_sessions, 'redis_client', self.redis),
                        patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True),
                        patch.object(settings, 'ONEC_UPLOAD_DIR', self.folder.name),
                        patch.object(settings, 'ONEC_FILE_LIMIT', 5)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.token = 'f' * 32
        onec_sessions.open_session(self.token)
        self.path = Path(self.folder.name) / self.token / 'import.xml'
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b'1')

    async def test_oversize_chunk_restores_original_file(self):
        async def chunks():
            yield b'ab'
            yield b'cd'
            yield b'ef'
        req = request(self.token)
        req.stream = chunks
        response = await exchange(req, type='catalog', mode='file',
                                  filename='import.xml', db=AsyncMock())
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.path.read_bytes(), b'1')

    async def test_interrupted_upload_restores_original_file(self):
        async def chunks():
            yield b'ab'
            raise ConnectionError('client disconnected')
        req = request(self.token)
        req.stream = chunks
        with self.assertRaises(ConnectionError):
            await exchange(req, type='catalog', mode='file',
                           filename='import.xml', db=AsyncMock())
        self.assertEqual(self.path.read_bytes(), b'1')

    async def test_successful_chunk_appends_only_once(self):
        async def chunks():
            yield b'ab'
        req = request(self.token)
        req.stream = chunks
        response = await exchange(req, type='catalog', mode='file',
                                  filename='import.xml', db=AsyncMock())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.path.read_bytes(), b'1ab')

    async def test_path_traversal_is_rejected(self):
        response = await exchange(request(self.token), type='catalog', mode='file',
                                  filename='../other.xml', db=AsyncMock())
        self.assertEqual(response.status_code, 400)
        self.assertFalse((Path(self.folder.name) / 'other.xml').exists())
