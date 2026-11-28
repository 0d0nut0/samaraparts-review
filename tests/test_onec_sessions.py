"""CommerceML packet retries and acknowledgements survive web worker restarts."""
import json
import unittest
from unittest.mock import AsyncMock, patch

from starlette.requests import Request

from app.config import settings
from app.routers.onec import exchange, COOKIE_NAME
from app.services import onec_sessions


class FakeRedis:
    def __init__(self):
        self.values = {}

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def exists(self, key):
        return int(key in self.values)

    def delete(self, key):
        return int(self.values.pop(key, None) is not None)

    def eval(self, script, numkeys, *args):
        keys, values = args[:numkeys], args[numkeys:]
        if self.get(keys[0]) == values[0] and (numkeys == 1 or not self.exists(keys[1])):
            return self.delete(keys[0])
        return 0


def request(token=None):
    headers = [(b'cookie', f'{COOKIE_NAME}={token}'.encode())] if token else []
    return Request({'type': 'http', 'headers': headers, 'path': '/1c_exchange',
                    'method': 'GET', 'scheme': 'https', 'server': ('testserver', 443),
                    'client': ('127.0.0.1', 1234), 'query_string': b''})


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.patcher = patch.object(onec_sessions, 'redis_client', self.redis)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.token = 'a' * 32

    def test_missing_or_unrecognized_tokens_are_rejected(self):
        self.assertFalse(onec_sessions.session_active(''))
        self.assertFalse(onec_sessions.session_active('..'))
        self.assertFalse(onec_sessions.session_active(self.token))
        onec_sessions.open_session(self.token)
        self.assertTrue(onec_sessions.session_active(self.token))

    def test_empty_query_is_distinct_from_no_query(self):
        onec_sessions.open_session(self.token)
        self.assertIsNone(onec_sessions.sent_orders(self.token))
        self.assertEqual(onec_sessions.store_query(self.token, [], b'<empty/>'), ([], b'<empty/>'))
        self.assertEqual(onec_sessions.sent_orders(self.token), [])
        onec_sessions.mark_acknowledged(self.token)
        self.assertIsNone(onec_sessions.sent_orders(self.token))
        self.assertTrue(onec_sessions.was_acknowledged(self.token))

    def test_repeated_query_keeps_first_batch_immutable(self):
        onec_sessions.open_session(self.token)
        first = onec_sessions.store_query(self.token, [1, 2], b'<first/>')
        second = onec_sessions.store_query(self.token, [3], b'<second/>')
        self.assertEqual(first, ([1, 2], b'<first/>'))
        self.assertEqual(second, first)
        self.assertEqual(onec_sessions.saved_query(self.token), first)

    def test_new_packet_after_ack_clears_ack_and_preserves_ids(self):
        onec_sessions.open_session(self.token)
        onec_sessions.store_query(self.token, [1, 2], b'<first/>')
        onec_sessions.mark_acknowledged(self.token)
        onec_sessions.store_query(self.token, [3], b'<second/>')
        self.assertFalse(onec_sessions.was_acknowledged(self.token))
        self.assertEqual(onec_sessions.sent_orders(self.token), [3])

    def test_invalid_packet_never_acknowledges_an_order(self):
        onec_sessions.open_session(self.token)
        self.redis.set(f'onec:session:{self.token}:query', json.dumps({'ids': [1, '2'], 'xml': ''}))
        with self.assertRaises(ValueError):
            onec_sessions.sent_orders(self.token)

    def test_inactive_session_cannot_create_packet(self):
        with self.assertRaises(ValueError):
            onec_sessions.store_query(self.token, [1], b'<first/>')

    def test_different_sessions_cannot_export_simultaneously(self):
        other = 'c' * 32
        onec_sessions.open_session(self.token)
        onec_sessions.open_session(other)
        self.assertTrue(onec_sessions.claim_export(self.token))
        self.assertTrue(onec_sessions.claim_export(self.token))
        self.assertFalse(onec_sessions.claim_export(other))
        onec_sessions.store_query(self.token, [1], b'<order/>')
        onec_sessions.mark_acknowledged(self.token)
        self.assertTrue(onec_sessions.claim_export(other))

    def test_unpublished_failed_query_releases_only_its_own_lock(self):
        other = 'c' * 32
        onec_sessions.open_session(self.token)
        onec_sessions.open_session(other)
        self.assertTrue(onec_sessions.claim_export(self.token))
        onec_sessions.abandon_unpublished_export(other)
        self.assertFalse(onec_sessions.claim_export(other))
        onec_sessions.abandon_unpublished_export(self.token)
        self.assertTrue(onec_sessions.claim_export(other))

    def test_published_query_cannot_be_released_without_ack(self):
        other = 'c' * 32
        onec_sessions.open_session(self.token)
        onec_sessions.open_session(other)
        self.assertTrue(onec_sessions.claim_export(self.token))
        onec_sessions.store_query(self.token, [1], b'<order/>')
        onec_sessions.abandon_unpublished_export(self.token)
        self.assertFalse(onec_sessions.claim_export(other))


class ExchangeProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.patcher = patch.object(onec_sessions, 'redis_client', self.redis)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.token = 'b' * 32
        onec_sessions.open_session(self.token)

    async def test_success_without_query_is_rejected(self):
        db = AsyncMock()
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True):
            response = await exchange(request(self.token), type='sale', mode='success', db=db)
        self.assertEqual(response.status_code, 409)
        db.commit.assert_not_called()

    async def test_repeat_query_returns_exact_same_document(self):
        db = AsyncMock()
        orders = [type('Order', (), {'id': 123})()]
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True), \
             patch('app.routers.onec.onec_exchange.pending_orders', new_callable=AsyncMock) as pending, \
             patch('app.routers.onec.onec_exchange.orders_xml', return_value=b'<order>first</order>') as render:
            pending.return_value = orders
            first = await exchange(request(self.token), type='sale', mode='query', db=db)
            second = await exchange(request(self.token), type='sale', mode='query', db=db)
        self.assertEqual(first.body, b'<order>first</order>')
        self.assertEqual(second.body, first.body)
        pending.assert_awaited_once()
        render.assert_called_once()

    async def test_competing_sale_query_returns_conflict_without_fetching_orders(self):
        other = 'c' * 32
        onec_sessions.open_session(other)
        self.assertTrue(onec_sessions.claim_export(self.token))
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True), \
             patch('app.routers.onec.onec_exchange.pending_orders', new_callable=AsyncMock) as pending:
            response = await exchange(request(other), type='sale', mode='query', db=AsyncMock())
        self.assertEqual(response.status_code, 409)
        pending.assert_not_awaited()

    async def test_failed_query_releases_global_claim(self):
        other = 'c' * 32
        onec_sessions.open_session(other)
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True), \
             patch('app.routers.onec.onec_exchange.pending_orders', new_callable=AsyncMock,
                   side_effect=OSError('temporary failure')):
            with self.assertRaises(OSError):
                await exchange(request(self.token), type='sale', mode='query', db=AsyncMock())
        self.assertTrue(onec_sessions.claim_export(other))

    async def test_success_is_idempotent_after_commit(self):
        db = AsyncMock()
        onec_sessions.store_query(self.token, [123], b'<order/>')
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True), \
             patch('app.routers.onec.onec_exchange.mark_exported', new_callable=AsyncMock) as exported:
            first = await exchange(request(self.token), type='sale', mode='success', db=db)
            second = await exchange(request(self.token), type='sale', mode='success', db=db)
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        exported.assert_awaited_once_with(db, [123])
        db.commit.assert_awaited_once()
        self.assertTrue(onec_sessions.was_acknowledged(self.token))

    async def test_query_after_ack_requires_new_session(self):
        db = AsyncMock()
        onec_sessions.store_query(self.token, [123], b'<order/>')
        onec_sessions.mark_acknowledged(self.token)
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True):
            response = await exchange(request(self.token), type='sale', mode='query', db=db)
        self.assertEqual(response.status_code, 409)

    async def test_failed_commit_keeps_packet_for_retry(self):
        db = AsyncMock()
        db.commit.side_effect = OSError('Database temporarily unavailable')
        onec_sessions.store_query(self.token, [123], b'<order/>')
        with patch.object(settings, 'ONEC_EXCHANGE_ENABLED', True), \
             patch('app.routers.onec.onec_exchange.mark_exported', new_callable=AsyncMock):
            with self.assertRaises(OSError):
                await exchange(request(self.token), type='sale', mode='success', db=db)
        self.assertEqual(onec_sessions.sent_orders(self.token), [123])
        self.assertFalse(onec_sessions.was_acknowledged(self.token))
