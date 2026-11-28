"""Admin-only purchase-cost correction. Does not touch stock, orders or selling prices."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from secrets import compare_digest, token_urlsafe

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Product, User
from app.routers.admin import require, render

router = APIRouter(prefix="/admin", tags=["admin"])
REQUIRED = ("Артикул", "ID товара", "Текущая закупка", "Новая закупка")


def _money(value: str) -> Decimal:
    try:
        result = Decimal(str(value).strip().replace(",", "."))
    except (ValueError, InvalidOperation) as exc:
        raise ValueError("Некорректная закупочная цена") from exc
    if not result.is_finite() or result < 0 or result > 99999999 or result.as_tuple().exponent < -2:
        raise ValueError("Закупочная цена должна быть от 0 до 99999999, максимум 2 знака после запятой")
    return result.quantize(Decimal("0.01"))


def parse_csv(raw: bytes) -> list[dict]:
    if len(raw) > 100_000:
        raise ValueError("Слишком большой CSV (максимум 100 КБ)")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Нужен CSV в кодировке UTF-8") from exc
    reader = csv.DictReader(io.StringIO(content), delimiter=";")
    if not reader.fieldnames or any(key not in reader.fieldnames for key in REQUIRED):
        raise ValueError("Нужны колонки: Артикул; ID товара; Текущая закупка; Новая закупка")
    rows: list[dict] = []
    seen: set[str] = set()
    for line, item in enumerate(reader, start=2):
        if not item.get("Артикул"):
            continue
        sku = item["Артикул"].strip()
        if sku in seen:
            raise ValueError(f"Повтор артикула {sku} в строке {line}")
        seen.add(sku)
        try:
            product_id = int(item["ID товара"])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Неверный ID в строке {line}") from exc
        old = _money(item["Текущая закупка"])
        new = _money(item["Новая закупка"])
        if new <= 0:
            raise ValueError(f"Новая закупка должна быть больше нуля (строка {line})")
        if old == new:
            continue
        rows.append({"sku": sku, "id": product_id, "old": old, "new": new,
                     "source": str(item.get("Источник") or "")[:150]})
        if len(rows) > 200:
            raise ValueError("Максимум 200 изменений за одну загрузку")
    if not rows:
        raise ValueError("В файле нет изменённых закупочных цен")
    return rows


def _stage_path(token: str) -> Path:
    base = Path(os.environ.get("DATA_DIR") or "/app/data") / "cost_import_private"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return base / (hashlib.sha256(token.encode()).hexdigest() + ".csv")


async def _verify(db: AsyncSession, rows: list[dict], *, lock: bool) -> list[dict]:
    q = select(Product).where(Product.sku.in_([r["sku"] for r in rows]))
    if lock:
        q = q.with_for_update()
    existing = {p.sku: p for p in (await db.execute(q)).scalars()}
    checked = []
    for r in rows:
        p = existing.get(r["sku"])
        if p is None or p.id != r["id"]:
            raise ValueError(f"Артикул/ID не совпадают с базой: {r['sku']}")
        current = Decimal(str(p.purchase_price or 0)).quantize(Decimal("0.01"))
        if current != r["old"]:
            raise ValueError(f"Закупка товара {r['sku']} уже изменилась: сейчас {current}, в файле {r['old']}. Выгрузите свежий файл.")
        checked.append({**r, "name": p.name, "product": p})
    return checked


def _show(request, admin, token, *, preview=None, error=None, success=None):
    # Do not use the admin_base top-level `error` message key for unrelated routes.
    return render(request, "admin_cost_import.html", admin, token=token,
                  preview=preview, import_error=error, import_success=success)


@router.get("/purchase-cost-import", response_class=HTMLResponse)
async def import_page(request: Request, admin: User = Depends(require())):
    token = token_urlsafe(28)
    request.session["purchase_cost_token"] = token
    request.session.pop("purchase_cost_hash", None)
    return _show(request, admin, token)


@router.post("/purchase-cost-import", response_class=HTMLResponse)
async def import_action(request: Request, db: AsyncSession = Depends(get_db),
                        admin: User = Depends(require())):
    form = await request.form()
    token = str(form.get("token") or "")
    saved = str(request.session.get("purchase_cost_token") or "")
    if not token or not compare_digest(token, saved):
        raise HTTPException(status_code=403, detail="Откройте импорт закупки заново")
    action = str(form.get("action") or "preview")
    try:
        if action == "preview":
            upload = form.get("file")
            if upload is None or not str(getattr(upload, "filename", "")).lower().endswith(".csv"):
                raise ValueError("Выберите CSV-файл")
            raw = await upload.read(100_001)
            rows = parse_csv(raw)
            checked = await _verify(db, rows, lock=False)
            path = _stage_path(token)
            path.write_bytes(raw)
            path.chmod(0o600)
            request.session["purchase_cost_hash"] = hashlib.sha256(raw).hexdigest()
            # This preview performs SELECTs only; no rollback is needed here.
            # rollback() expires the admin ORM object and template rendering
            # would fail with MissingGreenlet when accessing user fields.
            return _show(request, admin, token, preview=checked)
        if action != "apply" or str(form.get("confirm") or "") != "ОБНОВИТЬ":
            raise ValueError("Для применения введите ОБНОВИТЬ")
        path = _stage_path(token)
        if not path.is_file():
            raise ValueError("Предпросмотр не найден. Выберите CSV заново")
        raw = path.read_bytes()
        digest = str(request.session.get("purchase_cost_hash") or "")
        if not digest or not compare_digest(hashlib.sha256(raw).hexdigest(), digest):
            raise ValueError("Файл изменился. Повторите предпросмотр")
        rows = parse_csv(raw)
        checked = await _verify(db, rows, lock=True)
        # Private backup before committing; never put it under static or media.
        backup = [{"sku": r["sku"], "product_id": r["id"],
                   "old_purchase": str(r["old"]), "new_purchase": str(r["new"]),
                   "source": r["source"]} for r in checked]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        base = _stage_path(token).parent
        backup_path = base / f"purchase_cost_backup_{stamp}.json"
        with backup_path.open("x", encoding="utf-8") as f:
            json.dump(backup, f, ensure_ascii=False, indent=2)
        backup_path.chmod(0o600)
        for r in checked:
            # The ONLY database field written here. No price recalculation, lock flip,
            # inventory transaction, order update or 1C call.
            r["product"].purchase_price = r["new"]
        await db.commit()
        request.session.pop("purchase_cost_hash", None)
        path.unlink(missing_ok=True)
        return _show(request, admin, token, success=f"Обновлена закупка {len(rows)} товаров; резервная копия сохранена")
    except (ValueError, OSError) as exc:
        await db.rollback()
        # rollback() expires all ORM objects, including the admin user needed
        # by admin_base.html. Reload it before rendering the error message.
        await db.refresh(admin)
        return _show(request, admin, token, error=str(exc))
