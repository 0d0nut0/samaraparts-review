"""
Эндпоинт обмена с 1С: /1c_exchange (протокол «Обмен с сайтом», CommerceML 2).

Последовательность со стороны 1С:
  catalog: checkauth → init → file (import.xml, offers.xml, картинки) → import (по каждому XML)
  sale:    checkauth → init → query (заказы сайта) → success (подтверждение получения) [→ file]

Выключен, пока ONEC_EXCHANGE_ENABLED=false (отвечает 404). Сессии обмена и
подтверждения передачи заказов хранятся в Redis между процессами и перезапусками.
"""
import base64
import hmac
import logging
import os
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.services import onec_exchange, onec_sessions
from app.services.onec_lock import sync_lock

logger = logging.getLogger(__name__)
router = APIRouter(tags=["1c"])

COOKIE_NAME = "onec_exchange"


def _text(body: str, status: int = 200) -> PlainTextResponse:
    return PlainTextResponse(body, status_code=status)


def _upload_dir(token: str = "") -> Path:
    path = Path(settings.ONEC_UPLOAD_DIR).resolve()
    if token:
        path = path / token
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_path(filename: str, token: str = "") -> Path | None:
    """Файл внутри каталога обмена (1С присылает и подпапки import_files/…); выход за пределы запрещён."""
    base = _upload_dir(token)
    target = (base / filename.replace("\\", "/").lstrip("/")).resolve()
    return target if target.is_relative_to(base) and target != base else None


AUTH_FAILURES = 20  # неверных входов с одного IP за 15 минут — дальше обмен для него закрыт (перебор пароля)


def _check_basic_auth(request: Request) -> bool:
    from app.services.cart import redis_client
    key = f"onec_fail:{request.client.host if request.client else '?'}"
    if int(redis_client.get(key) or 0) >= AUTH_FAILURES:
        return False
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic ") or not settings.ONEC_EXCHANGE_PASSWORD:
        return False
    try:
        login, _, password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        login, password = "", ""
    ok = hmac.compare_digest(login, settings.ONEC_EXCHANGE_LOGIN) and hmac.compare_digest(
        password, settings.ONEC_EXCHANGE_PASSWORD
    )
    if not ok:
        if redis_client.incr(key) == 1:
            redis_client.expire(key, 900)
        logger.warning("1С: неверный логин или пароль обмена с %s", key.split(":", 1)[1])
    return ok


def _session_ok(request: Request) -> bool:
    token = request.cookies.get(COOKIE_NAME, "")
    return onec_sessions.session_active(token)


@router.api_route("/1c_exchange", methods=["GET", "POST"])
@router.api_route("/1c_exchange.php", methods=["GET", "POST"], include_in_schema=False)
async def exchange(request: Request, type: str = "", mode: str = "", filename: str = "",
                   db: AsyncSession = Depends(get_db)) -> Response:
    if not settings.ONEC_EXCHANGE_ENABLED:
        return _text("failure\nОбмен с 1С выключен (ONEC_EXCHANGE_ENABLED=false)", 404)

    if mode == "checkauth":
        if not _check_basic_auth(request):
            logger.warning("1С: неверный логин/пароль обмена с %s", request.client.host if request.client else "?")
            return _text("failure\nНеверный логин или пароль", 401)
        token = onec_exchange.new_session_token()
        onec_sessions.open_session(token)
        return _text(f"success\n{COOKIE_NAME}\n{token}")

    if not _session_ok(request):
        return _text("failure\nНе выполнена авторизация (checkauth)", 401)

    token = request.cookies.get(COOKIE_NAME, "")

    if mode == "init":
        if type == "catalog":
            shutil.rmtree(_upload_dir(token), ignore_errors=True)  # новая выгрузка — старые файлы не нужны
        return _text(f"zip=no\nfile_limit={settings.ONEC_FILE_LIMIT}")

    if mode == "file":
        target = _safe_path(filename, token)
        if not target:
            return _text("failure\nНедопустимое имя файла", 400)
        target.parent.mkdir(parents=True, exist_ok=True)
        used = sum(p.stat().st_size for p in _upload_dir(token).rglob("*") if p.is_file())
        with open(target, "ab") as f:  # 1C may append multiple request chunks.
            original_size = f.tell()
            try:
                async for chunk in request.stream():
                    used += len(chunk)
                    if used > settings.ONEC_FILE_LIMIT:
                        f.truncate(original_size)
                        return _text("failure\nПревышен лимит размера выгрузки", 413)
                    f.write(chunk)
            except BaseException:
                # A disconnected upload must never leave a partially appended XML.
                f.truncate(original_size)
                raise
        return _text("success")

    if type == "catalog" and mode == "import":
        target = _safe_path(filename, token)
        if not target or not target.is_file():
            return _text(f"failure\nФайл {filename} не загружен", 400)
        try:
            with sync_lock():
                data = target.read_bytes()
                name = os.path.basename(filename).lower()
                if name.startswith("offers") or name.startswith("prices") or name.startswith("rests"):
                    result = await onec_exchange.import_offers(db, data)
                else:
                    result = await onec_exchange.import_catalog(
                        db, data, photo_upload_dir=_upload_dir(token) if settings.ONEC_STAGE_PRODUCT_PHOTOS else None)
                # Catalog imports only update goods, costs and stock. The verified
                # OData job publishes selling prices after checking them in 1C.
                await db.commit()
        except Exception as e:
            await db.rollback()
            logger.exception("1С: ошибка импорта %s", filename)
            return _text(f"failure\n{e.__class__.__name__}: {e}")  # type здесь — параметр запроса
        logger.info("1С: импорт %s — %s", filename, result)
        from app.services.competitive_pricing import enqueue
        enqueue()
        return _text(f"success\n{result}")

    if type == "sale" and mode == "query":
        if onec_sessions.was_acknowledged(token):
            return _text("failure\nНужна новая сессия обмена после подтверждения заказов", 409)
        if not onec_sessions.claim_export(token):
            return _text("failure\nДругой сеанс обмена ещё не подтвердил заказы", 409)
        try:
            existing = onec_sessions.saved_query(token)
            if existing is not None:
                return Response(existing[1], media_type="application/xml; charset=utf-8")
            orders = await onec_exchange.pending_orders(db)
            xml = onec_exchange.orders_xml(orders)
            _, xml = onec_sessions.store_query(token, [o.id for o in orders], xml)
            return Response(xml, media_type="application/xml; charset=utf-8")
        except BaseException:
            onec_sessions.abandon_unpublished_export(token)
            raise

    if type == "sale" and mode == "success":
        ids = onec_sessions.sent_orders(token)
        if ids is None:
            if onec_sessions.was_acknowledged(token):
                return _text("success")  # Repeated success after a lost HTTP response.
            return _text("failure\nНет выгруженного списка заказов для подтверждения", 409)
        await onec_exchange.mark_exported(db, ids)
        await db.commit()
        onec_sessions.mark_acknowledged(token)
        logger.info("1С: подтверждено получение заказов %s", ids)
        return _text("success")

    return _text(f"failure\nНеизвестный режим type={type} mode={mode}", 400)


