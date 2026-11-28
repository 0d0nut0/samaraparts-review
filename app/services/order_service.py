"""
Сервис управления заказами.
Отвечает за атомарное создание заказов и управление остатками на складе.
"""
import hashlib
import hmac
import json
import logging
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.city import City
from app.models.inventory_transaction import InventoryTransaction, TransactionType
from app.models.order import Order, OrderItem, OrderStatus, OrderType
from app.models.product import Product
from app.models.stock import Stock
from app.models.user import User
from app.services.pricing import buyer_prices, selling_price

logger = logging.getLogger(__name__)


class OrderError(Exception):
    """Бизнес-ошибка оформления/изменения заказа (текст можно показывать пользователю)."""


def price_quote(checkout_token, items):
    lines = sorted((item['sku'], item['qty'], str(item['price']), item.get('preorder_qty', 0), item.get('delivery') or '') for item in items)
    value = json.dumps([checkout_token, lines], ensure_ascii=False).encode()
    return hmac.new(settings.SECRET_KEY.encode(), value, hashlib.sha256).hexdigest()


def validate_current_price(item, product, mp, *, wholesale, user):
    """Reject stale cart prices using the buyer's current tariff."""
    try:
        price = Decimal(str(item['price']))
    except (InvalidOperation, ValueError, TypeError, KeyError):
        price = Decimal('NaN')
    if not price.is_finite() or price <= 0:
        raise OrderError(f"У товара «{product.name}» нет цены — уточните её у менеджера в чате")
    if mp:
        current = buyer_prices(mp, wholesale, authenticated=bool(user),
                               price_type=user.effective_price_type if user else None)['price']
        if current is None or price != current:
            raise OrderError(f"Цена товара «{product.name}» изменилась. Обновите корзину или обратитесь к менеджеру.")
    if not mp or (not (getattr(mp, 'sp_source', None) and mp.sp_retail is not None) and mp.price_source not in ('moba', 'manual')):
        known = (product.price_base, product.price_card, product.price_opt, product.price_super_opt)
        if not any(price == selling_price(value) for value in known):
            raise OrderError(f"Цена товара «{product.name}» не подтверждена. Обратитесь к менеджеру.")
    return price


