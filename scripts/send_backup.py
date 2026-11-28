"""Send a verified PostgreSQL backup only to explicitly approved recipients.

BACKUP_CHAT_IDS is mandatory. Bot administrators are NOT backup recipients by default.
Never commit the bot token or backup files to Git.
"""
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.config import settings

LIMIT = 49 * 1024 * 1024


def recipients() -> list[int]:
    """Fail closed unless the database-backup audience is explicitly configured."""
    raw = os.getenv("BACKUP_CHAT_IDS", "").strip()
    if not raw:
        return []
    parts = [item.strip() for item in raw.split(",")]
    if not parts or any(not re.fullmatch(r"-?\d+", item) or int(item) == 0 for item in parts):
        return []
    return sorted({int(item) for item in parts})


def send_backup(path: Path, token: str, chats: list[int]) -> bool:
    if not token or not chats:
        print("Backup not sent: configure BOT_TOKEN and explicit BACKUP_CHAT_IDS")
        return False
    if not path.is_file() or not 0 < path.stat().st_size <= LIMIT:
        print("Backup not sent: file missing, empty or over Telegram size limit")
        return False

    size = path.stat().st_size
    stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    caption = (f"Backup of {settings.SITE_URL.split('//')[-1]}: {stamp}, {size // 1024} KiB. "
               "Contains private customer data. Keep this private and do not forward it.")
    delivered = 0
    for chat in chats:
        try:
            with path.open("rb") as file:
                response = httpx.post(
                    f"https://api.telegram.org/bot{token}/sendDocument",
                    timeout=120,
                    data={"chat_id": chat, "caption": caption, "disable_notification": "true"},
                    files={"document": (path.name, file, "application/gzip")},
                )
            if response.status_code == 200 and response.json().get("ok") is True:
                delivered += 1
            else:
                # Do not print API responses or request URLs (they may contain secrets).
                print(f"Backup delivery failed for chat {chat}: HTTP {response.status_code}")
        except (httpx.HTTPError, ValueError, OSError):
            print(f"Backup delivery failed for chat {chat}: network or response error")
    print(f"Backup {path.name}: delivered to {delivered}/{len(chats)} recipients")
    return delivered == len(chats)


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python -m scripts.send_backup FILE.sql.gz")
        return 2
    token = settings.TELEGRAM_BOT_TOKEN or os.getenv("BOT_TOKEN", "")
    return 0 if send_backup(Path(sys.argv[1]), token, recipients()) else 1


if __name__ == "__main__":
    sys.exit(main())
