"""
Общий экземпляр Jinja2Templates и подписи для шаблонов (статусы, роли).
Все роутеры импортируют templates отсюда, чтобы глобальные переменные были одинаковыми.
"""
import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app import legal, seo
from app.services.pricing import buyer_prices, selling_price
from app.services.brand_names import public_name
from app.services.product_photos import product_photo, photo_srcset
from app.shop_info import SHOP, contact_for_city

BASE_DIR = Path(__file__).resolve().parent

ORDER_STATUS_LABELS = {
    "PENDING": "Новый",
    "PAID": "Оплачен",
    "COMPLETED": "Выполнен",
    "CANCELLED": "Отменён",
}

ORDER_STATUS_CLASSES = {
    "PENDING": "bg-yellow-500/10 text-yellow-600 dark:text-yellow-400 border-yellow-500/30",
    "PAID": "bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/30",
    "COMPLETED": "bg-green-500/10 text-green-600 dark:text-green-400 border-green-500/30",
    "CANCELLED": "bg-red-500/10 text-red-600 dark:text-red-400 border-red-500/30",
}

ROLE_LABELS = {
    "ADMIN": "Администратор",
    "WHOLESALE": "Оптовый покупатель",
    "RETAIL": "Покупатель",
}

TRANSACTION_LABELS = {
    "RECEIPT": "Приход",
    "WRITE_OFF": "Списание",
    "TRANSFER": "Перемещение",
    "SALE": "Продажа",
    "RETURN": "Возврат",
    "ADJUSTMENT": "Корректировка",
}

APPLICATION_STATUS_LABELS = {
    "PENDING": "На рассмотрении",
    "APPROVED": "Одобрена",
    "REJECTED": "Отклонена",
}

# Собранный CSS (Dockerfile, этап css): есть — подключается он, нет — Tailwind в браузере (режим разработки).
# Хэш содержимого в адресе сбрасывает кэш браузера после каждой пересборки.
CSS_BUILD_FILE = BASE_DIR / "static" / "build" / "app.css"
CSS_BUILD = hashlib.sha256(CSS_BUILD_FILE.read_bytes()).hexdigest()[:10] if CSS_BUILD_FILE.is_file() else ""

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
def email_signup() -> bool:
    """Регистрация с подтверждением e-mail включена и почта настроена."""
    from app.config import settings
    from app.services import email_verification
    return settings.REGISTRATION_EMAIL_ENABLED and email_verification.configured()


def catalog_quality(name, specs=None, sp=None):
    from app.services.catalog_facets import facts
    return ' · '.join(dict(facts(name, specs or '', bool(sp))).get('quality', ()))


templates.env.filters["public_name"] = public_name
templates.env.globals.update(
    css_build=CSS_BUILD,
    catalog_quality=catalog_quality,
    email_signup=email_signup,
    status_labels=ORDER_STATUS_LABELS,
    status_classes=ORDER_STATUS_CLASSES,
    role_labels=ROLE_LABELS,
    transaction_labels=TRANSACTION_LABELS,
    application_labels=APPLICATION_STATUS_LABELS,
    shop=SHOP,
    shop_contact=contact_for_city,
    buyer_prices=buyer_prices,
    selling_price=selling_price,
    product_photo=product_photo,
    photo_srcset=photo_srcset,
    seo=seo,
    legal=legal,
)
