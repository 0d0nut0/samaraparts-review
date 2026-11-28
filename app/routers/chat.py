"""Чат на сайте — сторона покупателя (виджет в base.html)."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
import re
import unicodedata

from app.database import get_db
from app.services import chat, telegram

router = APIRouter(prefix="/chat", tags=["chat"])


@router.get("/state")
async def chat_state(request: Request, after: int = 0, read: int = 0, db: AsyncSession = Depends(get_db)):
    """Новые сообщения; read=1 подтверждает только уже показанные сообщения до after."""
    thread = await chat.find_thread(request, db)
    if not thread:
        return JSONResponse({"thread": None, "messages": [], "unread": 0})
    msgs, has_more = await chat.message_page(db, thread, after, reader='client' if read else None)
    if read:
        await db.commit()
    return JSONResponse({
        "thread": {"id": thread.id, "status": thread.status.name, "has_contact": bool(thread.user_id or (thread.name and thread.phone))},
        "messages": [chat.serialize(m) for m in msgs],
        "unread": thread.unread_client,
        "has_more": has_more,
    })


@router.post("/send")
async def chat_send(request: Request, db: AsyncSession = Depends(get_db)):
    """Сообщение покупателя. Гость может передать name и phone, чтобы менеджер мог перезвонить."""
    try:
        data = await request.json()
    except ValueError:
        return JSONResponse({"ok": False, "error": "Некорректный запрос"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"ok": False, "error": "Некорректный запрос"}, status_code=400)
    message_text = str(data.get("text") or "").strip()
    if not message_text or len(message_text) > chat.MAX_TEXT:
        return JSONResponse({"ok": False, "error": "Введите сообщение от 1 до 2000 символов"}, status_code=400)
    ip = request.client.host if request.client else "?"
    if chat.rate_limited(("ip", ip), chat.IP_WINDOW, chat.IP_LIMIT):
        return JSONResponse({"ok": False, "error": "Слишком много сообщений — попробуйте позже"}, status_code=429)
    thread = await chat.find_thread(request, db)
    if not request.session.get("user_id"):
        name = str(data.get("name") or (thread.name if thread else "") or "").strip()
        phone = str(data.get("phone") or (thread.phone if thread else "") or "").strip()
        if not 2 <= len(name) <= 120 or any(unicodedata.category(c).startswith("C") for c in name):
            return JSONResponse({"ok": False, "error": "Укажите, как к вам обращаться (от 2 до 120 символов)"}, status_code=400)
        if len(phone) > 50 or not re.fullmatch(r"\+?[0-9 ()\-.]+", phone) or not 10 <= len(re.sub(r"\D", "", phone)) <= 15:
            return JSONResponse({"ok": False, "error": "Укажите номер телефона: от 10 до 15 цифр"}, status_code=400)
    if thread is None:
        thread = await chat.get_or_create_thread(request, db)
    if chat.rate_limited(thread.id):
        return JSONResponse({"ok": False, "error": "Слишком часто — подождите несколько секунд"}, status_code=429)
    name = str(data.get("name") or "").strip()[:120]
    phone = str(data.get("phone") or "").strip()[:50]
    if name:
        thread.name = name
    if phone:
        thread.phone = phone
    page = str(data.get("page") or "")[:500]
    if page.startswith("/"):
        thread.last_page = page
    first_unread = not thread.unread_staff
    try:
        msg = await chat.add_message(db, thread, "client", str(data.get("text") or ""))
    except chat.ChatError as e:
        await db.rollback()
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    await db.commit()
    if first_unread:
        telegram.fire(telegram.notify_chat_message(thread.id, msg.text))
    return JSONResponse({"ok": True, "thread_id": thread.id, "message": chat.serialize(msg)})
