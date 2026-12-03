"""
Админ-панель ПАРТС (samaraparts.com).

Доступ только у администратора (роль ADMIN или флаг is_admin).
Остальные роли — покупатели: розничный (RETAIL) и оптовый (WHOLESALE).
"""
import re
import asyncio
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from secrets import token_urlsafe, compare_digest

from fastapi import APIRouter, Depends, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select, func, or_, and_, case
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.database import get_db
from app.models import (
    User, SystemConfig, Order, OrderItem, Product, Category, City, Stock, MobaPrice,
    WholesaleApplication, Supplier, Mailing, InventoryTransaction,
)
from app.models.inventory_transaction import TransactionType
from app.models.order import OrderStatus
from app.models.user import UserRole
from app.models.wholesale_application import ApplicationStatus
from app.models.chat import ChatMessage, ChatStatus, ChatThread
from app.models.user_cart import UserCart
from app.services import analytics, accounts, cart, catalog_tree, chat, order_service, search, telegram
from app.services.pricing import buyer_prices, reference_prices, assign_prices
from app.services.pricing import invalidate_config_cache, recalculate_all, round_money
from app.templating import templates

router = APIRouter(prefix="/admin", tags=["admin"])

PAGE_SIZE = 50

# Разделы навигации: (url, название)
NAV = [
    ("Обзор", [
        ("/admin/dashboard", "Дашборд"),
    ]),
    ("Продажи", [
        ("/admin/chats", "Обращения"),
        ("/admin/orders", "Заказы"),
        ("/admin/analytics", "Заказы и ABC"),
        ("/admin/finance", "Финансы"),
        ("/admin/wholesale", "Заявки на опт"),
    ]),
    ("Склад", [
        ("/admin/products", "Товары"),
        ("/admin/prices", "Ручные цены"),
        ("/admin/manual-bulk-prices", "Массовый импорт цен"),
        ("/admin/excel-prices", "Центр управления ценами"),
        ("/admin/products/receive", "Приход товара"),
        ("/admin/products/writeoff", "Списание"),
        ("/admin/inventory", "Движение товара"),
        ("/admin/alerts", "Низкие остатки"),
        ("/admin/forecast", "Прогноз закупок"),
        ("/admin/suppliers", "Поставщики"),
    ]),
    ("Администрирование", [
        ("/admin/users", "Пользователи"),
        ("/admin/mailing", "Рассылки"),
        ("/admin/settings", "Настройки цен"),
        ("/admin/integration-1c", "Интеграция с 1С"),
        ("/admin/export", "Экспорт CSV"),
    ]),
]


def require():
    """Зависимость: пользователь авторизован и является администратором."""
    async def dependency(request: Request, db: AsyncSession = Depends(get_db)) -> User:
        user_id = request.session.get("user_id")
        if not user_id:
            raise HTTPException(status_code=303, headers={"Location": "/auth/login"})
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if (not user or not user.can_sign_in
                or request.session.get("pwv") != accounts.session_fingerprint(user)):
            raise HTTPException(status_code=303, headers={"Location": "/auth/login"})
        if not user.is_superuser:
            raise HTTPException(status_code=403, detail="Недостаточно прав для этого раздела")
        return user
    return dependency


def _prices_lock_csrf(request: Request) -> str:
    token = request.session.get('prices_lock_csrf')
    if not token:
        token = token_urlsafe(24)
        request.session['prices_lock_csrf'] = token
    return token


def _prices_lock_return(raw: str, product_id: int) -> str:
    """Only allow an internal products URL as a POST redirect destination."""
    if raw == '/admin/products' or raw.startswith('/admin/products?'):
        return raw
    return f'/admin/products/{product_id}'


def render(request: Request, name: str, admin: User, **context) -> HTMLResponse:
    from app.config import settings
    context.setdefault("source_only", settings.ONEC_SOURCE_ONLY)
    context.setdefault("reviewed_price_writes", settings.EXCEL_PRICES_WRITE_ENABLED)
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={"user": admin, "nav": NAV, "path": request.url.path,
                 "msg": request.query_params.get("msg"), "error": request.query_params.get("error"),
                 **context},
        headers={"Cache-Control": "no-store"},
    )


def back(url: str, msg: str | None = None, error: str | None = None) -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    if error:
        url += ("&" if "?" in url else "?") + "error=" + quote(error)
    return RedirectResponse(url=url, status_code=303)


def _decimal(value: str | None, field: str, allow_empty: bool = True) -> Decimal | None:
    if value is None or not value.strip():
        if allow_empty:
            return None
        raise ValueError(f"Поле «{field}» обязательно")
    try:
        d = Decimal(value.replace(",", ".").strip())
    except InvalidOperation:
        raise ValueError(f"Поле «{field}»: введите число")
    if not d.is_finite():
        raise ValueError(f"Поле «{field}»: введите конечное число")
    if d < 0:
        raise ValueError(f"Поле «{field}» не может быть отрицательным")
    return d.quantize(Decimal("0.01"))


async def _refresh_product_prices(db, product):
    mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalar_one_or_none()
    from app.config import settings
    if settings.MOBA_AUTO_PRICING_ENABLED and mp and mp.price > 0:
        assign_prices(mp, product, reference_prices(mp.price, purchase_price=product.purchase_price))


async def _check_city(db: AsyncSession, city_id: int) -> bool:
    return (await db.execute(select(City.id).where(City.id == city_id, City.name == "Самара", City.is_active.is_(True)))).first() is not None


async def _supplier_id(db: AsyncSession, raw: str | None) -> int | None:
    """id поставщика из формы; пусто — без поставщика, несуществующий — ошибка."""
    if not raw:
        return None
    try:
        sid = int(raw)
    except ValueError:
        raise ValueError("Неизвестный поставщик")
    if not (await db.execute(select(Supplier.id).where(Supplier.id == sid))).first():
        raise ValueError("Неизвестный поставщик")
    return sid


def _pages(total: int, page: int) -> tuple[int, int]:
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    return pages, min(max(page, 1), pages)


@router.get("")
@router.get("/")
async def admin_root():
    return RedirectResponse(url="/admin/dashboard", status_code=303)


# ───────────────────────── Дашборд ─────────────────────────


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    return render(
        request, "admin_dashboard.html", admin,
        stock=await analytics.stock_summary(db),
        kpi=await analytics.sales_kpi(db),
        top_clients=await analytics.top_clients(db),
        top_products=await analytics.top_products(db),
    )


# ───────────────────────── Заказы ─────────────────────────


@router.get("/orders", response_class=HTMLResponse)
async def admin_orders(request: Request, status: str = "all", page: int = 1,
                       db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    query = select(Order)
    count_q = select(func.count(Order.id))
    if status in OrderStatus.__members__:
        query = query.where(Order.status == OrderStatus[status])
        count_q = count_q.where(Order.status == OrderStatus[status])
    else:
        status = "all"
    total = (await db.execute(count_q)).scalar_one()
    pages, page = _pages(total, page)
    orders = (
        await db.execute(
            query.options(joinedload(Order.user), joinedload(Order.city))
            .order_by(Order.created_at.desc())
            .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
        )
    ).scalars().all()
    counts = dict((await db.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))).all())
    return render(request, "admin_orders.html", admin, orders=orders, OrderStatus=OrderStatus,
                  status=status, page=page, pages=pages, total=total,
                  counts={s.name: c for s, c in counts.items()})


@router.get("/orders/{order_id:int}", response_class=HTMLResponse)
async def admin_order_detail(order_id: int, request: Request, db: AsyncSession = Depends(get_db),
                             admin: User = Depends(require())):
    order = (
        await db.execute(
            select(Order)
            .options(joinedload(Order.user), joinedload(Order.city),
                     selectinload(Order.items).selectinload(OrderItem.product))
            .where(Order.id == order_id)
        )
    ).scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Заказ не найден")
    return render(request, "admin_order_detail.html", admin, order=order, OrderStatus=OrderStatus)


