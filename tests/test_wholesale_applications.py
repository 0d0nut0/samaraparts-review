import asyncio

import pytest

from app.models import User
from app.models.user import UserRole
from app.services import wholesale
from test_admin_ui_smoke import Adapter, shop


def test_owner_tariff_requests_are_idempotent_and_never_downgrade_private_superopt(shop, monkeypatch):
    _, _, db, _ = shop
    buyer = User(username='tariff-test', password_hash='test', role=UserRole.RETAIL)
    db.add(buyer)
    db.commit()
    from app.config import settings
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', buyer.id)
    adapter = Adapter(db)

    async def flow():
        opt = await wholesale.submit(adapter, buyer.id, 'wholesale', 'Тестовый сервис')
        sup = await wholesale.submit(adapter, buyer.id, 'super_wholesale', 'Тестовый сервис')
        assert opt.id != sup.id
        with pytest.raises(ValueError, match='уже на рассмотрении'):
            await wholesale.submit(adapter, buyer.id, 'super_wholesale', 'Повторная заявка')
        await wholesale.decide(adapter, sup.id, 'APPROVED')
        await adapter.commit()
        assert buyer.effective_price_type == 'super_wholesale'
        await wholesale.decide(adapter, opt.id, 'APPROVED')
        await adapter.commit()
        assert buyer.effective_price_type == 'super_wholesale'
        with pytest.raises(ValueError, match='обработана'):
            await wholesale.decide(adapter, sup.id, 'REJECTED')

    asyncio.run(flow())
