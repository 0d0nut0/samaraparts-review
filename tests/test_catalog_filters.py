from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import MobaPrice
from app.routers.catalog import _catalog_price, _catalog_filters
from app.services.pricing import buyer_prices


def test_price_filter_matches_actual_buyer_tariff_and_missing_price_fallbacks():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        rows = [MobaPrice(sku=str(i), name='Remax ' + str(i), price=1,
                         our_base=base, our_opt=opt, our_super_opt=sup, image=image)
                for i, (base,opt,sup,image) in enumerate([
                    (120,100,90,'/media/a.jpg'), (240,None,None,None),
                    (None,None,None,''), (0,0,0,' '), (360,300,None,'/media/b.jpg')])]
        db.add_all(rows); db.flush()
        for user in [None, SimpleNamespace(is_wholesale=True, effective_price_type='wholesale'),
                     SimpleNamespace(is_wholesale=True, effective_price_type='super_wholesale')]:
            for row in rows:
                value = db.scalar(select(_catalog_price(user)).where(MobaPrice.id == row.id))
                assert value == buyer_prices(row, bool(user), authenticated=bool(user),
                                            price_type=user.effective_price_type if user else None)['price']
        conditions = _catalog_filters(_catalog_price(None), min_price=Decimal('100'),
                                       max_price=Decimal('250'), with_photo=True, brand='Remax')
        assert db.scalars(select(MobaPrice.sku).where(*conditions)).all() == ['0']
        assert db.scalars(select(MobaPrice.sku).where(*_catalog_filters(
            _catalog_price(None), min_price=0))).all() == ['0','1','2','3','4']
    engine.dispose()
