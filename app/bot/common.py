"""Общее для обработчиков бота: сессия БД и аккаунт в каждом обновлении, клавиатуры, форматирование."""
import hashlib
import html
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, TelegramObject,
)

from app.config import settings
from app.bot.permissions import is_bot_admin
from app.database import AsyncSessionLocal
from app.services import accounts
from app.services.telegram import money, site  # noqa: F401  (реэкспорт для обработчиков)

BTN_CATALOG = "🛍 Каталог"
BTN_SEARCH = "🔍 Поиск"
BTN_CART = "🛒 Корзина"
BTN_ORDERS = "📦 Мои заказы"
BTN_CHAT = "💬 Менеджер"
BTN_PROFILE = "👤 Профиль"
BTN_ADMIN = "⚙️ Админка"


class AccountMiddleware(BaseMiddleware):
    """Каждому обновлению — своя сессия БД и аккаунт сайта этого Telegram (создаётся при первом обращении)."""

    async def __call__(self, handler: Callable[[TelegramObject, dict], Awaitable[Any]], event: TelegramObject, data: dict) -> Any:
        tg = data.get("event_from_user")
        async with AsyncSessionLocal() as db:
            data["db"] = db
            if tg and not tg.is_bot:
                data["user"] = await accounts.telegram_user(db, tg.id, tg.full_name, tg.username or "")
            result = await handler(event, data)
            if tg and not tg.is_bot and data.get("user") is not None:
                text = getattr(getattr(event, "message", None), "text", None) or ""
                started = text.startswith("/start")  # /start сам присылает меню
                await refresh_menu(data["bot"], tg.id, data["user"], send=not started)
            return result


def menu_version(user) -> str:
    """Меняется вместе с адресом Mini App и набором кнопок — тогда клавиатуру в чате надо прислать заново."""
    layout = [[b.text for b in row] for row in main_menu(user).keyboard]
    return hashlib.sha256(f"{webapp_url()}|{layout}".encode()).hexdigest()[:12]


async def refresh_menu(bot, chat_id: int, user, send: bool = True) -> None:
    """Клавиатура (и адрес «Каталога» в ней) хранится в чате у пользователя с момента отправки. После смены
    домена старая кнопка ведёт на прежний адрес — при первом же сообщении присылаем актуальную клавиатуру."""
    from app.services.cart import redis_client
    key, version = f"bot:menu:{chat_id}", menu_version(user)
    try:
        if redis_client.get(key) == version:
            return
        if send:
            await bot.send_message(chat_id, "Меню обновлено.", reply_markup=main_menu(user), disable_notification=True)
        redis_client.set(key, version)
    except Exception:  # чат закрыт, бот заблокирован, Redis недоступен — не мешаем основному ответу
        pass


def webapp_url(path: str = "/tg/app") -> str | None:
    """Mini App открывается только по https (требование Telegram)."""
    return site(path) if settings.SITE_URL.startswith("https://") else None


def main_menu(user) -> ReplyKeyboardMarkup:
    # Магазин целиком — кнопка Mini App у поля ввода (__main__.py); отдельная «Каталог» в клавиатуре не нужна
    rows = [
        [KeyboardButton(text=BTN_SEARCH), KeyboardButton(text=BTN_CART)],
        [KeyboardButton(text=BTN_ORDERS), KeyboardButton(text=BTN_CHAT)],
        [KeyboardButton(text=BTN_PROFILE)],
    ]
    if not webapp_url():  # без https Mini App не работает — каталог остаётся кнопкой в клавиатуре
        rows.insert(0, [KeyboardButton(text=BTN_CATALOG)])
    if is_bot_admin(user):
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, input_field_placeholder="Модель и деталь: «iPhone 11 дисплей»")


def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup | None:
    """[[(текст, callback | "url:…")]] → inline-клавиатура (ссылки не на https Telegram не принимает — пропускаем)."""
    from app.services.telegram import keyboard
    return keyboard(rows)


def esc(text) -> str:
    return html.escape(str(text or ""))
