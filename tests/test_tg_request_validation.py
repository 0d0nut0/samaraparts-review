from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.routers.tg import mini_app_auth


class MiniAppRequestValidationTest(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_body_is_rejected_before_auth(self):
        for body in (None, [], ['init_data'], 1, 'text', {}, {'init_data': []}):
            with self.subTest(body=body):
                request = SimpleNamespace(json=AsyncMock(return_value=body))
                with patch('app.routers.tg.accounts.telegram_user', AsyncMock()) as get_user:
                    result = await mini_app_auth(request, SimpleNamespace())
                self.assertEqual(result.status_code, 400)
                get_user.assert_not_awaited()

    async def test_invalid_json_is_a_client_error(self):
        result = await mini_app_auth(SimpleNamespace(json=AsyncMock(side_effect=ValueError)), SimpleNamespace())
        self.assertEqual(result.status_code, 400)
