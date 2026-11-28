"""Shared tariff application and decision rules for website and Telegram."""
from sqlalchemy import select

from app.models import User, WholesaleApplication
from app.models.user import UserRole
from app.models.wholesale_application import ApplicationStatus

TARIFF_LABELS = {'wholesale': 'ОПТ', 'super_wholesale': 'СУПЕРОПТ'}


def available_tariffs(user):
    return {key: label for key, label in TARIFF_LABELS.items()
            if key != 'super_wholesale' or user.is_super_opt_owner}


async def submit(db, user_id, tariff, details):
    details = details.strip()
    if tariff not in TARIFF_LABELS or not 3 <= len(details) <= 2000:
        raise ValueError('Выберите тариф и укажите данные компании (3–2000 символов)')
    user = await db.get(User, user_id, with_for_update=True, populate_existing=True)
    if tariff == 'super_wholesale' and (not user or not user.is_super_opt_owner):
        raise ValueError('СуперОПТ доступен только личному аккаунту владельца')
    if not user or user.is_superuser or user.effective_price_type == 'super_wholesale' or (
            tariff == 'wholesale' and user.role == UserRole.WHOLESALE):
        raise ValueError('Этот тариф уже доступен или недоступен для заявки')
    exists = (await db.execute(select(WholesaleApplication.id).where(
        WholesaleApplication.user_id == user_id, WholesaleApplication.tariff == tariff,
        WholesaleApplication.status == ApplicationStatus.PENDING).limit(1))).scalar_one_or_none()
    if exists:
        raise ValueError('Заявка на этот тариф уже на рассмотрении')
    application = WholesaleApplication(user_id=user_id, company_details=details, tariff=tariff)
    db.add(application)
    await db.flush()
    return application


async def decide(db, app_id, status):
    if status not in ('APPROVED', 'REJECTED'):
        raise ValueError('Неизвестное решение')
    application = await db.get(WholesaleApplication, app_id, with_for_update=True, populate_existing=True)
    if not application or application.status != ApplicationStatus.PENDING:
        raise ValueError('Заявка не найдена или уже обработана')
    user = await db.get(User, application.user_id, with_for_update=True, populate_existing=True)
    if not user or user.is_superuser:
        raise ValueError('Для аккаунта заявки тариф покупателя недоступен')
    if status == 'APPROVED' and application.tariff == 'super_wholesale' and not user.is_super_opt_owner:
        raise ValueError('СуперОПТ доступен только личному аккаунту владельца')
    application.status = ApplicationStatus[status]
    if application.status == ApplicationStatus.APPROVED:
        if user.role == UserRole.RETAIL:
            user.role = UserRole.WHOLESALE
        if application.tariff == 'super_wholesale' or user.effective_price_type != 'super_wholesale':
            user.price_type = application.tariff
    return application