@router.get('/1c/prices')
async def calculated_prices(request: Request, db: AsyncSession = Depends(get_db), include_matches: bool = False, include_stock: bool = False):
    from fastapi.responses import JSONResponse
    if not settings.ONEC_EXCHANGE_ENABLED:
        return _text('Обмен выключен', 404)
    if not _check_basic_auth(request):
        return _text('Требуется авторизация обмена', 401)
    payload = await onec_exchange.price_feed(db)
    # Protected exchange audit for the finite, explicitly approved reductions.
    # This is application publication state; no host logs or credentials.
    import json
    owner_folder = Path('var/onec-sync')
    owner_result = owner_folder / 'owner-locked-prices-3172cfd290ba.result.json'
    if owner_result.is_file():
        saved = json.loads(owner_result.read_text())
        payload['owner_price_batch'] = {k: saved[k] for k in
            ('state', 'error', 'detail', 'checked_at', 'applied', 'updated', 'already', 'skipped') if k in saved}
    fhd_result = owner_folder / 'owner-kelai-fhd-prices-20261130.result.json'
    if fhd_result.is_file():
        saved = json.loads(fhd_result.read_text())
        payload['owner_kelai_fhd_batch'] = {k: saved[k] for k in
            ('state', 'error', 'detail', 'checked_at', 'applied', 'updated', 'already', 'skipped') if k in saved}
    if include_stock:
        # Physical stock is verified in 1C; the site publishes availability after
        # local order holds. No customer or order identifiers leave this endpoint.
        from sqlalchemy import select, func
        from app.models import Product, Stock, City, Order, OrderItem
        from app.models.order import OrderStatus
        held = {(pid, cid): int(qty) for pid, cid, qty in (await db.execute(
            select(OrderItem.product_id, Order.city_id, func.sum(OrderItem.quantity))
            .join(Order, Order.id == OrderItem.order_id)
            .where(Order.status != OrderStatus.CANCELLED)
            .group_by(OrderItem.product_id, Order.city_id))).all()}
        rows = (await db.execute(select(Product.id, Product.onec_id, Product.sku,
                                       City.id, City.name, Stock.quantity)
                    .join(Stock, Stock.product_id == Product.id)
                    .join(City, City.id == Stock.city_id))).all()
        payload['stock'] = [dict(id=guid, sku=sku, city=city, available=qty,
                                local_hold=held.get((pid,cid),0))
                           for pid,guid,sku,cid,city,qty in rows if guid]
    if settings.COMPETITIVE_PRICING_ENABLED:
        import json
        folder = Path('var/competitive-prices')
        status_file = folder / 'latest.json'
        attempt_file = folder / 'attempt.json'
        payload['competitive_pricing'] = {
            'enabled': True,
            'last_result': json.loads(status_file.read_text()) if status_file.exists() else None,
            'last_attempt': json.loads(attempt_file.read_text()) if attempt_file.exists() else None,
        }
        matches_file = folder / 'catalogue-matches.json'
        glass_file = folder / 'glass-latest.json'
        if glass_file.exists():
            payload['glass_prices'] = json.loads(glass_file.read_text())
        if matches_file.exists():
            matches = json.loads(matches_file.read_text())
            payload['catalogue_matching'] = {k: matches[k] for k in ('checked_at', 'summary')}
            if include_matches:
                payload['catalogue_matching']['items'] = matches['items']
    return JSONResponse(payload, headers={'Cache-Control': 'no-store'})
