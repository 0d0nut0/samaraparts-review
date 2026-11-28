from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.templating import templates
from app.services import cart

router = APIRouter(prefix="/cart", tags=["cart"])



@router.get("/count")
async def cart_count(request: Request, db: AsyncSession = Depends(get_db)):
    """Возвращает текущее количество товаров в корзине (используется для обновления бейджика в шапке)"""
    count = await cart.get_cart_count_async(request, db)
    return {"count": count}


@router.post("/add")
async def cart_add(
    request: Request,
    sku: str = Form(...),
    qty: int = Form(1),
    db: AsyncSession = Depends(get_db)
):
    """Добавляет товар в корзину (по умолчанию 1 шт.) и возвращает новое количество"""
    if qty < 1:
        return JSONResponse({"ok": False, "error": "Количество должно быть не меньше 1"}, status_code=400)
    new_qty = await cart.add_to_cart(request, sku, qty, db)
    if not new_qty:
        return JSONResponse({"ok": False, "error": "Товар не найден"}, status_code=404)
    count = await cart.get_cart_count_async(request, db)
    return JSONResponse({"ok": True, "count": count})


@router.post("/set")
async def cart_set(
    request: Request,
    sku: str = Form(...),
    qty: int = Form(...),
    target_qty: int | None = Form(None),
    db: AsyncSession = Depends(get_db)
):
    """Устанавливает точное количество товара в корзине"""
    qty = qty if target_qty is None else target_qty
    if not await cart.set_quantity(request, sku, qty, db) and qty > 0:
        if request.headers.get("HX-Request") == "true":
            return HTMLResponse(status_code=409)
    return await _cart_updated(request, db)


@router.post("/remove")
async def cart_remove(
    request: Request,
    sku: str = Form(...),
    db: AsyncSession = Depends(get_db)
):
    """Полностью удаляет конкретную позицию из корзины"""
    await cart.remove_from_cart(request, sku, db)
    return await _cart_updated(request, db)


@router.post("/clear")
async def cart_clear(
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """Очищает всю корзину для текущего пользователя/сессии"""
    await cart.clear_cart_async(request, db)
    return await _cart_updated(request, db)


async def _cart_updated(request: Request, db: AsyncSession):
    if request.headers.get("HX-Request") != "true":
        return RedirectResponse("/cart", status_code=303)
    response = await _render_cart(request, db, "_cart_contents.html")
    response.headers["HX-Trigger"] = "cartUpdated"
    return response


@router.get("", response_class=HTMLResponse)
async def cart_page(request: Request, db: AsyncSession = Depends(get_db)):
    return await _render_cart(request, db, "cart.html")


async def _render_cart(request: Request, db: AsyncSession, template: str):
    items = await cart.get_cart_items(request, db)
    return templates.TemplateResponse(
        request=request,
        name=template,
        context={
            "items": items,
            "error": request.query_params.get("error"),
            **cart.cart_totals(items),
        },
    )