@router.post("/orders/{order_id}/note")
async def order_note(order_id: int, note: str = Form(""), db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Заказ не найден")
    order.manager_note = note.strip()[:1000] or None
    await db.commit()
    return back(f"/admin/orders/{order_id}", msg="Заметка сохранена")


@router.get('/orders/{order_id:int}/check-1c', response_class=HTMLResponse)
async def order_check_onec(order_id: int, request: Request, db: AsyncSession = Depends(get_db),
                          admin: User = Depends(require())):
    import asyncio
    from app.config import settings
    from app.services.onec_odata import OneCClient
    from app.services.onec_order_check import check_order
    order = (await db.execute(select(Order).where(Order.id == order_id).options(
        selectinload(Order.items).selectinload(OrderItem.product)))).scalar_one_or_none()
    if order is None:
        raise HTTPException(404, 'Заказ не найден')
    if not (settings.ONEC_ODATA_URL and settings.ONEC_ODATA_LOGIN and settings.ONEC_ODATA_PASSWORD):
        return back(f'/admin/orders/{order_id}', error='Не настроено подключение к 1С.')
    expected = [dict(onec_id=item.product.onec_id if item.product else None,
                     quantity=item.quantity, price=item.price_at_time) for item in order.items]
    def read():
        client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
        try:
            return check_order(client, order.id, expected)
        finally:
            client.close()
    try:
        result = await asyncio.to_thread(read)
    except Exception:
        logging.getLogger(__name__).exception('Read-only order reconciliation failed')
        return back(f'/admin/orders/{order_id}', error='Проверить заказ в 1С не удалось. Документы и остатки не изменены.')
    return render(request, 'admin_order_check.html', admin, order=order, result=result)


@router.get('/integration-1c/order-schema')
async def order_schema_diagnostics(admin: User = Depends(require())):
    """Support-only read: published field names, no client records or credentials."""
    import asyncio
    from app.config import settings
    from app.services.onec_odata import OneCClient
    from app.services.onec_schema import read_order_schema
    def read():
        client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
        try:
            return read_order_schema(client)
        finally:
            client.close()
    try:
        result = await asyncio.to_thread(read)
    except Exception:
        logging.getLogger(__name__).exception('1C order schema diagnostics failed')
        raise HTTPException(502, 'Состав опубликованных данных 1С прочитать не удалось.')
    return JSONResponse(result, headers={'Cache-Control':'no-store'})


@router.get('/orders/{order_id:int}/reservation-diagnostics')
async def reservation_diagnostics(order_id: int, db: AsyncSession = Depends(get_db),
                                  admin: User = Depends(require())):
    import asyncio
    from app.config import settings
    from app.services.onec_odata import OneCClient
    from app.services.onec_order_check import reservation_diagnostics as inspect
    if await db.get(Order, order_id) is None:
        raise HTTPException(404, 'Заказ не найден')
    def read():
        client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
        try:
            return inspect(client, order_id)
        finally:
            client.close()
    try:
        result = await asyncio.to_thread(read)
    except Exception:
        logging.getLogger(__name__).exception('Read-only reservation diagnostics failed')
        raise HTTPException(502, 'Проверить регистры резервов не удалось. Данные не изменены.')
    return JSONResponse(result, headers={'Cache-Control':'no-store'})


@router.get("/orders/new", response_class=HTMLResponse)
async def order_new(request: Request, thread: int | None = None, user: int | None = None,
                    db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    """Заказ за покупателя — из обращения или по звонку. Покупатель и его корзина подставляются."""
    customer, chat_thread, rows = None, None, []
    if thread:
        chat_thread = await db.get(ChatThread, thread)
        if chat_thread and chat_thread.user_id:
            user = chat_thread.user_id
    if user:
        customer = await db.get(User, user)
    if customer:
        for qty, mp in (await db.execute(
            select(UserCart.quantity, MobaPrice).join(Product, Product.id == UserCart.product_id)
            .join(MobaPrice, MobaPrice.sku == Product.sku).where(UserCart.user_id == customer.id)
        )).all():
            rows.append({"sku": mp.sku, "name": mp.name, "qty": qty,
                         "price": float(mp.our_base) if mp.our_base is not None else None,
                         "opt": float(mp.our_opt) if mp.our_opt else None,
                         "super_opt": float(mp.our_super_opt) if mp.our_super_opt else None})
    last = None
    if customer:
        last = (await db.execute(select(Order).where(Order.user_id == customer.id).order_by(Order.id.desc()).limit(1))).scalar_one_or_none()
    prefill = {
        "user_id": customer.id if customer else "",
        "user_label": customer.display_name if customer else "",
        "name": (last.customer_name if last else None) or (customer.full_name if customer else None) or (chat_thread.name if chat_thread else "") or "",
        "phone": (last.customer_phone if last else None) or (customer.phone if customer else None) or (chat_thread.phone if chat_thread else "") or "",
        "tariff": customer.effective_price_type if customer else "retail",
        "thread": chat_thread.id if chat_thread else "",
    }
    cities = (await db.execute(select(City).where(City.is_active.is_(True), City.name == "Самара").order_by(City.id))).scalars().all()
    checkout_token = request.session.setdefault('admin_checkout_token', token_urlsafe(24))
    return render(request, "admin_order_new.html", admin, prefill=prefill, rows=rows, cities=cities,
                  checkout_token=checkout_token)


@router.get("/api/users")
async def admin_find_users(q: str = "", db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    """Поиск покупателя для заказа: логин, имя, телефон."""
    q = q.strip()
    if len(q) < 2:
        return JSONResponse({"items": []})
    like = f"%{q}%"
    users = (await db.execute(select(User).where(or_(User.username.ilike(like), User.full_name.ilike(like), User.phone.ilike(like)))
                              .order_by(User.id.desc()).limit(8))).scalars().all()
    return JSONResponse({"items": [{"id": u.id, "label": u.display_name, "username": u.username, "phone": u.phone or "",
                                    "wholesale": u.is_wholesale, "tariff": u.effective_price_type} for u in users]})


@router.post("/orders/new")
async def order_create(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    form = await request.form()
    url = "/admin/orders/new" + (f"?thread={form.get('thread')}" if form.get("thread") else
                                 f"?user={form.get('user_id')}" if form.get("user_id") else "")
    checkout_token = str(form.get('checkout_token', ''))
    if not 16 <= len(checkout_token) <= 64:
        return back(url, error='Обновите форму заказа')
    previous_query = select(Order.id).where(Order.checkout_token == checkout_token, Order.source == 'admin')
    previous = (await db.execute(previous_query)).scalar_one_or_none()
    if previous is not None:
        return back(f'/admin/orders/{previous}', msg='Заказ уже оформлен')
    if checkout_token != request.session.get('admin_checkout_token'):
        return back(url, error='Обновите форму заказа')
    name, phone = (form.get("customer_name") or "").strip()[:200], (form.get("customer_phone") or "").strip()[:50]
    if not name or sum(ch.isdigit() for ch in phone) < 5:
        return back(url, error="Укажите имя и телефон покупателя")
    customer = await db.get(User, int(form["user_id"])) if (form.get("user_id") or "").isdigit() else None
    wholesale = bool(customer and customer.is_wholesale)
    try:
        city_id = int(form.get("city_id") or 0)
    except ValueError:
        city_id = 0
    if not await _check_city(db, city_id):
        return back(url, error="Выберите склад")
    wanted: dict[str, int] = {}
    quoted = {}
    skus, quantities, shown_prices = (form.getlist(field) for field in ('sku', 'qty', 'quoted_price'))
    if len(skus) != len(quantities) or len(skus) != len(shown_prices):
        return back(url, error='Обновите форму и проверьте состав заказа')
    for sku, qty, shown in zip(skus, quantities, shown_prices):
        sku = sku.strip()
        if not sku:
            continue
        try:
            n = int(qty)
        except ValueError:
            return back(url, error=f"Количество для {sku}: введите число")
        if n > 0:
            wanted[sku] = wanted.get(sku, 0) + min(n, 999)
            quoted[sku] = shown
    if not wanted:
        return back(url, error="Добавьте товары")
    prices = {mp.sku: mp for mp in (await db.execute(select(MobaPrice).where(MobaPrice.sku.in_(list(wanted))))).scalars()}
    items = []
    for sku, qty in wanted.items():
        mp = prices.get(sku)
        price = buyer_prices(mp, wholesale, authenticated=bool(customer), price_type=customer.effective_price_type if customer else None, pickup=bool(customer) and not (form.get("address") or "").strip())["price"] if mp else None
        if price is None:
            return back(url, error=f"У товара {sku} нет цены — задайте её в карточке товара")
        try:
            displayed_price = Decimal(quoted[sku])
        except InvalidOperation:
            return back(url, error=f"Цена {sku} отсутствует в предпросмотре")
        if not displayed_price.is_finite() or displayed_price != price:
            return back(url, error=f"Цена {sku} изменилась. Обновите форму заказа")
        items.append({"sku": sku, "qty": qty, "price": price})
    try:
        order = await order_service.create_order(
            db=db, user_id=customer.id if customer else None, city_id=city_id, cart_items=items,
            customer_name=name, customer_phone=phone, address=(form.get("address") or "").strip()[:500] or None,
            wholesale=wholesale, comment=(form.get("comment") or "").strip()[:1000] or None, source="admin",
            checkout_token=checkout_token,
        )
        order.manager_note = (form.get("manager_note") or "").strip()[:1000] or None
        if customer and form.get("clear_cart"):
            await cart.user_clear(db, customer.id, commit=False)
        thread = await db.get(ChatThread, int(form["thread"])) if (form.get("thread") or "").isdigit() else None
        if thread:
            await chat.add_message(db, thread, "staff", f"Оформил для вас заказ № {order.id} на {_rub(order.total_amount)}. "
                                                        "Менеджер свяжется для подтверждения.", author_id=admin.id)
        await db.commit()
    except order_service.OrderError as e:
        previous = (await db.execute(previous_query)).scalar_one_or_none()
        if previous is not None:
            return back(f'/admin/orders/{previous}', msg='Заказ уже оформлен')
        return back(url, error=str(e))
    request.session.pop('admin_checkout_token', None)
    telegram.fire(telegram.notify_new_order(order.id))
    return back(f"/admin/orders/{order.id}", msg=f"Заказ № {order.id} оформлен")


def _rub(value) -> str:
    return telegram.money(value).replace("\u00a0", " ")


@router.post("/orders/{order_id}/status")
async def update_order_status(order_id: int, request: Request, status: str = Form(...),
                              db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    referer = request.headers.get("referer") or ""
    target = f"/admin/orders/{order_id}" if f"/admin/orders/{order_id}" in referer else "/admin/orders"
    if status not in OrderStatus.__members__:
        return back(target, error="Неизвестный статус")
    current = await db.get(Order, order_id)
    if current and current.status.name == status:
        return back(target, msg="Статус не изменился")
    was_exported = bool(current and current.onec_exported_at)
    try:
        await order_service.change_order_status(db, order_id, OrderStatus[status], admin.id)
        await db.commit()
    except order_service.OrderError as e:
        return back(target, error=str(e))
    telegram.fire(telegram.notify_order_status(order_id))
    message = f"Статус заказа #{order_id} изменён"
    if was_exported:
        message += ". Заказ ранее передан в 1С: проверьте и измените его статус в 1С вручную."
    return back(target, msg=message)


# ───────────────────────── Товары ─────────────────────────


@router.get("/products", response_class=HTMLResponse)
async def admin_products(request: Request, q: str = "", page: int = 1, show: str = "active",
                         db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    st = (select(Stock.product_id, func.sum(Stock.quantity).label("qty")).group_by(Stock.product_id).subquery())
    conditions = []
    if q.strip():
        # Тот же поиск по ключевым словам, что и на витрине, плюс подстрока артикула
        conditions.append(or_(Product.sku.ilike(f"%{q.strip()}%"), and_(*search.conditions(q))))
    if show == "hidden":
        conditions.append(Product.is_active == 0)
    elif show == "low":
        conditions.extend([func.coalesce(st.c.qty, 0) <= Product.critical_stock_threshold, analytics.stocked()])
    else:
        show = "active"
        conditions.append(Product.is_active == 1)

    base = (
        select(Product, func.coalesce(st.c.qty, 0).label("qty"), MobaPrice.our_base, MobaPrice.our_opt)
        .outerjoin(st, st.c.product_id == Product.id)
        .outerjoin(MobaPrice, MobaPrice.sku == Product.sku)
        .where(*conditions)
    )
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    pages, page = _pages(total, page)
    order = search.order_by(q) if q.strip() else [Product.id]
    rows = (await db.execute(base.order_by(*order).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))).all()
    return render(request, "admin_products.html", admin, rows=rows, q=q, show=show,
                  page=page, pages=pages, total=total, lock_csrf=_prices_lock_csrf(request),
                  back_to=str(request.url.path) + ("?" + str(request.url.query) if request.url.query else ""))


@router.get("/scan")
async def scan_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    cities = (await db.execute(select(City).where(City.is_active.is_(True)).order_by(City.name))).scalars().all()
    return render(request, 'admin_scan.html', admin, cities=cities)


@router.get("/api/scan")
async def admin_scan_product(
    code: str = "", city_id: int = 0,
    db: AsyncSession = Depends(get_db), admin: User = Depends(require()),
):
    """Read-only lookup. Conflicting article/barcode owners require review."""
    from app.models import ProductPriceEvidence
    code = code.strip()
    headers = {'Cache-Control': 'no-store'}
    if not code or len(code) > 100 or any(ord(ch) < 32 for ch in code):
        return JSONResponse({"ok": False, "error": "Некорректный код товара"}, 400, headers=headers)
    from app.models.product import ProductBarcode
    products = (await db.execute(select(Product)
        .outerjoin(ProductPriceEvidence, ProductPriceEvidence.sku == Product.sku)
        .where(or_(Product.sku == code, Product.barcode == code, Product.id.in_(select(ProductBarcode.product_id).where(ProductBarcode.value == code)),
                   (Product.onec_id.is_(None) & (ProductPriceEvidence.barcode == code))))
        .limit(2))).scalars().all()
    if code.isdigit():
        from app.models.product import BarcodeEvent
        # An old numeric SKU still resolves its public URL. A scanner must not
        # interpret a retired 1C barcode printed on a label as that article.
        for product in list(products):
            if not product.onec_id or product.sku != code or product.barcode == code:
                continue
            active = (await db.execute(select(ProductBarcode.value).where(
                ProductBarcode.product_id == product.id, ProductBarcode.value == code))).scalar_one_or_none()
            if active:
                continue
            history = (await db.execute(select(BarcodeEvent.detail).where(BarcodeEvent.guid == product.onec_id))).scalars()
            if any(event.get('status') == 'изменение' and code in event['before'] and code not in event['after']
                   for event in history):
                products.remove(product)
    if not products:
        return JSONResponse({"ok": False, "error": "Артикул или подтверждённый штрихкод не найден"}, 404, headers=headers)
    if len(products) > 1:
        return JSONResponse({"ok": False, "error": "Код относится к нескольким товарам. Проверьте соответствия в 1С"}, 409, headers=headers)
    product = products[0]
    quantities = (select(func.coalesce(func.sum(Stock.quantity), 0)).join(City, City.id == Stock.city_id)
                  .where(Stock.product_id == product.id, City.is_active.is_(True)))
    if city_id > 0:
        quantities = quantities.where(Stock.city_id == city_id)
    quantity = (await db.execute(quantities)).scalar_one()
    listing = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalar_one_or_none()
    return JSONResponse({
        "ok": True, "sku": product.sku, "name": product.name, "stock": int(quantity),
        "product_id": product.id, "protected": product.prices_locked,
        **{key: format(value, '.2f') if value is not None else None for key, value in (
            ('purchase', product.purchase_price), ('opt', getattr(listing, 'sp_wholesale', None) or getattr(listing, 'our_opt', None) or product.price_opt),
            ('super_opt', getattr(listing, 'our_super_opt', None) or product.price_super_opt),
            ('retail', getattr(listing, 'sp_retail', None) or getattr(listing, 'our_base', None) or product.price_base))},
    }, headers=headers)


@router.get('/product-photos')
async def photo_queue(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    products = (await db.execute(select(Product)
        .where(Product.photo_sets['pending'].as_string().is_not(None)).order_by(Product.id).limit(100))).scalars().all()
    return render(request, 'admin_product_photos.html', admin, product=None, pending_products=products)


@router.get('/products/{product_id:int}/photos')
async def photo_page(product_id: int, request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.services.photo_import import gallery_urls
    from app.services.product_photos import product_photo
    product = await db.get(Product, product_id)
    if product is None:
        raise HTTPException(404, 'Товар не найден')
    gallery = gallery_urls(product)
    if not gallery:
        listing = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalar_one_or_none()
        cover = product.image_url or product_photo(listing or product)
        gallery = [cover] if cover else []
    return render(request, 'admin_product_photos.html', admin, product=product,
                  pending=(product.photo_sets or {}).get('pending', []),
                  gallery=gallery,
                  csrf=_prices_lock_csrf(request))


@router.get('/products/{product_id:int}/photos/{key}')
async def preview_photo(product_id: int, key: str, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from fastapi.responses import FileResponse
    from app.services.photo_import import PHOTO_KEY, pending_root
    product = await db.get(Product, product_id)
    if (product is None or not PHOTO_KEY.fullmatch(key)
            or key not in (product.photo_sets or {}).get('pending', [])):
        raise HTTPException(404)
    path = pending_root() / key
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})


@router.post('/products/{product_id:int}/photos')
async def update_photos(product_id: int, request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from asyncio import to_thread
    from app.services import photo_import
    form = await request.form()
    if not compare_digest(str(form.get('csrf', '')).encode(), _prices_lock_csrf(request).encode()):
        raise HTTPException(403, 'Обновите страницу и повторите')
    product = await db.get(Product, product_id, with_for_update=True)
    if product is None:
        raise HTTPException(404, 'Товар не найден')
    try:
        if form.get('action') == 'manual':
            file = form.get('photo')
            if not hasattr(file, 'read'):
                raise ValueError('Выберите изображение')
            payload = await file.read(photo_import.MAX_BYTES + 1)
            key = await to_thread(photo_import.image_key, payload, photo_import.MEDIA_ROOT)
            await photo_import.publish(db, product, manual=key, main=form.get('main') == '1')
        elif form.get('action') == 'publish':
            await photo_import.publish(db, product, expected=form.get('version'))
        else:
            raise ValueError('Неизвестное действие')
        await db.commit()
        logging.getLogger(__name__).info('Photos published product=%s admin=%s action=%s', product_id, admin.id, form.get('action'))
    except (OSError, ValueError) as exc:
        await db.rollback()
        logging.getLogger(__name__).warning('Photo approval failed product=%s admin=%s (%s)', product_id, admin.id, type(exc).__name__)
        raise HTTPException(422, str(exc) if isinstance(exc, ValueError) else 'Проверьте хранилище фотографий') from None
    return RedirectResponse(f'/admin/products/{product_id}/photos?msg=' + quote('Фотографии сохранены'), 303)


@router.get("/api/suggest")
async def admin_suggest(q: str = "", db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    """Подсказки для полей «Артикул» в приходе/списании: товары (включая скрытые) с общим остатком."""
    if len(q.strip()) < 2:
        return JSONResponse({"items": []})
    st = select(Stock.product_id, func.sum(Stock.quantity).label("qty")).group_by(Stock.product_id).subquery()
    rows = (
        await db.execute(
            select(Product.sku, Product.name, func.coalesce(st.c.qty, 0), MobaPrice.our_base, MobaPrice.our_opt, MobaPrice.our_super_opt)
            .join(MobaPrice, MobaPrice.sku == Product.sku)
            .outerjoin(st, st.c.product_id == Product.id)
            .where(or_(Product.sku.ilike(f"{q.strip()}%"), and_(*search.conditions(q))))
            .order_by(*search.order_by(q))
            .limit(10)
        )
    ).all()
    return JSONResponse({"items": [
        {"sku": sku, "name": name, "stock": int(qty), "url": "#",
         "price": float(base) if base is not None else None, "opt": float(opt) if opt else None,
         "super_opt": float(super_opt) if super_opt else None}
        for sku, name, qty, base, opt, super_opt in rows
    ]})


async def _product_form_context(db: AsyncSession) -> dict:
    return {
        "categories": (await db.execute(select(Category).order_by(Category.name))).scalars().all(),
        "suppliers": (await db.execute(select(Supplier).order_by(Supplier.name))).scalars().all(),
        "cities": (await db.execute(select(City).where(City.is_active.is_(True), City.name == "Самара").order_by(City.id))).scalars().all(),
    }


@router.get("/products/new", response_class=HTMLResponse)
async def product_new(request: Request, db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require())):
    return render(request, "admin_product_form.html", admin, product=None, mp=None, stocks={},
                  **await _product_form_context(db))


@router.post("/products/new")
async def product_create(request: Request, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(require())):
    from app.config import settings
    if settings.ONEC_SOURCE_ONLY:
        return back('/admin/integration-1c', error='Создайте товар в номенклатуре 1С, затем выполните обмен.')
    form = await request.form()
    sku = (form.get("sku") or "").strip()
    name = (form.get("name") or "").strip()
    try:
        if not sku or not name:
            raise ValueError("Артикул и название обязательны")
        if (await db.execute(select(Product.id).where(Product.sku == sku))).first():
            raise ValueError(f"Товар с артикулом {sku} уже существует")
        opt = round_money(_decimal(form.get("price_opt"), "ОПТ / Moba", allow_empty=False))
        if opt <= 0:
            raise ValueError("Цена должна быть больше нуля")
        cost = _decimal(form.get("purchase_price"), "Себестоимость")
        calculated = reference_prices(opt, purchase_price=cost)
        base, card, opt = calculated["base"], calculated["card"], calculated["opt"]
        threshold = int(form.get("critical_stock_threshold") or 5)
        if threshold < 0:
            raise ValueError("Порог не может быть отрицательным")
        category_id = int(form.get("category_id"))
        if not (await db.execute(select(Category.id).where(Category.id == category_id))).first():
            raise ValueError("Выберите категорию")
        supplier_id = await _supplier_id(db, form.get("supplier_id"))
    except (ValueError, TypeError) as e:
        return back("/admin/products/new", error=str(e) if str(e) else "Проверьте поля формы")

    slug = re.sub(r"[^a-z0-9]+", "-", sku.lower()).strip("-") or sku
    product = Product(
        sku=sku, name=name, slug=slug, category_id=category_id,
        description=(form.get("description") or "").strip() or None,
        price_base=base, price_card=card, price_opt=opt, price_super_opt=calculated["super_opt"], purchase_price=cost,
        critical_stock_threshold=threshold, is_active=1, supplier_id=supplier_id,
    )
    db.add(product)
    # Витрина читает цены из moba_prices — создаём (или обновляем оставшуюся от парсера) запись с нашими ценами
    mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == sku))).scalar_one_or_none()
    if mp:
        mp.name, mp.price, mp.our_base, mp.our_card, mp.our_opt, mp.url = name, opt, base, card, opt, None
        mp.our_super_opt = calculated["super_opt"]
        mp.price_source = "manual"
        mp.override_opt = opt
    else:
        db.add(MobaPrice(sku=sku, name=name, price=opt, our_base=base, our_card=card, our_opt=opt, our_super_opt=calculated["super_opt"], price_source="manual", override_opt=opt))
    await db.flush()
    for city in (await db.execute(select(City))).scalars().all():
        db.add(Stock(product_id=product.id, city_id=city.id, quantity=0))
    await db.commit()
    catalog_tree.invalidate()
    return back(f"/admin/products/{product.id}", msg="Товар создан. Оприходуйте остаток через «Приход товара».")


@router.get("/products/receive", response_class=HTMLResponse)
async def admin_receive_product(request: Request, db: AsyncSession = Depends(get_db),
                                admin: User = Depends(require())):
    ctx = await _product_form_context(db)
    return render(request, "admin_receive.html", admin, article=request.query_params.get("article"),
                  cities=ctx["cities"], suppliers=ctx["suppliers"])


@router.post("/products/receive")
async def admin_receive_product_post(
    article: str = Form(...), quantity: int = Form(...), city_id: int = Form(...),
    purchase_price: str = Form(""), supplier_id: str = Form(""), notes: str = Form(""),
    db: AsyncSession = Depends(get_db), admin: User = Depends(require()),
):
    product = (await db.execute(select(Product).where(Product.sku == article.strip()))).scalar_one_or_none()
    if not product:
        return back(f"/admin/products/receive?article={quote(article)}", error="Товар с таким артикулом не найден")
    if quantity <= 0:
        return back(f"/admin/products/receive?article={quote(article)}", error="Количество должно быть больше нуля")
    if quantity > 100_000:
        return back(f"/admin/products/receive?article={quote(article)}", error="Слишком большое количество")
    from app.config import settings
    if settings.ONEC_SOURCE_ONLY:
        return back('/admin/integration-1c', error='Оформите поступление в 1С, затем выполните обмен. Остатки ведутся в 1С.')
    try:
        cost = _decimal(purchase_price, "Закупочная цена")
        supplier = await _supplier_id(db, supplier_id)
        if not await _check_city(db, city_id):
            raise ValueError("Выберите склад")
    except ValueError as e:
        return back(f"/admin/products/receive?article={quote(article)}", error=str(e))

    if cost is not None:
        product.purchase_price = cost
        await _refresh_product_prices(db, product)
    if supplier:
        product.supplier_id = supplier
    stock = (
        await db.execute(select(Stock).where(Stock.product_id == product.id, Stock.city_id == city_id).with_for_update())
    ).scalar_one_or_none()
    if stock:
        stock.quantity += quantity
    else:
        db.add(Stock(product_id=product.id, city_id=city_id, quantity=quantity))
    db.add(InventoryTransaction(
        product_id=product.id, user_id=admin.id, quantity=quantity, type=TransactionType.RECEIPT,
        to_city_id=city_id, supplier_id=supplier, unit_cost=cost, notes=notes.strip() or None,
    ))
    await db.commit()
    return back("/admin/inventory", msg=f"Оприходовано {quantity} шт. «{product.name}»")


def _read_rows(filename: str, data: bytes) -> list[list]:
    """Строки таблицы из .xlsx или .csv (разделитель «;» или «,», кодировка UTF-8 или Windows-1251)."""
    if filename.lower().endswith(".xlsx"):
        import io
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        return [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    import csv
    import io
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251")
    dialect = csv.Sniffer().sniff(text[:2000], delimiters=";,\t")
    return list(csv.reader(io.StringIO(text), dialect))


@router.post("/products/receive/upload", response_class=HTMLResponse)
async def admin_receive_upload(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    """Приход поставки файлом: Артикул / Количество / Цена (закупка). Всё одной транзакцией."""
    from app.config import settings
    if settings.ONEC_SOURCE_ONLY:
        return back('/admin/integration-1c', error='Загрузите поступление в 1С, затем выполните обмен.')
    form = await request.form()
    upload = form.get("file")
    ctx = await _product_form_context(db)
    errors: list[str] = []

    def done(ok=0, units=0):
        return render(request, "admin_receive.html", admin, article=None, cities=ctx["cities"],
                      suppliers=ctx["suppliers"], report={"ok": ok, "units": units, "errors": errors})

    try:
        city_id = int(form.get("city_id") or 0)
        supplier = await _supplier_id(db, form.get("supplier_id"))
        if not await _check_city(db, city_id):
            raise ValueError("Выберите склад")
        if not upload or not getattr(upload, "filename", ""):
            raise ValueError("Выберите файл")
        data = await upload.read()
        if len(data) > 10 * 1024 * 1024:
            raise ValueError("Файл больше 10 МБ")
        rows = [r for r in _read_rows(upload.filename, data) if any(c not in (None, "") for c in r)]
    except Exception as e:  # битый файл, неверный формат
        errors.append(str(e) or "Не удалось прочитать файл")
        return done()
    if not rows:
        errors.append("Файл пустой")
        return done()

    header = [str(c or "").strip().lower() for c in rows[0]]
    find = lambda *keys: next((i for i, h in enumerate(header) if any(k in h for k in keys)), None)
    i_sku, i_qty, i_cost = find("артикул", "sku", "код"), find("кол", "qty", "шт"), find("закуп", "цен", "price", "cost")
    if i_sku is None or i_qty is None:
        errors.append("Не нашли колонки «Артикул» и «Количество» в первой строке")
        return done()

    ok = units = 0
    for n, r in enumerate(rows[1:], start=2):
        sku = str(r[i_sku] or "").strip() if i_sku < len(r) else ""
        if not sku:
            continue
        try:
            qty = int(float(str(r[i_qty]).replace(",", ".")))
            cost = _decimal(str(r[i_cost]), "Цена") if i_cost is not None and i_cost < len(r) and r[i_cost] not in (None, "") else None
        except (TypeError, ValueError):
            errors.append(f"Строка {n} ({sku}): количество или цена — не число")
            continue
        if qty <= 0 or qty > 100_000:
            errors.append(f"Строка {n} ({sku}): количество {qty}")
            continue
        product = (await db.execute(select(Product).where(Product.sku == sku))).scalar_one_or_none()
        if not product:
            errors.append(f"Строка {n}: артикул {sku} не найден")
            continue
        if cost is not None:
            product.purchase_price = cost
            await _refresh_product_prices(db, product)
        if supplier:
            product.supplier_id = supplier
        stock = (await db.execute(select(Stock).where(Stock.product_id == product.id, Stock.city_id == city_id)
                                  .with_for_update())).scalar_one_or_none()
        if stock:
            stock.quantity += qty
        else:
            db.add(Stock(product_id=product.id, city_id=city_id, quantity=qty))
        db.add(InventoryTransaction(product_id=product.id, user_id=admin.id, quantity=qty, type=TransactionType.RECEIPT,
                                    to_city_id=city_id, supplier_id=supplier, unit_cost=cost,
                                    notes=f"Поставка файлом {upload.filename[:80]}"))
        ok += 1
        units += qty
    await db.commit()
    return done(ok, units)


@router.get("/products/writeoff", response_class=HTMLResponse)
async def admin_writeoff(request: Request, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(require())):
    ctx = await _product_form_context(db)
    return render(request, "admin_writeoff.html", admin, article=request.query_params.get("article"),
                  cities=ctx["cities"])


@router.post("/products/writeoff")
async def admin_writeoff_post(
    article: str = Form(...), quantity: int = Form(...), city_id: int = Form(...), notes: str = Form(""),
    db: AsyncSession = Depends(get_db), admin: User = Depends(require()),
):
    url = f"/admin/products/writeoff?article={quote(article)}"
    from app.config import settings
    if settings.ONEC_SOURCE_ONLY:
        return back('/admin/integration-1c', error='Оформите списание в 1С, затем выполните обмен.')
    product = (await db.execute(select(Product).where(Product.sku == article.strip()))).scalar_one_or_none()
    if not product:
        return back(url, error="Товар с таким артикулом не найден")
    if quantity <= 0:
        return back(url, error="Количество должно быть больше нуля")
    stock = (
        await db.execute(select(Stock).where(Stock.product_id == product.id, Stock.city_id == city_id).with_for_update())
    ).scalar_one_or_none()
    if not stock or stock.quantity < quantity:
        return back(url, error=f"На складе только {stock.quantity if stock else 0} шт.")
    stock.quantity -= quantity
    db.add(InventoryTransaction(
        product_id=product.id, user_id=admin.id, quantity=-quantity, type=TransactionType.WRITE_OFF,
        from_city_id=city_id, notes=notes.strip() or None,
    ))
    await db.commit()
    return back("/admin/inventory", msg=f"Списано {quantity} шт. «{product.name}»")


@router.get("/products/{product_id}", response_class=HTMLResponse)
async def product_edit(product_id: int, request: Request, db: AsyncSession = Depends(get_db),
                       admin: User = Depends(require())):
    product = (
        await db.execute(select(Product).options(selectinload(Product.stocks)).where(Product.id == product_id))
    ).scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Товар не найден")
    mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalars().first()
    history = (
        await db.execute(
            select(InventoryTransaction)
            .options(joinedload(InventoryTransaction.user), joinedload(InventoryTransaction.supplier))
            .where(InventoryTransaction.product_id == product_id)
            .order_by(InventoryTransaction.created_at.desc()).limit(20)
        )
    ).scalars().all()
    return render(request, "admin_product_form.html", admin, product=product, mp=mp,
                  stocks={s.city_id: s.quantity for s in product.stocks}, history=history,
                  lock_csrf=_prices_lock_csrf(request), **await _product_form_context(db))


@router.post("/products/{product_id}")
async def product_update(product_id: int, request: Request, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(require())):
    product = (await db.execute(select(Product).where(Product.id == product_id))).scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Товар не найден")
    form = await request.form()
    url = f"/admin/products/{product_id}"
    try:
        name = (form.get("name") or "").strip()
        if not name:
            raise ValueError("Название не может быть пустым")
        cost = _decimal(form.get("purchase_price"), "Себестоимость")
        opt = _decimal(form.get("price_opt"), "ОПТ")
        mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalar_one_or_none()
        current_opt = mp.our_opt if mp else product.price_opt
        if cost != product.purchase_price or opt != current_opt:
            raise ValueError('Цены меняются отдельно с предварительным просмотром: откройте «Ручные цены» или «Массовый импорт цен».')
        threshold = int(form.get("critical_stock_threshold") or 0)
        if threshold < 0:
            raise ValueError("Порог не может быть отрицательным")
        new_stocks = {int(k[6:]): int(v) for k, v in form.items() if k.startswith("stock_") and str(v).strip() != ""}
        if any(v < 0 for v in new_stocks.values()):
            raise ValueError("Остаток не может быть отрицательным")
        city_ids = set((await db.execute(select(City.id))).scalars())
        new_stocks = {cid: v for cid, v in new_stocks.items() if cid in city_ids}
        supplier_id = await _supplier_id(db, form.get("supplier_id"))
        category_id = int(form.get("category_id") or product.category_id)
        if not (await db.execute(select(Category.id).where(Category.id == category_id))).first():
            raise ValueError("Выберите категорию")
    except (ValueError, TypeError) as e:
        return back(url, error=str(e) or "Проверьте поля формы")

    from app.config import settings
    if settings.ONEC_SOURCE_ONLY:
        saved_stocks = {row.city_id: row.quantity for row in (await db.execute(select(Stock).where(Stock.product_id == product_id))).scalars()}
        if any(saved_stocks.get(city_id, 0) != qty for city_id, qty in new_stocks.items()):
            return back(url, error='Остатки изменяются в 1С. Сохраните документ в 1С и выполните обмен.')
    product.name = name
    product.description = (form.get("description") or "").strip() or None
    product.category_id = category_id
    product.supplier_id = supplier_id
    product.critical_stock_threshold = threshold
    if mp:
        mp.name = name

    # Ручная корректировка остатков по городам (как «Изменить остаток вручную» в боте)
    current = {s.city_id: s for s in (await db.execute(select(Stock).where(Stock.product_id == product_id))).scalars()}
    for city_id, qty in new_stocks.items():
        stock = current.get(city_id)
        old = stock.quantity if stock else 0
        if qty == old:
            continue
        if stock:
            stock.quantity = qty
        else:
            db.add(Stock(product_id=product_id, city_id=city_id, quantity=qty))
        db.add(InventoryTransaction(
            product_id=product_id, user_id=admin.id, type=TransactionType.ADJUSTMENT, quantity=qty - old,
            to_city_id=city_id if qty > old else None, from_city_id=city_id if qty < old else None,
            notes=f"Корректировка из админки ({old} → {qty})",
        ))
    await db.commit()
    catalog_tree.invalidate()
    return back(url, msg="Карточка сохранена на сайте. Цены не изменены.")


@router.post('/products/{product_id:int}/prices-lock')
async def product_prices_lock(product_id: int, request: Request,
                              db: AsyncSession = Depends(get_db),
                              admin: User = Depends(require())):
    form = await request.form()
    token = request.session.get('prices_lock_csrf')
    if not token or not compare_digest(token, str(form.get('csrf') or '')):
        raise HTTPException(status_code=403, detail='Откройте страницу товаров заново')
    from app.config import settings
    if settings.EXCEL_PRICES_WRITE_ENABLED and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False):
        raise HTTPException(409, 'Смените режим в центре управления ценами. Общий замок защищает подтверждённые цены от старого обмена.')
    product = (await db.execute(select(Product).where(Product.id == product_id)
                                .with_for_update())).scalar_one_or_none()
    if product is None:
        raise HTTPException(status_code=404, detail='Товар не найден')
    product.prices_locked = not product.prices_locked
    product.wholesale_locked = product.retail_locked = product.prices_locked
    await db.commit()
    if 'application/json' in request.headers.get('accept', ''):
        return JSONResponse({'locked': product.prices_locked,
                             'message': 'Цены защищены' if product.prices_locked
                                        else 'Автоматическое обновление разрешено'})
    target = _prices_lock_return(str(form.get('back_to') or ''), product_id)
    return back(target, msg='Цены защищены' if product.prices_locked else 'Замок снят')


@router.post("/products/{product_id}/toggle")
async def product_toggle(product_id: int, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(require())):
    product = (await db.execute(select(Product).where(Product.id == product_id))).scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Товар не найден")
    product.is_active = 0 if product.is_active else 1
    await db.commit()
    catalog_tree.invalidate()
    return back(f"/admin/products/{product_id}",
                msg="Товар возвращён в каталог" if product.is_active else "Товар скрыт из каталога")


# ───────────────────── Согласованное редактирование номенклатуры 1С ─────────────────────
def _onec_catalog_editor_available():
    from app.config import settings
    return bool(settings.ONEC_SOURCE_ONLY and settings.ONEC_CATALOG_WRITE_ENABLED and
                settings.ONEC_ODATA_URL and settings.ONEC_ODATA_LOGIN and settings.ONEC_ODATA_PASSWORD)


def _onec_catalog_read(onec_id):
    from app.config import settings
    from app.services.onec_odata import OneCClient
    from app.services.onec_catalog_editor import read_item
    client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN,
                        settings.ONEC_ODATA_PASSWORD)
    try:
        return read_item(client, onec_id)
    finally:
        client.close()


def _onec_catalog_update(onec_id, name, version):
    from app.config import settings
    from app.services.onec_odata import OneCClient
    from app.services.onec_catalog_editor import update_name
    client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN,
                        settings.ONEC_ODATA_PASSWORD)
    try:
        return update_name(client, onec_id, name, expected_version=version)
    finally:
        client.close()


@router.get('/products/{product_id:int}/onec', response_class=HTMLResponse)
async def onec_product_page(product_id: int, request: Request, db: AsyncSession = Depends(get_db),
                            admin: User = Depends(require())):
    import asyncio
    product = await db.get(Product, product_id)
    if product is None:
        raise HTTPException(404, 'Товар не найден')
    csrf = request.session.get('onec_item_csrf') or token_urlsafe(30)
    request.session['onec_item_csrf'] = csrf
    enabled = _onec_catalog_editor_available()
    current, error_message = None, None
    if enabled and product.onec_id:
        try:
            current = await asyncio.to_thread(_onec_catalog_read, product.onec_id)
        except Exception:
            logging.getLogger(__name__).exception('1C nomenclature read failed')
            error_message = 'Не удалось прочитать карточку 1С. Проверьте права OData и журнал обмена.'
    return render(request, 'admin_onec_product.html', admin, product=product,
                  csrf=csrf, enabled=enabled, current=current, preview=False,
                  requested=None, error_message=error_message)


@router.post('/products/{product_id:int}/onec', response_class=HTMLResponse)
async def onec_product_change(product_id: int, request: Request,
                              db: AsyncSession = Depends(get_db),
                              admin: User = Depends(require())):
    import asyncio
    import time
    form = await request.form()
    csrf = str(request.session.get('onec_item_csrf') or '')
    if not csrf or not compare_digest(csrf, str(form.get('csrf') or '')):
        raise HTTPException(403, 'Откройте карточку 1С заново')
    if not _onec_catalog_editor_available():
        raise HTTPException(403, 'Запись номенклатуры в 1С отключена')
    product = await db.get(Product, product_id)
    if product is None or not product.onec_id:
        raise HTTPException(404, 'Товар не связан с номенклатурой 1С')
    action = str(form.get('action') or '')
    path = f'/admin/products/{product_id}/onec'
    if action == 'preview':
        name = str(form.get('name') or '').strip()
        if not 1 <= len(name) <= 100 or any(ord(c) < 32 for c in name):
            return back(path, error='Название в 1С: от 1 до 100 символов без управляющих знаков')
        try:
            current = await asyncio.to_thread(_onec_catalog_read, product.onec_id)
        except Exception:
            logging.getLogger(__name__).exception('1C preview read failed')
            return back(path, error='Невозможно проверить название в 1С; запись отменена')
        request.session['onec_item_preview'] = {
            'product_id': product.id, 'onec_id': product.onec_id,
            'version': current['DataVersion'], 'original': current['Description'],
            'site_name': product.name, 'requested': name, 'created_at': time.time()}
        return render(request, 'admin_onec_product.html', admin, product=product,
                      csrf=csrf, enabled=True, current=current, preview=True,
                      requested=name, error_message=None)
    if action != 'apply':
        raise HTTPException(400, 'Неизвестная операция')
    pending = request.session.pop('onec_item_preview', None) or {}
    if (pending.get('product_id') != product.id or pending.get('onec_id') != product.onec_id
            or not pending.get('version') or time.time() - pending.get('created_at', 0) > 600):
        return back(path, error='Предпросмотр устарел; подтвердите изменения заново')
    if product.name != pending.get('site_name'):
        return back(path, error='Название изменили на сайте после предпросмотра; обновите карточку.')
    try:
        await asyncio.to_thread(_onec_catalog_update, product.onec_id,
                                pending['requested'], pending['version'])
    except ValueError as exc:
        return back(path, error=str(exc))
    except Exception:
        logging.getLogger(__name__).exception('1C nomenclature write failed')
        return back(path, error='1С не подтвердила запись. Проверьте журнал и повторите предпросмотр.')
    # There is no distributed transaction between PostgreSQL and 1C:
    # perform the site update only after 1C has read back the new name.
    try:
        locked = (await db.execute(select(Product).where(Product.id == product_id)
                                   .with_for_update())).scalar_one_or_none()
        if (locked is None or locked.onec_id != pending['onec_id'] or
                locked.name != pending['site_name']):
            raise ValueError('Локальная карточка изменилась параллельно')
        locked.name = pending['requested']
        price_row = (await db.execute(select(MobaPrice).where(
            MobaPrice.sku == locked.sku))).scalar_one_or_none()
        if price_row:
            price_row.name = pending['requested']
        await db.commit()
    except Exception:
        await db.rollback()
        logging.getLogger(__name__).exception('Site name save failed after confirmed 1C write')
        return back(path, error='Название сохранено в 1С, но обновление сайта не подтвердилось. Запустите обмен с 1С.')
    catalog_tree.invalidate()
    return back(path, msg='Название подтверждено в 1С и сохранено на сайте; цены и остатки не изменены')


# ───────────────────────── Склад ─────────────────────────


@router.get("/inventory", response_class=HTMLResponse)
async def admin_inventory(request: Request, type: str = "all", page: int = 1, days: int = 30,
                          db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    T = InventoryTransaction
    cond = []
    if type in TransactionType.__members__:
        cond.append(T.type == TransactionType[type])
    else:
        type = "all"
    total = (await db.execute(select(func.count(T.id)).where(*cond))).scalar_one()
    pages, page = _pages(total, page)
    transactions = (
        await db.execute(
            select(T)
            .options(joinedload(T.product), joinedload(T.user), joinedload(T.to_city),
                     joinedload(T.from_city), joinedload(T.supplier))
            .where(*cond)
            .order_by(T.created_at.desc())
            .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
        )
    ).scalars().all()
    days = days if days in (7, 30, 90) else 30
    return render(request, "admin_inventory.html", admin, transactions=transactions, type=type,
                  TransactionType=TransactionType, page=page, pages=pages, total=total, days=days,
                  report=await analytics.movement_report(db, days=days))


@router.get("/alerts", response_class=HTMLResponse)
async def admin_alerts(request: Request, db: AsyncSession = Depends(get_db),
                       admin: User = Depends(require())):
    st = (select(Stock.product_id, func.sum(Stock.quantity).label("qty")).group_by(Stock.product_id).subquery())
    qty = func.coalesce(st.c.qty, 0)
    rows = (
        await db.execute(
            select(Product, qty.label("qty"))
            .outerjoin(st, st.c.product_id == Product.id)
            .where(Product.is_active == 1, qty <= Product.critical_stock_threshold, analytics.stocked())
            .order_by(qty, Product.name)
            .limit(500)
        )
    ).all()
    return render(request, "admin_alerts.html", admin, rows=rows)


@router.get("/forecast", response_class=HTMLResponse)
async def admin_forecast(request: Request, db: AsyncSession = Depends(get_db),
                         admin: User = Depends(require())):
    forecast = await analytics.procurement_forecast(db)
    counts = {k: sum(1 for f in forecast if f["urgency"] == k) for k in ("EMPTY", "HIGH", "MEDIUM")}
    return render(request, "admin_forecast.html", admin, forecast=forecast[:200], counts=counts)


@router.get("/suppliers", response_class=HTMLResponse)
async def admin_suppliers(request: Request, db: AsyncSession = Depends(get_db),
                          admin: User = Depends(require())):
    return render(request, "admin_suppliers.html", admin, rows=await analytics.supplier_analysis(db))


@router.post("/suppliers/add")
async def add_supplier(name: str = Form(...), contact_info: str = Form(""), average_delivery_days: int = Form(0),
                       db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    if not name.strip():
        return back("/admin/suppliers", error="Укажите название поставщика")
    db.add(Supplier(name=name.strip(), contact_info=contact_info.strip() or None,
                    average_delivery_days=max(0, average_delivery_days)))
    await db.commit()
    return back("/admin/suppliers", msg="Поставщик добавлен")


# ───────────────────────── Аналитика и финансы ─────────────────────────


@router.get("/analytics", response_class=HTMLResponse)
async def admin_analytics(request: Request, db: AsyncSession = Depends(get_db),
                          admin: User = Depends(require())):
    return render(request, "admin_analytics.html", admin,
                  kpi=await analytics.sales_kpi(db), abc=await analytics.abc_analysis(db),
                  top_clients=await analytics.top_clients(db))


@router.get("/finance", response_class=HTMLResponse)
async def admin_finance(request: Request, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require())):
    return render(request, "admin_finance.html", admin,
                  fin=await analytics.finance_summary(db), stock=await analytics.stock_summary(db),
                  top_margin=await analytics.top_margin_products(db))


# ───────────────────────── Пользователи и опт ─────────────────────────


@router.get("/users", response_class=HTMLResponse)
async def admin_users(request: Request, q: str = "", page: int = 1, sort: str = "id", direction: str = "asc",
                      db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.config import settings
    cond = [or_(User.username.ilike(f"%{q.strip()}%"), User.full_name.ilike(f"%{q.strip()}%"), User.phone.ilike(f"%{q.strip()}%"))] if q.strip() else []
    total = (await db.execute(select(func.count(User.id)).where(*cond))).scalar_one()
    pages, page = _pages(total, page)
    columns = {
        'id': User.id,
        'name': func.lower(func.coalesce(func.nullif(User.full_name, ''), User.username)),
        'phone': func.nullif(User.phone, ''),
        'role': case((or_(User.is_admin.is_(True), User.role == UserRole.ADMIN), 'Администратор'),
                     (User.role == UserRole.WHOLESALE, 'Оптовый покупатель'), else_='Покупатель'),
        'tariff': case((and_(User.id == settings.SUPER_OPT_OWNER_USER_ID,
                            User.price_type == 'super_wholesale'), 1), else_=0),
    }
    sort = sort if sort in columns else 'id'
    direction = direction if direction in ('asc', 'desc') else 'asc'
    column = columns[sort]
    order = column.desc() if direction == 'desc' else column.asc()
    users = (
        await db.execute(select(User).where(*cond).order_by(order.nulls_last(), User.id)
                         .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    ).scalars().all()
    return render(request, "admin_users.html", admin, users=users, UserRole=UserRole, q=q,
                  sort=sort, direction=direction, page=page, pages=pages, total=total)


@router.post("/users/{target_id}/role")
async def change_user_role(target_id: int, role: str = Form(...), db: AsyncSession = Depends(get_db),
                           admin: User = Depends(require())):
    if role not in UserRole.__members__:
        return back("/admin/users", error="Неизвестная роль")
    target = (await db.execute(select(User).where(User.id == target_id))).scalar_one_or_none()
    if not target:
        return back("/admin/users", error="Пользователь не найден")
    if target.id == admin.id and role != "ADMIN":
        return back("/admin/users", error="Нельзя снять роль администратора с самого себя")
    target.role = UserRole[role]
    target.is_admin = target.role == UserRole.ADMIN
    await db.commit()
    return back("/admin/users", msg=f"Роль пользователя {target.display_name} изменена")


@router.post("/users/{target_id}/price-type")
async def change_price_type(target_id: int, price_type: str = Form(...), db: AsyncSession = Depends(get_db),
                            admin: User = Depends(require())):
    if price_type not in ("retail", "wholesale", "super_wholesale"):
        return back("/admin/users", error="Неизвестный тариф")
    target = await db.get(User, target_id)
    if not target:
        return back("/admin/users", error="Пользователь не найден")
    if price_type == 'super_wholesale' and not target.is_super_opt_owner:
        return back("/admin/users", error="СуперОПТ доступен только личному аккаунту владельца")
    target.price_type = price_type
    await db.commit()
    return back("/admin/users", msg="Тариф цен сохранён")


@router.post("/users/{target_id}/password-reset", response_class=HTMLResponse)
async def customer_password_reset(target_id: int, request: Request, identity_checked: str = Form(""),
                                  db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    if identity_checked != "1":
        return back("/admin/users", error="Сначала проверьте, что обращается владелец аккаунта")
    target = await db.get(User, target_id)
    if not target or target.is_superuser or not target.can_sign_in:
        return back("/admin/users", error="Ссылка доступна только для активного аккаунта покупателя")
    key = f"support-reset:admin:{admin.id}"
    if cart.redis_client.incr(key) == 1:
        cart.redis_client.expire(key, 900)
    if int(cart.redis_client.get(key)) > 10:
        raise HTTPException(status_code=429, detail="Подождите 15 минут перед выдачей новых ссылок")
    token = accounts.new_password_reset(target)
    logging.getLogger(__name__).warning("Customer password reset issued by admin=%s for user=%s", admin.id, target.id)
    return render(request, "admin_password_reset.html", admin, target=target,
                  reset_url=telegram.site(f"/auth/reset?token={token}"))


@router.get("/wholesale", response_class=HTMLResponse)
async def admin_wholesale(request: Request, show: str = "pending", db: AsyncSession = Depends(get_db),
                          admin: User = Depends(require())):
    query = select(WholesaleApplication).options(joinedload(WholesaleApplication.user))
    if show != "all":
        show = "pending"
        query = query.where(WholesaleApplication.status == ApplicationStatus.PENDING)
    apps = (await db.execute(query.order_by(WholesaleApplication.created_at.desc()))).scalars().all()
    return render(request, "admin_wholesale.html", admin, applications=apps, show=show, csrf=_prices_lock_csrf(request))


@router.post("/wholesale/{app_id}/status")
async def update_wholesale_status(app_id: int, request: Request, status: str = Form(...), csrf: str = Form(''),
                                  db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.services import wholesale
    if not compare_digest(csrf.encode(), _prices_lock_csrf(request).encode()):
        raise HTTPException(403, 'Обновите страницу и повторите')
    try:
        application = await wholesale.decide(db, app_id, status)
        await db.commit()
    except ValueError as exc:
        await db.rollback()
        return back("/admin/wholesale", error=str(exc))
    approved = status == 'APPROVED'
    telegram.fire(telegram.notify_wholesale_result(application.user_id, approved, application.tariff))
    return back("/admin/wholesale", msg=f"Заявка #{app_id} {'одобрена' if approved else 'отклонена'}")


# ───────────────────────── Рассылки ─────────────────────────


@router.get("/mailing", response_class=HTMLResponse)
async def admin_mailing(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    mailings = (await db.execute(select(Mailing).order_by(Mailing.created_at.desc()))).scalars().all()
    segments = {
        "all": (await db.execute(select(func.count(User.id)))).scalar_one(),
        "wholesale": (await db.execute(select(func.count(User.id)).where(User.role == UserRole.WHOLESALE))).scalar_one(),
        "retail": (await db.execute(select(func.count(User.id)).where(User.role == UserRole.RETAIL))).scalar_one(),
    }
    return render(request, "admin_mailing.html", admin, mailings=mailings, segments=segments)


@router.post("/mailing/create")
async def create_mailing(subject: str = Form(...), body_template: str = Form(...), target_segment: str = Form(...),
                         db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    if target_segment not in ("all", "wholesale", "retail"):
        return back("/admin/mailing", error="Неизвестный сегмент")
    if not subject.strip() or not body_template.strip():
        return back("/admin/mailing", error="Заполните тему и текст рассылки")
    db.add(Mailing(subject=subject.strip(), body_template=body_template.strip(), target_segment=target_segment))
    await db.commit()
    return back("/admin/mailing", msg="Черновик рассылки сохранён")


# ───────────────────────── Настройки цен ─────────────────────────

PRICE_SETTINGS = {
    "COEF_OPT": "Коэффициент оптовой цены к базовой",
    "BASE_FROM": "ОПТ из подтверждённого discountPrice Moba, затем утверждённый Excel и резервный ОПТ",
}


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    configs = {c.key: c.value for c in (await db.execute(select(SystemConfig))).scalars().all()}
    from app.services import seasonal
    csrf = request.session.setdefault('appearance_csrf', token_urlsafe(30))
    return render(request, "admin_settings.html", admin, configs=configs,
                  appearance_csrf=csrf, holiday_enabled=configs.get(seasonal.KEY, '1') != '0')



@router.post('/settings/appearance')
async def update_appearance(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.services import seasonal
    form = await request.form()
    if not compare_digest(str(request.session.get('appearance_csrf') or ''), str(form.get('csrf') or '')) or not request.session.get('appearance_csrf'):
        raise HTTPException(403, 'Обновите страницу настроек')
    item = await db.get(SystemConfig, seasonal.KEY)
    value = '1' if form.get('holiday_enabled') == '1' else '0'
    if item: item.value = value
    else: db.add(SystemConfig(key=seasonal.KEY, value=value, description='Новогоднее оформление: 02.12.2026–14.01.2027'))
    await db.commit()
    seasonal.invalidate()
    return back('/admin/settings', msg='Оформление сохранено. Настройки цен не изменены.')

@router.post("/settings")
async def update_settings(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.config import settings
    if settings.ONEC_SOURCE_ONLY or not settings.MOBA_AUTO_PRICING_ENABLED:
        return back('/admin/excel-prices', msg='Управляйте источниками в центре цен. Продажные цены публикуются после проверки в 1С.')
    updated = await recalculate_all(db)
    return back("/admin/settings", msg=f"Пересчитано незаблокированных товаров: {updated}")


# ───────────────────────── Интеграция с 1С ─────────────────────────


@router.get('/guide', response_class=HTMLResponse)
async def operator_guide(request: Request, admin: User = Depends(require())):
    return render(request, 'admin_guide.html', admin)


@router.get("/integration-1c", response_class=HTMLResponse)
async def integration_1c(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.config import settings
    from app.services.onec_hold_audit import hold_metrics

    stats = {
        "products_linked": (await db.execute(select(func.count(Product.id)).where(Product.onec_id.isnot(None)))).scalar_one(),
        "products_total": (await db.execute(select(func.count(Product.id)))).scalar_one(),
        "orders_pending": (
            await db.execute(select(func.count(Order.id)).where(
                Order.onec_exported_at.is_(None), Order.status != OrderStatus.CANCELLED))
        ).scalar_one(),
        "orders_exported": (await db.execute(select(func.count(Order.id)).where(Order.onec_exported_at.isnot(None)))).scalar_one(),
    }
    # Read-only checks. Keep the report inside the existing admin-only page;
    # no recalculation, external 1C request or writes happen here.
    locked = Product.prices_locked.is_(True)
    missing_sale = or_(Product.price_base.is_(None), Product.price_base <= 0,
                       Product.price_opt.is_(None), Product.price_opt <= 0)
    stats['locked_total'] = (await db.execute(
        select(func.count(Product.id)).where(locked))).scalar_one()
    stats['locked_missing_sale'] = (await db.execute(
        select(func.count(Product.id)).where(locked, missing_sale))).scalar_one()
    stats['locked_unlinked_1c'] = (await db.execute(
        select(func.count(Product.id)).where(locked,
            or_(Product.onec_id.is_(None), Product.onec_id == '')))).scalar_one()
    stats['locked_ready_1c'] = (await db.execute(
        select(func.count(Product.id)).where(
            locked, Product.is_active == 1,
            Product.onec_id.isnot(None), Product.onec_id != '',
            Product.price_base > 0, Product.price_opt > 0))).scalar_one()
    stats['locked_missing_cost'] = (await db.execute(
        select(func.count(Product.id)).where(
            locked, or_(Product.purchase_price.is_(None), Product.purchase_price <= 0)))).scalar_one()
    stats['locked_below_cost'] = (await db.execute(
        select(func.count(Product.id)).where(
            locked, Product.purchase_price > 0,
            or_(and_(Product.price_base.isnot(None), Product.price_base < Product.purchase_price),
                and_(Product.price_opt.isnot(None), Product.price_opt < Product.purchase_price),
                and_(Product.price_super_opt.isnot(None),
                     Product.price_super_opt < Product.purchase_price))))).scalar_one()
    stats['locked_super_below_margin'] = (await db.execute(
        select(func.count(Product.id)).where(
            locked, Product.purchase_price > 0, Product.price_super_opt.isnot(None),
            Product.price_super_opt < Product.purchase_price * Decimal('1.15')))).scalar_one()
    # Incoming CommerceML switch does not tell us whether outgoing OData writes run.
    import os
    import json
    from pathlib import Path
    outgoing = {
        'jobs_enabled': os.environ.get('RUN_JOBS') == '1',
        'odata_configured': bool(settings.ONEC_ODATA_URL and settings.ONEC_ODATA_LOGIN
                                 and settings.ONEC_ODATA_PASSWORD),
        'last_completed': None,
        'last_changed': None,
        'last_verified': None,
    }
    for f in (Path('var/onec-sync/latest-prices-only-result.json'), Path('var/onec-sync/state.json')):
        try:
            if not f.is_file():
                continue
            raw = json.loads(f.read_text(encoding='utf-8'))
            summary = raw.get('summary') or raw
            if summary.get('verified') is True and (summary.get('at') or raw.get('completed_at')):
                outgoing['last_completed'] = summary.get('at') or raw.get('completed_at')
                outgoing['last_changed'] = summary.get('changed_price_rows')
                outgoing['last_verified'] = True
                break
        except (OSError, ValueError, TypeError, AttributeError):
            # A missing/incomplete diagnostics file must not break the admin page.
            continue
    holds = await hold_metrics(db)
    cities = (await db.execute(select(City).where(City.name == "Самара").order_by(City.id))).scalars().all()
    return render(request, "admin_integration_1c.html", admin, s=settings, stats=stats, cities=cities,
                  holds=holds,
                  exchange_csrf=_prices_lock_csrf(request), exchange_job=_exchange_job_status(),
                  outgoing=outgoing, exchange_url=str(request.base_url).rstrip("/") + "/1c_exchange")


def _exchange_job_status():
    import json
    from pathlib import Path
    try:
        return json.loads(Path('var/onec-sync/manual-job.json').read_text())
    except (OSError, ValueError):
        return {}


@router.get('/integration-1c/catalog-plan.csv')
async def catalog_plan_csv(admin: User = Depends(require())):
    import csv, io, json
    from pathlib import Path
    path = Path('var/onec-sync/latest-catalog-plan.json')
    if not path.is_file():
        raise HTTPException(404, 'Сначала выполните проверку обмена')
    report = json.loads(path.read_text())
    out = io.StringIO(newline=''); writer = csv.writer(out, delimiter=';')
    keys = ('sku', 'onec_id', 'name', 'status', 'cost', 'reference', 'opt', 'base', 'super_opt')
    writer.writerow(['Артикул', 'Ид 1С', 'Наименование', 'Источник', 'Закупка', 'Источник ОПТ', 'ОПТ', 'Розница', 'СуперОПТ'])
    for row in report['products']:
        cells = [str(row.get(k) or '') for k in keys]
        writer.writerow(["'" + v if v[:1] in ('=', '+', '-', '@') else v for v in cells])
    return Response('\ufeff' + out.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="parts-catalog-audit.csv"', 'Cache-Control': 'no-store'})


@router.post('/integration-1c/run')
async def integration_run(request: Request, admin: User = Depends(require())):
    import fcntl, json, subprocess, sys
    from pathlib import Path
    from secrets import compare_digest
    from datetime import datetime, timezone
    from app.config import settings
    form = await request.form()
    if not compare_digest(str(request.session.get('prices_lock_csrf') or ''), str(form.get('csrf') or '')) or not form.get('csrf'):
        raise HTTPException(403, 'Форма устарела. Обновите страницу.')
    if not (settings.ONEC_ODATA_URL and settings.ONEC_ODATA_LOGIN and settings.ONEC_ODATA_PASSWORD):
        return back('/admin/integration-1c', error='Не настроено подключение к 1С')
    mode = str(form.get('mode') or 'preview')
    if mode not in ('preview', 'apply'):
        raise HTTPException(400, 'Неизвестный режим')
    folder = Path('var/onec-sync'); folder.mkdir(parents=True, exist_ok=True)
    from run_onec_sync import save_private
    with (folder / 'manual-job.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return back('/admin/integration-1c', msg='Обмен уже выполняется')
        if mode == 'apply':
            # Explicit operator action also removes the old preview-only switch.
            (folder / 'preview_only').write_text('0')
        save_private(folder / 'manual-job.json', {'state': 'queued', 'started_at': datetime.now(timezone.utc).isoformat()})
        with (folder / 'manual-job.log').open('a') as log:
            subprocess.Popen([sys.executable, '-m', 'scripts.run_exchange_job'] + (['--preview'] if mode == 'preview' else []),
                             stdout=log, stderr=log, start_new_session=True)
    return back('/admin/integration-1c', msg='Задание запущено. Обновите страницу, чтобы увидеть результат.')


@router.post("/integration-1c/warehouses")
async def integration_1c_warehouses(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    form = await request.form()
    for city in (await db.execute(select(City).where(City.name == "Самара"))).scalars():
        value = (form.get(f"wh_{city.id}") or "").strip()
        city.onec_warehouse_id = value or None
    await db.commit()
    return back("/admin/integration-1c", msg="Сопоставление складов сохранено")


# ───────────────────────── Обращения (чат с покупателями) ─────────────────────────


@router.get("/chats", response_class=HTMLResponse)
async def admin_chats(request: Request, show: str = "open", db: AsyncSession = Depends(get_db),
                      admin: User = Depends(require())):
    query = select(ChatThread).options(joinedload(ChatThread.user), joinedload(ChatThread.manager))
    if show == "closed":
        query = query.where(ChatThread.status == ChatStatus.CLOSED)
    elif show == "mine":
        query = query.where(ChatThread.assigned_to == admin.id, ChatThread.status == ChatStatus.OPEN)
    else:
        show = "open"
        query = query.where(ChatThread.status == ChatStatus.OPEN)
    threads = (await db.execute(query.order_by(ChatThread.unread_staff.desc(), ChatThread.last_message_at.desc()).limit(200))).scalars().all()
    # Последнее сообщение каждого диалога — для превью в списке
    last = {}
    if threads:
        sub = (select(func.max(ChatMessage.id)).where(ChatMessage.thread_id.in_([t.id for t in threads]))
               .group_by(ChatMessage.thread_id))
        for m in (await db.execute(select(ChatMessage).where(ChatMessage.id.in_(sub)))).scalars():
            last[m.thread_id] = m
    counts = dict((await db.execute(select(ChatThread.status, func.count(ChatThread.id)).group_by(ChatThread.status))).all())
    return render(request, "_admin_chat_list.html" if request.query_params.get("partial") else "admin_chats.html",
                  admin, threads=threads, last=last, show=show, counts={k.name: v for k, v in counts.items()})


async def _thread_or_404(db: AsyncSession, thread_id: int) -> ChatThread:
    thread = (
        await db.execute(select(ChatThread).options(joinedload(ChatThread.user), joinedload(ChatThread.manager))
                         .where(ChatThread.id == thread_id))
    ).scalar_one_or_none()
    if not thread:
        raise HTTPException(status_code=404, detail="Обращение не найдено")
    return thread


@router.get("/chats/{thread_id}", response_class=HTMLResponse)
async def admin_chat(thread_id: int, request: Request, db: AsyncSession = Depends(get_db),
                     admin: User = Depends(require())):
    thread = await _thread_or_404(db, thread_id)
    cart_rows, orders = [], []
    if thread.user_id:
        cart_rows = (
            await db.execute(
                select(UserCart.quantity, MobaPrice)
                .join(Product, Product.id == UserCart.product_id)
                .join(MobaPrice, MobaPrice.sku == Product.sku)
                .where(UserCart.user_id == thread.user_id)
            )
        ).all()
        orders = (
            await db.execute(select(Order).where(Order.user_id == thread.user_id).order_by(Order.id.desc()).limit(5))
        ).scalars().all()
    return render(request, "admin_chat.html", admin, thread=thread, cart_rows=cart_rows, orders=orders,
                  quick_replies=chat.QUICK_REPLIES, OrderStatus=OrderStatus)


@router.get("/api/events")
async def admin_events(db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    """Что нового — для обновления админки без перезагрузки (опрос раз в несколько секунд)."""
    last_order = (await db.execute(select(Order.id, Order.customer_name, Order.total_amount)
                                   .order_by(Order.id.desc()).limit(1))).first()
    last_msg = (await db.execute(select(ChatMessage.id, ChatMessage.thread_id, ChatMessage.text)
                                 .where(ChatMessage.sender == "client").order_by(ChatMessage.id.desc()).limit(1))).first()
    return JSONResponse({
        "chats": await chat.unread_for_staff(db),
        "orders": (await db.execute(select(func.count(Order.id)).where(Order.status == OrderStatus.PENDING))).scalar_one(),
        "wholesale": (await db.execute(select(func.count(WholesaleApplication.id))
                                       .where(WholesaleApplication.status == ApplicationStatus.PENDING))).scalar_one(),
        "last_order": {"id": last_order[0], "name": last_order[1], "total": float(last_order[2])} if last_order else None,
        "last_msg": {"id": last_msg[0], "thread": last_msg[1], "text": last_msg[2][:120]} if last_msg else None,
    })


@router.get("/api/chats/unread")
async def admin_chats_unread(db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    return JSONResponse({"count": await chat.unread_for_staff(db)})


@router.get("/api/chats/{thread_id}/messages")
async def admin_chat_messages(thread_id: int, after: int = 0, db: AsyncSession = Depends(get_db),
                              admin: User = Depends(require())):
    thread = await _thread_or_404(db, thread_id)
    msgs, has_more = await chat.message_page(db, thread, after, reader='staff')
    names = {u.id: u.display_name for u in (await db.execute(
        select(User).where(User.id.in_({m.author_id for m in msgs if m.author_id})))).scalars()}
    await db.commit()
    return JSONResponse({"messages": [chat.serialize(m, names) for m in msgs], "status": thread.status.name,
                         "client_unread": thread.unread_client, "has_more": has_more})


@router.post("/api/chats/{thread_id}/send")
async def admin_chat_send(thread_id: int, request: Request, db: AsyncSession = Depends(get_db),
                          admin: User = Depends(require())):
    thread = await _thread_or_404(db, thread_id)
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return JSONResponse({"ok": False, "error": "Введите текст сообщения"}, status_code=400)
        msg = await chat.add_message(db, thread, "staff", str(data.get("text") or ""), author_id=admin.id)
    except (ValueError, chat.ChatError) as e:
        return JSONResponse({"ok": False, "error": str(e) or "Некорректный запрос"}, status_code=400)
    if thread.assigned_to is None:
        thread.assigned_to = admin.id  # кто ответил первым — тот и ведёт обращение
    if thread.status == ChatStatus.CLOSED:
        thread.status = ChatStatus.OPEN
    await db.commit()
    telegram.fire(telegram.notify_client_reply(thread.id, msg.text))
    return JSONResponse({"ok": True, "message": chat.serialize(msg, {admin.id: admin.display_name})})


@router.post("/chats/{thread_id}/status")
async def admin_chat_status(thread_id: int, status: str = Form(...), db: AsyncSession = Depends(get_db),
                            admin: User = Depends(require())):
    thread = await _thread_or_404(db, thread_id)
    if status not in ChatStatus.__members__:
        return back(f"/admin/chats/{thread_id}", error="Неизвестный статус")
    thread.status = ChatStatus[status]
    note = "Обращение закрыто. Если остались вопросы — просто напишите." if status == "CLOSED" else "Обращение снова открыто"
    await chat.add_message(db, thread, "system", note)
    await db.commit()
    return back("/admin/chats" if status == "CLOSED" else f"/admin/chats/{thread_id}",
                msg="Обращение закрыто" if status == "CLOSED" else "Обращение открыто")


@router.post("/chats/{thread_id}/assign")
async def admin_chat_assign(thread_id: int, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    thread = await _thread_or_404(db, thread_id)
    thread.assigned_to = admin.id
    await db.commit()
    return back(f"/admin/chats/{thread_id}", msg="Обращение назначено на вас")


# ───────────────────────── Экспорт ─────────────────────────

EXPORTS = {
    "orders": ("Заказы", analytics.export_orders_csv),
    "stock": ("Остатки склада", analytics.export_stock_csv),
    "movements": ("Движение товара (60 дней)", analytics.export_movements_csv),
    "analytics": ("Аналитика заказов: KPI, клиенты, ABC, прогноз", analytics.export_analytics_csv),
}


@router.get("/export", response_class=HTMLResponse)
async def export_page(request: Request, admin: User = Depends(require())):
    return render(request, "admin_export.html", admin, exports=EXPORTS)


@router.get("/export/{kind}.csv")
async def export_csv(kind: str, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    if kind not in EXPORTS:
        raise HTTPException(status_code=404, detail="Неизвестный тип выгрузки")
    content = await EXPORTS[kind][1](db)
    filename = f"{kind}_{datetime.now():%Y%m%d}.csv"
    return Response(
        content="﻿" + content,  # BOM — Excel корректно откроет UTF-8
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/export/csv")
async def export_csv_legacy(admin: User = Depends(require())):
    """Старая ссылка «Экспорт заказов»."""
    return RedirectResponse(url="/admin/export/orders.csv", status_code=303)


@router.get('/integration-1c/prices.csv')
async def export_onec_prices(manual_only: bool = False, db: AsyncSession = Depends(get_db),
                             admin: User = Depends(require())):
    import csv
    import io
    from app.services.onec_exchange import price_feed
    def _csv_cell(value):
        return "'" + value if value[:1] in ('=', '+', '-', '@') else value
    stream = io.StringIO(newline='')
    writer = csv.writer(stream, delimiter=';')
    writer.writerow(['Ид 1С', 'Артикул / штрихкод', 'Номенклатура', 'Розница', 'ОПТ', 'СуперОПТ'])
    for row in (await price_feed(db, locked_only=manual_only))['items']:
        writer.writerow([_csv_cell(row['id'] or ''), _csv_cell(row['sku']), _csv_cell(row['name']),
                         row['retail'], row['wholesale'], row['super_wholesale'] or ''])
    return Response('\ufeff' + stream.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': ('attachment; filename="parts-prices-1c-locked.csv"' if manual_only
                                                     else 'attachment; filename="parts-prices-1c.csv"'),
                             'Cache-Control': 'no-store'})


@router.get('/invoice-preview', response_class=HTMLResponse)
async def invoice_preview(request: Request, admin: User = Depends(require())):
    from types import SimpleNamespace
    from app.services.invoice import invoice_data, money
    goods = [('Аккумулятор для Apple iPad 3/4 - OR', '2000000000022', 1, 1440),
             ('Задняя крышка для Samsung A750F (A7 2018) (Чёрный)', '2000000032610', 2, 180),
             ('Спрей-охладитель Solins FREEZER (400 мл)', '2000000014333', 1, 420)]
    order = SimpleNamespace(id='ОБРАЗЕЦ', created_at=datetime.now(), customer_name='Покупатель (пример заполнения)',
                            customer_phone='', total_amount=2220, items=[SimpleNamespace(
                                product=SimpleNamespace(name=n, sku=sku), quantity=q, price_at_time=p) for n,sku,q,p in goods])
    data = invoice_data(order); data['demo'] = True; data['basis'] = 'Пример оформления'
    from app.services.invoice import order_barcode
    data['barcode'] = order_barcode(0)
    return templates.TemplateResponse(request=request, name='invoice.html', context={'invoice': data, 'money': money, 'delivery_note': False})


@router.get('/orders/{order_id:int}/invoice', response_class=HTMLResponse)
@router.get('/orders/{order_id:int}/payment-invoice', response_class=HTMLResponse)
@router.get('/orders/{order_id:int}/delivery-note', response_class=HTMLResponse)
async def print_invoice(order_id: int, request: Request, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require())):
    from app.config import settings
    from app.services.invoice import invoice_data, money, payment_details
    from app.shop_info import SHOP
    order = (await db.execute(select(Order).where(Order.id == order_id)
                             .options(selectinload(Order.items).selectinload(OrderItem.product)))).scalar_one_or_none()
    if not order:
        raise HTTPException(404, 'Заказ не найден')
    payment = None
    try:
        data = invoice_data(order)
        if request.url.path.endswith('/payment-invoice'):
            payment = payment_details(settings, SHOP)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return templates.TemplateResponse(request=request, name='invoice.html', context={
        'invoice':data, 'money':money, 'payment':payment},
        headers={'Cache-Control': 'no-store'})


# Manual per-tier price editor. Only administrators can access it.
@router.get("/prices", response_class=HTMLResponse)
async def admin_price_editor(request: Request, q: str = "", page: int = 1, db: AsyncSession = Depends(get_db),
                             admin: User = Depends(require())):
    from app.config import settings
    csrf = request.session.get("price_editor_csrf")
    if not csrf:
        csrf = token_urlsafe(24)
        request.session["price_editor_csrf"] = csrf
    q = q.strip()[:100]
    filters = []
    if q:
        term = '%' + q + '%'
        filters.append(or_(Product.sku.ilike(term), Product.name.ilike(term)))
    total = (await db.execute(select(func.count(Product.id)).where(*filters))).scalar_one()
    pages, page = _pages(total, page)
    query = (select(Product, MobaPrice).outerjoin(MobaPrice, MobaPrice.sku == Product.sku)
             .where(*filters).order_by(Product.id.desc()).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    rows = (await db.execute(query)).all()
    return render(request, 'admin_prices.html', admin, rows=rows, q=q, page=page,
                  pages=pages, total=total, csrf=csrf,
                  moba_auto_pricing=settings.MOBA_AUTO_PRICING_ENABLED, lock_csrf=_prices_lock_csrf(request))


@router.post("/prices/{product_id:int}")
async def admin_price_save(product_id: int, request: Request, db: AsyncSession = Depends(get_db),
                           admin: User = Depends(require())):
    from secrets import compare_digest
    form = await request.form()
    saved_token = request.session.get("price_editor_csrf")
    if not saved_token or not compare_digest(saved_token, str(form.get('csrf') or '')):
        raise HTTPException(403, 'Форма устарела. Откройте страницу заново.')
    from app.config import settings
    if settings.EXCEL_PRICES_WRITE_ENABLED and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False):
        return back('/admin/excel-prices', error='Включён подтверждённый Excel-поток. Измените цены через XLSX и проверку источников.')
    product = await db.get(Product, product_id, with_for_update=True)
    if product is None:
        raise HTTPException(404, 'Товар не найден')
    values = {}
    try:
        for field, label in (('base', 'Розница'), ('opt', 'ОПТ'), ('super_opt', 'СуперОПТ')):
            raw = str(form.get(field) or '').strip()
            value = _decimal(raw, label) if raw else None
            if value is not None and (value <= 0 or round_money(value) > Decimal('99999999.99')):
                raise ValueError(f'Поле «{label}»: введите цену больше нуля и не более 99 999 990 ₽')
            values[field] = round_money(value) if value is not None else None
    except (ValueError, InvalidOperation) as exc:
        return back('/admin/prices?q=' + quote(product.sku), error=str(exc))
    mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalar_one_or_none()
    from app.services.manual_price_edit import fingerprint, preview
    import time
    digest = fingerprint(product, mp)
    submitted = {k: str(v) if v is not None else '' for k, v in values.items()}
    locks = {tier: form.get('lock_' + tier) == '1' for tier in ('wholesale','retail')}
    submitted.update({'lock_' + k: '1' if v else '0' for k,v in locks.items()})
    if form.get('action') != 'apply':
        planned = preview(product, mp, values)
        request.session['manual_price_preview'] = dict(
            product_id=product_id, digest=digest, values=submitted, created_at=time.time())
        return render(request, 'admin_price_preview.html', admin, product=product,
                      planned=planned, mp=mp, values=submitted, csrf=saved_token)
    pending = request.session.get('manual_price_preview') or {}
    if (pending.get('product_id') != product_id or pending.get('digest') != digest
            or pending.get('values') != submitted
            or time.time() - pending.get('created_at', 0) > 600):
        return back('/admin/prices?q=' + quote(product.sku),
                    error='Предварительный просмотр устарел. Проверьте цены заново.')
    request.session.pop('manual_price_preview', None)
    from app.services.manual_price_edit import backup_before_edit
    backup_before_edit(product, mp, values)
    if mp is None:
        mp = MobaPrice(sku=product.sku, name=product.name, price=0, price_source='unknown')
        db.add(mp)
    from app.services.manual_price_edit import apply_values, persist_fallback
    apply_values(product, mp, values)
    product.wholesale_locked = locks['wholesale']
    product.retail_locked = locks['retail']
    if getattr(mp, 'sp_source', None):
        mp.sp_wholesale = values['opt']
        mp.sp_retail = values['base']
    await persist_fallback(db, product, values['opt'])
    try:
        from app.services.price_publication import verified_publication
        async with verified_publication(db, [product.sku], purchase_skus=set()):
            await db.commit()
    except Exception:
        await db.rollback()
        logging.getLogger(__name__).exception('Manual price publication failed')
        return back('/admin/prices', error='Исход публикации требует сверки 1С и сайта. Проверьте журнал обмена.')
    catalog_tree.invalidate()
    from app.config import settings
    message = ('Цены проверены в 1С и сохранены на сайте' if settings.ONEC_SOURCE_ONLY
               else 'Цены сохранены только на сайте. Синхронизация с 1С не включена.')
    return back('/admin/prices?q=' + quote(product.sku), msg=message)

# === MANUAL BULK PRICES 2026-11-08 ===
# Administrator-only signed CSV preview/import for manual price overrides.
import base64 as _mb_base64
import csv as _mb_csv
import hashlib as _mb_hashlib
import hmac as _mb_hmac
import io as _mb_io
import json as _mb_json
import os as _mb_os
import secrets as _mb_secrets
from pathlib import Path as _mb_Path
from decimal import ROUND_CEILING as _mb_CEIL
from datetime import datetime as _mb_datetime, timezone as _mb_timezone
from app.config import SECRET_KEY as _mb_SECRET


def _mb_rounded(value):
    return round_money(value)


def _mb_parse(raw):
    if len(raw) > 2_000_000:
        raise ValueError('Файл слишком большой (максимум 2 МБ).')
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('Сохраните CSV в UTF-8.') from exc
    reader = _mb_csv.DictReader(_mb_io.StringIO(text), delimiter=';')
    if reader.fieldnames and 'Артикул' in reader.fieldnames and 'Утверждённый ОПТ' in reader.fieldnames:
        entries, seen = [], set()
        for lineno, row in enumerate(reader, 2):
            raw_opt = str(row.get('Утверждённый ОПТ') or '').strip()
            if not raw_opt:
                continue
            sku = str(row.get('Артикул') or '').strip()
            if not sku or sku in seen:
                raise ValueError(f'Строка {lineno}: пустой или повторяющийся артикул')
            seen.add(sku)
            opt = _decimal(raw_opt, 'Утверждённый ОПТ', allow_empty=False)
            if opt <= 0 or opt > 99999999 or opt != round_money(opt):
                raise ValueError(f'Строка {lineno}: ОПТ должен быть положительным целым числом')
            raw_cost = str(row.get('Закупка, ₽') or '').strip()
            cost = _decimal(raw_cost, 'Закупка', allow_empty=False) if raw_cost else None
            if cost is not None and (cost <= 0 or cost > 99999999 or cost != cost.quantize(Decimal('.01'))):
                raise ValueError(f'Строка {lineno}: закупка должна быть положительным числом с точностью до копеек')
            entries.append(dict(sku=sku, name='', opt=opt, purchase=cost,
                                purchase_supplied=cost is not None, approved_opt=True,
                                retail=None, superopt=None, warning=False))
            mode = str(row.get('Режим цены') or 'manual').strip().lower()
            if mode not in ('manual', 'moba'):
                raise ValueError(f'Строка {lineno}: неизвестный режим цены')
            entries[-1]['mode'] = mode
            if mode == 'moba':
                if cost is not None:
                    raise ValueError('Импорт Moba меняет только продажные цены. Закупку проверяет обмен 1С.')
                entries[-1].update(moba_sku=str(row.get('Moba артикул') or '').strip(),
                                   moba_name=str(row.get('Moba наименование') or '').strip(),
                                   moba_url=str(row.get('Moba URL') or '').strip(),
                                   moba_at=str(row.get('Moba проверено UTC') or '').strip())
        if not entries or len(entries) > 2000:
            raise ValueError('Заполните утверждённый ОПТ для 1–2000 товаров')
        return entries
    if reader.fieldnames and 'Артикул' in reader.fieldnames and 'Новый ОПТ' in reader.fieldnames:
        entries, seen = [], set()
        for lineno, row in enumerate(reader, 2):
            raw_opt = str(row.get('Новый ОПТ') or '').strip()
            if not raw_opt:
                continue
            sku = str(row.get('Артикул') or '').strip()
            if not sku or sku in seen:
                raise ValueError(f'Строка {lineno}: пустой или повторяющийся артикул')
            seen.add(sku)
            opt = _decimal(raw_opt, 'Новый ОПТ', allow_empty=False)
            if opt <= 0 or opt != round_money(opt):
                raise ValueError(f'Строка {lineno}: ОПТ должен быть положительным целым числом')
            entries.append(dict(sku=sku, name='', opt=opt, purchase=None, retail=None, superopt=None, warning=False))
        if not entries or len(entries) > 2000:
            raise ValueError('Заполните «Новый ОПТ» для 1–2000 товаров')
        return entries
    required = ('Артикул', 'Наименование', 'Закупочная цена', 'ОПТ', 'Розница', 'СуперОПТ', 'Замок на сайте')
    if not reader.fieldnames or not all(h in reader.fieldnames for h in required):
        raise ValueError('Нужен CSV с колонками: ' + ', '.join(required))
    entries, seen = [], set()
    for lineno, row in enumerate(reader, start=2):
        sku = str(row.get('Артикул') or '').strip()
        if not sku: continue
        if sku in seen: raise ValueError(f'Строка {lineno}: повтор артикула {sku}.')
        seen.add(sku)
        values = []
        for key in ('Закупочная цена', 'ОПТ', 'Розница', 'СуперОПТ'):
            try:
                val = Decimal(str(row.get(key, '')).replace(',', '.').strip())
            except (InvalidOperation, ValueError):
                raise ValueError(f'Строка {lineno}: неверное число в «{key}».')
            if not val.is_finite() or val <= 0 or val > 99999999:
                raise ValueError(f'Строка {lineno}: цена «{key}» недопустима.')
            values.append(val)
        purchase, opt, retail, superopt = values
        if any(v != _mb_rounded(v) for v in (opt, retail, superopt)):
            raise ValueError(f'Строка {lineno}: продажные цены должны быть в целых рублях.')
        if superopt < (purchase * Decimal('1.15')).to_integral_value(rounding=_mb_CEIL):
            raise ValueError(f'Строка {lineno}: СуперОПТ ниже закупки + 15%.')
        if str(row.get('Замок на сайте') or '').strip().upper() != 'ЗАКРЫТЬ':
            raise ValueError(f'Строка {lineno}: в колонке «Замок на сайте» должно быть «ЗАКРЫТЬ».')
        entries.append({'sku': sku, 'name': str(row.get('Наименование') or '')[:200],
                        'purchase': purchase, 'opt': opt, 'retail': retail,
                        'purchase_supplied': True, 'superopt': superopt, 'warning': superopt > opt})
        if len(entries) > 2000: raise ValueError('За один раз максимум 2000 товаров.')
    if not entries: raise ValueError('В файле нет товаров.')
    return entries


def _mb_sign(raw, csrf):
    return _mb_hmac.new(str(_mb_SECRET).encode(), csrf.encode() + b'|' + raw, _mb_hashlib.sha256).hexdigest()


def _mb_validate_products(entries, products, *, allow_locked_breaking=False, allow_locked_manual=False):
    """Validate against stored product identity, never the CSV-supplied name."""
    for entry in entries:
        product = products[entry['sku']]
        cost = entry.get('purchase') or getattr(product, 'purchase_price', None)
        name = getattr(product, 'name', '') or ''
        is_breaking = bool(re.search(r'\b(?:breaking|breking)\b', name, re.I))
        approved_opt = bool(entry.get('approved_opt'))
        if product.prices_locked and not (entry.get('mode') == 'moba' or (approved_opt and allow_locked_manual)
                                         or (allow_locked_breaking and is_breaking and entry.get('purchase'))):
            raise ValueError(f"Цены товара {entry['sku']} защищены. Снимите замок вручную после проверки.")
        if approved_opt or entry.get('mode') == 'moba':
            # Explicit owner-approved OPT takes precedence over parsing and brand rules.
            calculated = reference_prices(entry['opt'], purchase_price=cost)
        elif is_breaking and entry.get('purchase'):
            from types import SimpleNamespace
            from app.services.pricing import breaking_prices
            calculated = breaking_prices(SimpleNamespace(name=name, purchase_price=cost))
            if entry['opt'] != calculated['opt'] or entry['retail'] != calculated['base']:
                raise ValueError(f"Товар {entry['sku']}: Breaking — ОПТ закупка + 30%, розница закупка + 100%, округление вверх до 10 ₽.")
        else:
            calculated = reference_prices(entry['opt'], purchase_price=cost)
        entry.update(purchase=cost, retail=calculated['base'], superopt=calculated['super_opt'],
                     warning=bool(calculated['super_opt'] and calculated['super_opt'] > entry['opt']),
                     margin_conflict=bool(cost and entry['opt'] < Decimal(str(cost)) * Decimal('1.10')))
        # This is an explicit manual override. Preserve its values instead of
        # silently applying an old brand-specific formula.


async def _mb_validate_supplier(entries, products, db):
    from app.config import settings
    from app.models import ProductPriceEvidence
    from app.services.price_center import load_supplier, article_index, exact_supplier_price, prefer_moba_for_manual
    from app.services.price_policy import load_policies, checked_binding
    policies = load_policies()
    proofs = list((await db.execute(select(ProductPriceEvidence))).scalars())
    for proof in proofs:
        policies[proof.sku] = {**policies.get(proof.sku, {}), **proof.evidence, 'moba_sku':proof.moba_sku}
    selected = [e for e in entries if e.get('mode') == 'moba']
    if not selected and not any(policies.get(e['sku'], {}).get('moba_sku') for e in entries):
        return
    try:
        snapshot = await asyncio.to_thread(load_supplier, settings.MOBA_SNAPSHOT_PATH)
    except ValueError:
        if selected:
            raise
        return
    for entry in entries:
        if entry.get('mode') == 'moba':
            continue
        policy = policies.get(entry['sku'])
        if policy:
            checked_binding(products[entry['sku']], policy)
        promoted = prefer_moba_for_manual(dict(mode='Ручная', manual_opt=entry['opt']), policy, snapshot)
        if promoted['mode'] == 'Moba':
            entry['fallback_manual'] = entry['opt']
            entry.update(mode='moba', opt=Decimal(str(promoted['moba_opt'])), purchase_supplied=False)
            entry.update({k:promoted[k] for k in ('moba_sku','moba_name','moba_url','moba_at')})
    selected = [e for e in entries if e.get('mode') == 'moba']
    index = article_index(snapshot)
    owners = {e.moba_sku: e.sku for e in proofs if e.moba_sku}
    for sku, policy in policies.items():
        if policy.get('moba_sku'):
            if policy['moba_sku'] in owners and owners[policy['moba_sku']] != sku:
                raise ValueError('Коллизия подтверждённого артикула Moba')
            owners[policy['moba_sku']] = sku
    for entry in selected:
        if policies.get(entry['sku']):
            checked_binding(products[entry['sku']], policies[entry['sku']])
        if policies.get(entry['sku'], {}).get('identity_review'):
            raise ValueError('Связка имеет конфликт модели/качества, требуется повторная сверка')
        from app.services.price_matching import identity_conflicts
        if identity_conflicts(products[entry['sku']].name, entry['moba_name']):
            raise ValueError('Конфликт модели/качества товара и карточки Moba')
        value = exact_supplier_price(entry, index)
        if value != entry['opt'] or entry['moba_at'] != snapshot['fetched_at']:
            raise ValueError('Цена/время CSV отличаются от свежего снимка Moba')
        owner = owners.get(entry['moba_sku'])
        if owner and owner != entry['sku']:
            raise ValueError('Артикул Moba уже связан с другим SKU')
        owners[entry['moba_sku']] = entry['sku']
        # Bind the imported proof to the current stable 1C identity.
        entry['onec_id'] = products[entry['sku']].onec_id
        if not entry['onec_id']:
            raise ValueError('Нужен GUID 1С для подтверждённой связи Moba')


async def _mb_refresh_costs(entries, products):
    from app.config import settings
    if not settings.ONEC_SOURCE_ONLY:
        return
    selected = [e for e in entries if not e.get('purchase_supplied')]
    if not selected:
        return
    for entry in selected:
        entry['onec_id'] = products[entry['sku']].onec_id
    from app.services.excel_price_publication import read_source, catalogue_export_costs
    from app.services.onec_odata import OneCClient
    def read_costs():
        client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
        try:
            source = read_source(client, settings.ONEC_PRICE_TYPE_PURCHASE)
            active = {r['Ref_Key'] for r in source['catalog'] if r.get('DeletionMark') is False}
            if any(e['onec_id'] not in active for e in selected):
                raise ValueError('Товар не подтверждён в действующей номенклатуре 1С')
            return catalogue_export_costs(source)[0]
        finally:
            client.close()
    costs = await asyncio.to_thread(read_costs)
    for entry in selected:
        cost = costs.get(entry['onec_id'], {}).get('cost')
        values = reference_prices(entry['opt'], purchase_price=cost)
        entry.update(purchase=cost, retail=values['base'], superopt=values['super_opt'],
                     warning=bool(values['super_opt'] and values['super_opt'] > entry['opt']),
                     margin_conflict=bool(cost and entry['opt'] < cost * Decimal('1.10')))


def _mb_state_digest(entries, products, mps):
    product_fields = ('purchase_price', 'price_base', 'price_card', 'price_opt', 'price_super_opt', 'prices_locked')
    moba_fields = ('price', 'price_source', 'override_base', 'override_opt', 'override_super_opt',
                   'our_base', 'our_card', 'our_opt', 'our_super_opt')
    state = []
    for entry in sorted(entries, key=lambda row: row['sku']):
        sku = entry['sku']
        mp = mps.get(sku)
        state.append([sku, [str(getattr(products[sku], field)) for field in product_fields],
                      [str(getattr(mp, field)) for field in moba_fields] if mp else None,
                      [str(entry.get(k)) for k in ('purchase','opt','retail','superopt','moba_sku','moba_at')]])
    return _mb_hashlib.sha256(_mb_json.dumps(state, ensure_ascii=False).encode('utf-8')).hexdigest()


@router.get('/manual-bulk-prices', response_class=HTMLResponse)
async def manual_bulk_prices_page(request: Request, admin: User = Depends(require())):
    token = _mb_secrets.token_urlsafe(30)
    request.session['manual_bulk_csrf'] = token
    return render(request, 'admin_manual_bulk_prices.html', admin, token=token,
                  preview=None, error=None, success=None, filename='', encoded='', signature='')


@router.post('/manual-bulk-prices', response_class=HTMLResponse)
async def manual_bulk_prices_action(request: Request, db: AsyncSession = Depends(get_db),
                                    admin: User = Depends(require())):
    form = await request.form()
    token = str(form.get('token') or '')
    saved_token = str(request.session.get('manual_bulk_csrf') or '')
    if not token or not _mb_hmac.compare_digest(token, saved_token):
        raise HTTPException(status_code=403, detail='Откройте страницу импорта заново.')
    from app.config import settings
    if settings.EXCEL_PRICES_WRITE_ENABLED and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False):
        return back('/admin/excel-prices', error='Включён подтверждённый Excel-поток. Загрузите XLSX с источниками и сопоставлением Moba.')
    action = str(form.get('action') or 'preview')
    encoded = ''
    signature = ''
    try:
        if action == 'preview':
            upload = form.get('file')
            if upload is None or not hasattr(upload, 'read'):
                raise ValueError('Выберите CSV-файл.')
            if not str(getattr(upload, 'filename', '')).lower().endswith('.csv'):
                raise ValueError('Нужен CSV, а не Excel. Выберите подготовленный CSV.')
            raw = await upload.read(2_000_001)
            encoded = _mb_base64.b64encode(raw).decode('ascii')
            signature = _mb_sign(raw, token)
            allow_locked_breaking = form.get('allow_locked_breaking') == '1'
            request.session['manual_bulk_allow_locked_breaking'] = allow_locked_breaking
            allow_locked_manual = form.get('allow_locked_manual') == '1'
            request.session['manual_bulk_allow_locked_manual'] = allow_locked_manual
        elif action == 'apply':
            allow_locked_breaking = request.session.get('manual_bulk_allow_locked_breaking') is True
            allow_locked_manual = request.session.get('manual_bulk_allow_locked_manual') is True
            signature = str(form.get('signature') or '')
            staged_dir = _mb_Path(_mb_os.environ.get('DATA_DIR') or '/app/data')
            staged_path = staged_dir / (
                'manual_bulk_stage_' +
                _mb_hashlib.sha256(token.encode()).hexdigest() +
                '.csv'
            )
            if not staged_path.is_file():
                raise ValueError('Файл предпросмотра не найден. Загрузите CSV заново.')
            raw = staged_path.read_bytes()
            if not _mb_hmac.compare_digest(_mb_sign(raw, token), signature):
                raise ValueError('Данные устарели или изменены. Повторите проверку файла.')
        else:
            raise ValueError('Неизвестное действие.')
        entries = _mb_parse(raw)
        skus = [p['sku'] for p in entries]
        q = select(Product).where(Product.sku.in_(skus))
        if action == 'apply': q = q.with_for_update()
        products = {p.sku: p for p in (await db.execute(q)).scalars().all()}
        missing = [sku for sku in skus if sku not in products]
        if missing:
            raise ValueError(f'Найдено {len(products)} из {len(entries)}. Нет в базе: ' + ', '.join(missing[:16]))
        if not hasattr(Product, 'prices_locked'):
            raise ValueError('Замки ещё не установлены в модели/базе. Сначала установите патч замочков.')
        await _mb_validate_supplier(entries, products, db)
        _mb_validate_products(entries, products, allow_locked_breaking=allow_locked_breaking,
                              allow_locked_manual=allow_locked_manual)
        await _mb_refresh_costs(entries, products)
        mp_query = select(MobaPrice).where(MobaPrice.sku.in_(skus))
        if action == 'apply':
            mp_query = mp_query.with_for_update()
        mps = {mp.sku: mp for mp in (await db.execute(mp_query)).scalars().all()}
        from app.services.pricing import existing_super_opt
        for entry in entries:
            private_super = existing_super_opt(products[entry['sku']], mps.get(entry['sku']))
            if private_super is not None:
                entry['superopt'] = private_super
            entry['warning'] = False  # Private SuperOPT does not constrain ordinary OPT.
        current_state = _mb_state_digest(entries, products, mps)
        preview = [{'sku': e['sku'], 'name': products[e['sku']].name,
                    'old': products[e['sku']].price_opt,
                    'new': e['opt'], 'purchase': e['purchase'],
                    'old_purchase': products[e['sku']].purchase_price,
                    'old_retail': products[e['sku']].price_base,
                    'retail': e['retail'], 'superopt': e['superopt'],
                    'locked': products[e['sku']].prices_locked,
                    'mode': e.get('mode', 'manual'), 'target_locked': e.get('mode') != 'moba',
                    'margin_conflict':e['margin_conflict'], 'warning': e['warning']} for e in entries]
        if action == 'preview':
            request.session['manual_bulk_state'] = current_state
            staged_dir = _mb_Path(_mb_os.environ.get('DATA_DIR') or '/app/data')
            staged_dir.mkdir(parents=True, exist_ok=True)
            staged_path = staged_dir / (
                'manual_bulk_stage_' +
                _mb_hashlib.sha256(token.encode()).hexdigest() +
                '.csv'
            )
            fd = _mb_os.open(
                str(staged_path),
                _mb_os.O_WRONLY | _mb_os.O_CREAT | _mb_os.O_TRUNC,
                0o600
            )
            with _mb_os.fdopen(fd, 'wb') as out:
                out.write(raw)

            return render(request, 'admin_manual_bulk_prices.html', admin, token=token,
                          preview=preview, error=None, success=None,
                          filename=str(getattr(upload, 'filename', '')),
                          encoded=encoded, signature=signature)
        preview_state = str(request.session.get('manual_bulk_state') or '')
        if not preview_state or not _mb_hmac.compare_digest(preview_state, current_state):
            raise ValueError('Цены или замки изменились после проверки. Загрузите файл и проверьте заново.')
        # Create a persistent, private snapshot *before* changing any values.
        backup_rows = []
        fields_product = ('purchase_price', 'price_base', 'price_card', 'price_opt', 'price_super_opt', 'price_moba', 'prices_locked')
        fields_moba = ('price', 'price_source', 'moba_article', 'discount_price', 'link', 'url', 'parsed_at',
                       'override_base', 'override_opt', 'override_super_opt',
                       'our_base', 'our_card', 'our_opt', 'our_super_opt')
        for e in entries:
            p, mp = products[e['sku']], mps.get(e['sku'])
            backup_rows.append({'sku': e['sku'], 'product': {k: str(getattr(p,k)) if getattr(p,k) is not None else None for k in fields_product},
                                'moba': {k: str(getattr(mp,k)) if getattr(mp,k) is not None else None for k in fields_moba} if mp else None})
        data_dir = _mb_Path(_mb_os.environ.get('DATA_DIR') or '/app/data')
        data_dir.mkdir(parents=True, exist_ok=True)
        backup_path = data_dir / ('manual_prices_' + _mb_datetime.now(_mb_timezone.utc).strftime('%Y%m%d_%H%M%S_%f') + '.json')
        # O_EXCL prevents overwriting existing backup. Never expose this folder publicly.
        fd = _mb_os.open(str(backup_path), _mb_os.O_WRONLY | _mb_os.O_CREAT | _mb_os.O_EXCL, 0o600)
        with _mb_os.fdopen(fd, 'w', encoding='utf-8') as out:
            _mb_json.dump(backup_rows, out, ensure_ascii=False, indent=2)
            out.flush()
            _mb_os.fsync(out.fileno())
        for e in entries:
            p = products[e['sku']]
            mp = mps.get(e['sku'])
            p.purchase_price = e['purchase']
            p.price_opt = e['opt']
            p.price_base = p.price_card = e['retail']
            p.price_super_opt = e['superopt']
            is_moba = e.get('mode') == 'moba'
            p.prices_locked = not is_moba
            if mp is None:
                mp = MobaPrice(sku=p.sku, name=p.name, price=0, price_source='manual')
                db.add(mp)
            mp.price_source = 'moba' if is_moba else 'manual'
            mp.our_opt = e['opt']
            mp.our_base = mp.our_card = e['retail']
            mp.our_super_opt = e['superopt']
            if is_moba:
                from app.models import ProductPriceEvidence
                from app.services.price_policy import load_policies
                saved = await db.get(ProductPriceEvidence, p.sku)
                old = dict(saved.evidence or {}) if saved else {}
                fallback = (dict(opt=str(e['fallback_manual']), source='manual') if e.get('fallback_manual')
                            else old.get('fallback') or load_policies().get(p.sku, {}).get('fallback'))
                if not fallback and mp.override_opt:
                    fallback = dict(opt=str(mp.override_opt), source='manual')
                if saved is None:
                    saved = ProductPriceEvidence(sku=p.sku)
                    db.add(saved)
                saved.barcode, saved.moba_sku = p.barcode or None, e['moba_sku']
                saved.pricing_mode, saved.batch_id = 'moba', backup_path.stem
                saved.evidence = {**{k: e[k] for k in ('sku','onec_id','moba_sku','moba_name','moba_url','moba_at')}, 'fallback': fallback}
                mp.price = mp.discount_price = p.price_moba = e['opt']
                mp.moba_article = e['moba_sku']
                mp.link = mp.url = e['moba_url']
                mp.parsed_at = _mb_datetime.fromisoformat(e['moba_at'].replace('Z', '+00:00'))
            else:
                mp.override_opt, mp.override_base, mp.override_super_opt = e['opt'], e['retail'], e['superopt']
                from app.services.manual_price_edit import persist_fallback
                await persist_fallback(db, p, e['opt'])
        from app.services.price_publication import verified_publication
        purchase_skus = {e['sku'] for e in entries if e.get('purchase_supplied') and e.get('mode') != 'moba'}
        async with verified_publication(db, skus, require_purchase=allow_locked_breaking,
                                        purchase_skus=purchase_skus,
                                        expected_costs={e['sku']:e['purchase'] for e in entries if not e.get('purchase_supplied')}):
            await db.commit()
        request.session.pop('manual_bulk_state', None)
        request.session.pop('manual_bulk_allow_locked_breaking', None)
        request.session.pop('manual_bulk_allow_locked_manual', None)
        catalog_tree.invalidate()
        return render(request, 'admin_manual_bulk_prices.html', admin, token=token,
                      preview=None, error=None,
                      success=f'Цены проверены и сохранены для {len(entries)} товаров. Moba-режим без ручного замка: {sum(e.get("mode") == "moba" for e in entries)}. Резервная копия: {backup_path.name}',
                      filename='', encoded='', signature='')
    except Exception as exc:
        await db.rollback()
        await db.refresh(admin)
        if isinstance(exc, (ValueError, TypeError)):
            message = str(exc)
        else:
            logging.getLogger(__name__).exception('Bulk manual price import failed')
            message = 'Ошибка публикации. Исход записи 1С требует сверки. Цены сайта не подтверждены.'
        return render(request, 'admin_manual_bulk_prices.html', admin, token=token,
                      preview=None, error=message, success=None, filename='', encoded='', signature='')
# === END MANUAL BULK PRICES ===


@router.get('/bulk-prices-template.csv')
async def bulk_prices_template(db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    import csv, io
    out = io.StringIO(newline=''); writer = csv.writer(out, delimiter=';')
    writer.writerow(['Артикул', 'Наименование', 'Текущий ОПТ', 'Новый ОПТ'])
    for p in (await db.execute(select(Product).where(Product.is_active == 1).order_by(Product.id))).scalars():
        safe_name = "'" + p.name if p.name[:1] in ('=', '+', '-', '@') else p.name
        writer.writerow([p.sku, safe_name, p.price_opt if p.price_opt is not None else '', ''])
    return Response('\ufeff' + out.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="parts-bulk-opt.csv"', 'Cache-Control': 'no-store'})


@router.get('/print-materials')
async def print_materials(request: Request, admin: User = Depends(require())):
    return render(request, 'admin_print_materials.html', admin)


@router.get('/print-materials/{filename}')
async def print_asset(filename: str, admin: User = Depends(require())):
    from pathlib import Path
    from fastapi.responses import FileResponse
    formats = {'SamaraParts_A5.pdf': 'application/pdf', 'SamaraParts_A5.png': 'image/png'}
    if filename not in formats:
        raise HTTPException(404)
    path = Path(__file__).resolve().parents[2] / 'deploy' / 'print-materials' / filename
    return FileResponse(path, media_type=formats[filename], filename=filename,
                        headers={'Cache-Control': 'private, no-store'})


@router.api_route('/service-original', methods=['GET', 'POST'])
async def supplier_offers(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.models.product import BarcodeEvent, SupplierEvent
    from app.services import sp_offers
    import httpx
    context = dict(changes=[], digest='', delivery='3–4 дня', csrf=_prices_lock_csrf(request))
    if request.method == 'POST':
        form = await request.form()
        if not compare_digest(str(form.get('csrf', '')).encode(), context['csrf'].encode()):
            raise HTTPException(403)
        delivery = str(form.get('delivery') or '3–4 дня').strip()
        if not re.fullmatch(r'[1-9]\d?(?:[–-][1-9]\d?)? (?:день|дня|дней)', delivery):
            raise HTTPException(422, 'Проверьте срок поставки')
        confirming = form.get('action') == 'apply'
        try:
            data = await sp_offers.fetch_feed()
            changes, digest = await sp_offers.prepare(db, data, delivery=delivery, lock=confirming)
            if confirming:
                if not compare_digest(str(form.get('digest', '')).encode(), digest.encode()):
                    raise HTTPException(409, 'Данные изменились. Повторите предпросмотр')
                await sp_offers.apply(db, changes)
                await db.commit()
                return back('/admin/service-original', msg='Обновление SP завершено')
            context.update(changes=changes, digest=digest, delivery=delivery)
        except (httpx.HTTPError, ValueError) as error:
            raise HTTPException(422, 'Не удалось подтвердить прайс Sota. Обновление отменено') from error
    context['events'] = (await db.execute(select(SupplierEvent).order_by(SupplierEvent.id.desc()).limit(100))).scalars()
    context['barcode_events'] = (await db.execute(select(BarcodeEvent).order_by(BarcodeEvent.id.desc()).limit(100))).scalars()
    return render(request, 'admin_sp_offers.html', admin, **context)


@router.post('/service-original/availability')
async def supplier_availability(request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require())):
    from app.models.product import SupplierEvent
    form = await request.form()
    if not compare_digest(str(form.get('csrf', '')).encode(), _prices_lock_csrf(request).encode()):
        raise HTTPException(403)
    action = form.get('action')
    if action not in ('pause', 'resume'):
        raise HTTPException(422)
    listing = (await db.execute(select(MobaPrice).where(MobaPrice.sku == form.get('sku'),
                                MobaPrice.sp_source.isnot(None)).with_for_update())).scalar_one_or_none()
    if listing is None:
        raise HTTPException(404)
    pause = action == 'pause'
    if listing.sp_preorder_paused != pause:
        listing.sp_preorder_paused = pause
        if pause:
            listing.sp_delivery = None
        status = 'Предзаказ приостановлен' if pause else 'Разрешён предзаказ при следующем обновлении прайса'
        db.add(SupplierEvent(sku=listing.sku, detail={'status': status, 'admin': admin.id}))
        await db.commit()
    return back('/admin/service-original', msg='Настройка предзаказа сохранена')


@router.post('/competitive-prices/run')
async def competitive_prices_run(request: Request, admin: User = Depends(require())):
    import subprocess
    import sys
    form = await request.form()
    if not compare_digest(str(form.get('csrf', '')).encode(), _prices_lock_csrf(request).encode()):
        raise HTTPException(403)
    subprocess.Popen([sys.executable, '-m', 'scripts.run_competitive_prices', '--apply', '--force'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return back('/admin/prices', msg='Обновление конкурентных цен запущено')


@router.post('/prices/{product_id:int}/tier-lock')
async def competitive_tier_lock(product_id: int, request: Request, db: AsyncSession = Depends(get_db),
                                admin: User = Depends(require())):
    from app.services.competitive_pricing import locked
    form = await request.form()
    if not compare_digest(str(form.get('csrf', '')).encode(), _prices_lock_csrf(request).encode()):
        raise HTTPException(403)
    if form.get('tier') not in ('retail','wholesale'):
        raise HTTPException(422)
    product = await db.get(Product, product_id, with_for_update=True)
    if product is None:
        raise HTTPException(404)
    tier = form['tier']
    # Explicit desired state makes retries idempotent.
    value = form.get('locked') == '1'
    setattr(product, tier + '_locked', value)
    await db.commit()
    return back('/admin/prices?q=' + quote(product.sku), msg='Блокировка сохранена')


@router.get('/competitive-prices/losses.csv')
async def competitive_price_losses(admin: User = Depends(require())):
    import csv
    import io
    import json
    from pathlib import Path
    path=Path('var/competitive-prices/latest.json')
    rows=json.loads(path.read_text()).get('losses',[]) if path.exists() else []
    out=io.StringIO()
    writer=csv.writer(out,delimiter=';')
    writer.writerow(['Наименование','Артикул','Себестоимость','Текущая оптовая цена','Цена конкурента','Целевой ОПТ','Убыток при целевой цене'])
    for row in rows:
        # Avoid spreadsheet formula interpretation of imported supplier names.
        text=str(row['name'])
        if text.startswith(('=','+','-','@')):text="'"+text
        writer.writerow([text,row['sku'],row['cost'],row['current'],row['market'],row.get('target',row['market']),row['loss']])
    return Response(out.getvalue().encode('utf-8-sig'),media_type='text/csv',
                    headers={'Content-Disposition':'attachment; filename=parts-losses.csv','Cache-Control':'no-store'})
