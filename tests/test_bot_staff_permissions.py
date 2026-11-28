"""Bot-only staff access must never silently grant site-admin or backup rights."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.permissions import bot_staff_ids, is_bot_admin
from app.bot.common import BTN_ADMIN, main_menu
from app.bot.shop import profile
from app.models import User
from app.models.user import UserRole
from app.services.telegram import admin_chat_ids


class BotStaffPermissionsTests(unittest.TestCase):
    def test_approved_telegram_user_has_bot_menu_without_website_admin_role(self):
        user = SimpleNamespace(is_superuser=False, telegram_id=5251119417)
        self.assertTrue(is_bot_admin(user))
        self.assertIn(BTN_ADMIN, [button.text for row in main_menu(user).keyboard for button in row])
        self.assertFalse(user.is_superuser)

    def test_new_full_bot_admin_can_access_staff_menu(self):
        user = SimpleNamespace(is_superuser=False, telegram_id=8133945923)
        self.assertTrue(is_bot_admin(user))
        self.assertIn(BTN_ADMIN, [button.text for row in main_menu(user).keyboard for button in row])
        self.assertFalse(user.is_superuser)  # bot rights must not grant website superuser

    def test_existing_and_new_staff_ids_are_both_enabled_by_default(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(bot_staff_ids(), {5251119417, 8133945923})

    def test_new_admin_is_in_shop_notification_recipients(self):
        db = SimpleNamespace(execute=AsyncMock(return_value=[(6139301544,)]))
        with patch.dict('os.environ', {}, clear=True):
            ids = asyncio.run(admin_chat_ids(db))
        self.assertIn(8133945923, ids)
        self.assertIn(5251119417, ids)
        self.assertIn(6139301544, ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_new_admin_profile_shows_bot_staff_not_wholesale_application(self):
        user = User(username='tg8133945923', password_hash='!telegram',
                    telegram_id=8133945923, role=UserRole.WHOLESALE, price_type='wholesale')
        db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: [])))
        msg = SimpleNamespace(answer=AsyncMock())
        asyncio.run(profile(msg, db, user))
        answer = msg.answer.call_args.args[0]
        self.assertIn('администратор Telegram-бота', answer)
        keyboard = msg.answer.call_args.kwargs['reply_markup']
        labels = [button.text for row in keyboard.inline_keyboard for button in row]
        self.assertFalse(any('Заявка на ОПТ' in value or 'СУПЕРОПТ' in value for value in labels))

    def test_unapproved_user_is_not_bot_admin(self):
        self.assertFalse(is_bot_admin(SimpleNamespace(is_superuser=False, telegram_id=5251119418)))
        self.assertFalse(is_bot_admin(None))

    def test_existing_site_admin_retains_bot_access(self):
        self.assertTrue(is_bot_admin(SimpleNamespace(is_superuser=True, telegram_id=123)))

    def test_env_can_override_staff_allowlist_without_changing_database_role(self):
        with patch.dict('os.environ', {'BOT_STAFF_TELEGRAM_IDS': '123,456'}):
            self.assertEqual(bot_staff_ids(), {123, 456})
            self.assertFalse(is_bot_admin(SimpleNamespace(is_superuser=False, telegram_id=5251119417)))
            self.assertFalse(is_bot_admin(SimpleNamespace(is_superuser=False, telegram_id=8133945923)))

    def test_backup_recipients_remain_separate_from_bot_staff(self):
        from scripts.send_backup import recipients
        # Bot admin membership must never imply access to full database archives.
        with patch.dict('os.environ', {'ADMIN_ID': '6139301544', 'ADMIN_IDS': '5251119417', 'BACKUP_CHAT_IDS': ''}):
            self.assertEqual(recipients(), [])
        with patch.dict('os.environ', {'ADMIN_ID': '6139301544', 'ADMIN_IDS': '5251119417', 'BACKUP_CHAT_IDS': '6139301544'}):
            self.assertEqual(recipients(), [6139301544])
            self.assertNotIn(5251119417, recipients())
            self.assertNotIn(8133945923, recipients())