async def create_order(
    db: AsyncSession,
    user_id: int | None,
    city_id: int,
    cart_items: list[dict],  # [{sku, qty, price}]
    customer_name: str,
    customer_phone: str,
    address: str | None = None,
    wholesale: bool = False,
    comment: str | None = None,
    source: str = "site",
    checkout_token: str | None = None,
) -> Order:
    """
    Создаёт заказ и атомарно списывает остатки со склада выбранного города.

    Транзакция: строки остатков блокируются SELECT ... FOR UPDATE, при любой ошибке
    выполняется rollback и ни одно списание не сохраняется. Коммит делает вызывающий
    код (чтобы в ту же транзакцию попала очистка корзины).
    """
    try:
        city = await db.get(City, city_id)
        if not city or not city.is_active or city.name != "Самара":
            raise OrderError("Выберите склад для получения заказа")
        if not cart_items:
            raise OrderError("Корзина пуста")
        customer = await db.get(User, user_id) if user_id else None
        total_amount = Decimal("0.00")
        profit = Decimal("0.00")
        all_costs_known = True
        order = Order(
            user_id=user_id,
            city_id=city_id,
            total_amount=0,
            status=OrderStatus.PENDING,
            order_type=OrderType.WHOLESALE if wholesale else OrderType.RETAIL,
            customer_name=customer_name,
            customer_phone=customer_phone,
            address=address,
            comment=comment,
            source=source,
            checkout_token=checkout_token,
        )
        db.add(order)

        for item in sorted(cart_items, key=lambda row: row['sku']):
            sku, qty = item["sku"], int(item["qty"])
            product = (await db.execute(select(Product).where(Product.sku == sku))).scalar_one_or_none()
            if not product:
                raise OrderError(f"Товар {sku} не найден в базе")
            from app.models.moba_price import MobaPrice
            mp = (await db.execute(
                select(MobaPrice).where(MobaPrice.sku == sku).with_for_update().execution_options(populate_existing=True)
            )).scalar_one_or_none()
            price = validate_current_price(item, product, mp, wholesale=wholesale, user=customer)
            if not product.is_active:
                raise OrderError(f"Товар «{product.name}» снят с продажи — удалите его из корзины")
            if qty <= 0:
                raise OrderError("Некорректное количество товара")
            stock = (
                await db.execute(
                    select(Stock)
                    .where(Stock.product_id == product.id, Stock.city_id == city_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            reserved = min(qty, max(0, stock.quantity if stock else 0))
            preorder = qty - reserved
            if item.get('quoted_preorder') is not None and preorder != item['quoted_preorder']:
                raise OrderError('Наличие изменилось. Проверьте срок поставки и подтвердите заказ снова')
            if preorder and 'quoted_delivery' in item and item['quoted_delivery'] != getattr(mp, 'sp_delivery', None):
                raise OrderError('Срок поставки изменился. Проверьте корзину и подтвердите заказ снова')
            if preorder and not getattr(mp, 'sp_delivery', None):
                raise OrderError(f"Недостаточно товара «{product.name}» в выбранном городе. Уменьшите количество или обратитесь к менеджеру.")

            if reserved:
                stock.quantity -= reserved
            total_amount += price * qty
            if product.purchase_price is not None and not preorder:
                profit += (price - Decimal(product.purchase_price)) * qty
            else:
                all_costs_known = False

            order.items.append(OrderItem(product_id=product.id, quantity=qty, price_at_time=price,
                                         preorder_quantity=preorder, preorder_delivery=mp.sp_delivery if preorder else None))
            if not reserved:
                continue
            db.add(InventoryTransaction(
                product_id=product.id, user_id=user_id, type=TransactionType.SALE,
                quantity=-reserved, from_city_id=city_id,
            ))

        order.total_amount = total_amount
        order.profit = profit if all_costs_known else None
        await db.flush()  # получаем order.id
        return order
    except OrderError:
        await db.rollback()
        raise
    except IntegrityError:
        # A duplicated unique checkout key is handled by the web route after
        # rollback. Do not log exception parameters containing buyer details.
        await db.rollback()
        raise OrderError('Повторная отправка заказа; проверьте его статус') from None
    except Exception:
        await db.rollback()
        logger.exception("create_order failed")
        raise OrderError("Внутренняя ошибка при оформлении заказа")


async def change_order_status(db: AsyncSession, order_id: int, new_status: OrderStatus, staff_id: int | None) -> Order:
    """
    Меняет статус заказа с учётом склада:
    - переход в CANCELLED освобождает локальный остаток, только если
      заказ ещё не передан в 1С (в режиме ONEC_SOURCE_ONLY);
    - выход из CANCELLED снова списывает товар (если его хватает),
      кроме уже переданных в 1С заказов в режиме ONEC_SOURCE_ONLY:
      такие заказы требуют предварительной сверки с 1С.
    Коммит делает вызывающий код.
    """
    order = (
        await db.execute(select(Order).options(selectinload(Order.items)).where(Order.id == order_id).with_for_update())
    ).scalar_one_or_none()
    if not order:
        raise OrderError("Заказ не найден")
    old_status = order.status
    if old_status == new_status:
        return order

    # After the order has been sent to 1C, restoring a cancelled order
    # cannot be treated as a fresh local sale: 1C may have its own reserve
    # or shipment. Require explicit reconciliation before reopening it.
    from app.config import settings
    if (settings.ONEC_SOURCE_ONLY and order.onec_exported_at is not None
            and old_status == OrderStatus.CANCELLED and new_status != OrderStatus.CANCELLED):
        raise OrderError('Нельзя восстановить переданный в 1С отменённый заказ без сверки с 1С')

    if new_status == OrderStatus.CANCELLED or old_status == OrderStatus.CANCELLED:
        sign = 1 if new_status == OrderStatus.CANCELLED else -1  # +1 вернуть на склад, -1 списать заново
        from app.config import settings
        if new_status == OrderStatus.CANCELLED and settings.ONEC_SOURCE_ONLY and order.onec_exported_at is not None:
            # 1C may still reserve or have shipped these goods. Do not invent a
            # physical return; a fresh authoritative snapshot will set availability.
            order.status = new_status
            return order
        for it in order.items:
            reserved = it.quantity - (it.preorder_quantity or 0)
            if not reserved:
                continue
            stock = (
                await db.execute(
                    select(Stock)
                    .where(Stock.product_id == it.product_id, Stock.city_id == order.city_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if stock is None:
                stock = Stock(product_id=it.product_id, city_id=order.city_id, quantity=0)
                db.add(stock)
            if sign < 0 and stock.quantity < reserved:
                await db.rollback()
                raise OrderError("Нельзя восстановить заказ: товара на складе уже недостаточно")
            stock.quantity += sign * reserved
            db.add(InventoryTransaction(
                product_id=it.product_id, user_id=staff_id,
                type=TransactionType.RETURN if sign > 0 else TransactionType.SALE,
                quantity=sign * reserved,
                to_city_id=order.city_id if sign > 0 else None,
                from_city_id=order.city_id if sign < 0 else None,
                notes=f"{'Отмена' if sign > 0 else 'Восстановление'} заказа #{order.id}",
            ))

    order.status = new_status
    return order
