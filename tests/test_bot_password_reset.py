"""Восстановление пароля через бота: ссылка уходит владельцу Telegram, срабатывает один раз, есть лимит."""
import json
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot import shop
from app.services import accounts, telegram


class FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None, xx=False):
        if xx and key not in self.data:
            return False
        self.data[key] = str(value)
        return True

    def get(self, key):
        return self.data.get(key)

    def getdel(self, key):
        return self.data.pop(key, None)

    def incr(self, key):
        self.data[key] = str(int(self.data.get(key, 0)) + 1)
        return int(self.data[key])

    def expire(self, key, seconds):
        return True


class BotPasswordResetTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        patcher = patch("app.services.cart.redis_client", self.redis)
        patcher.start()
        self.addCleanup(patcher.stop)
        shop.cart.redis_client = self.redis
        self.user = SimpleNamespace(id=7, telegram_id=555, username="ivan", password_hash="$2b$hash",
                                    is_superuser=False, is_wholesale=False)

    async def test_link_is_sent_to_owner_and_holds_valid_token(self):
        message = SimpleNamespace(answer=AsyncMock())
        await shop._password_reset(message, self.user)
        text = message.answer.await_args.args[0]
        self.assertIn("ivan", text)
        markup = message.answer.await_args.kwargs["reply_markup"]
        url = markup.inline_keyboard[0][0].url if markup else re.search(r"(http\S+)", text).group(1)
        token = re.search(r"token=([A-Za-z0-9_-]+)", url).group(1)
        data = json.loads(telegram.peek_token("reset", token))
        self.assertEqual(data, {"id": 7, "pwv": accounts.session_fingerprint(self.user)})

    async def test_rate_limit_after_three_requests(self):
        message = SimpleNamespace(answer=AsyncMock())
        for _ in range(4):
            await shop._password_reset(message, self.user)
        self.assertIn("несколько раз", message.answer.await_args.args[0])
        self.assertEqual(sum(k.startswith("tg:reset:") for k in self.redis.data), 3)


if __name__ == "__main__":
    unittest.main()
