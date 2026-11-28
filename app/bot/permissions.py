"""Permissions specific to the Telegram bot, independent of website roles.

This approved Telegram account is intentionally granted *bot* staff access only.
Backup recipients are configured separately by BACKUP_CHAT_IDS / ADMIN_ID.
Override the allowlist using BOT_STAFF_TELEGRAM_IDS in the deployment environment.
"""
import os

# Explicit authorization by the shop owner (2026-11-10 and 2026-11-17).
# Bot admin grants all Telegram staff actions and shop notifications, not site
# superuser or access to full PostgreSQL backup archives.
DEFAULT_BOT_STAFF_IDS = frozenset({5251119417, 8133945923})


def bot_staff_ids() -> frozenset[int]:
    raw = os.getenv('BOT_STAFF_TELEGRAM_IDS')
    if raw is None:
        return DEFAULT_BOT_STAFF_IDS
    return frozenset(int(value.strip()) for value in raw.split(',') if value.strip().isdigit())


def is_bot_admin(user) -> bool:
    return bool(user and (user.is_superuser or getattr(user, 'telegram_id', None) in bot_staff_ids()))
