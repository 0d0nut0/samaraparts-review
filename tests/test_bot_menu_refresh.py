"""Клавиатура со старым адресом «Каталога» обновляется при первом сообщении — один раз на версию меню."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot import common
from tests.test_bot_password_reset import FakeRedis


class MenuRefreshTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        patcher = patch("app.services.cart.redis_client", self.redis)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = SimpleNamespace(is_superuser=False)
        self.bot = SimpleNamespace(send_message=AsyncMock())

    async def test_sent_once_per_version(self):
        await common.refresh_menu(self.bot, 555, self.user)
        await common.refresh_menu(self.bot, 555, self.user)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertIn("reply_markup", self.bot.send_message.await_args.kwargs)

    async def test_new_domain_means_new_menu(self):
        await common.refresh_menu(self.bot, 555, self.user)
        with patch.object(common, "webapp_url", return_value="https://new.example/tg/app"):
            await common.refresh_menu(self.bot, 555, self.user)
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_start_marks_version_without_extra_message(self):
        await common.refresh_menu(self.bot, 555, self.user, send=False)
        await common.refresh_menu(self.bot, 555, self.user)
        self.bot.send_message.assert_not_awaited()

    async def test_blocked_bot_does_not_break_reply(self):
        self.bot.send_message.side_effect = RuntimeError("Forbidden: bot was blocked by the user")
        await common.refresh_menu(self.bot, 555, self.user)  # не бросает исключение


if __name__ == "__main__":
    unittest.main()
