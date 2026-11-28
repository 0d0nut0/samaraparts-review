from sqlalchemy import Boolean, false, Column, Integer, String, Numeric, DateTime, Text, func
from app.database import Base


class MobaPrice(Base):
    __tablename__ = "moba_prices"

    id = Column(Integer, primary_key=True)
    sku = Column(String(100), nullable=False, unique=True, index=True)
    name = Column(String(500), nullable=True)

    # Цены Мобы
    price = Column(Numeric(10, 2), nullable=False)
    discount_price = Column(Numeric(10, 2), nullable=True)
    moba_article = Column(String(100), nullable=True)

    # Источник цены: moba, manual, estimated, unknown
    price_source = Column(String(20), nullable=False, default="unknown", server_default="unknown")
    override_base = Column(Numeric(10, 2), nullable=True)
    override_opt = Column(Numeric(10, 2), nullable=True)
    override_super_opt = Column(Numeric(10, 2), nullable=True)
    onec_seen_base = Column(Numeric(10, 2), nullable=True)
    onec_seen_opt = Column(Numeric(10, 2), nullable=True)
    onec_seen_super_opt = Column(Numeric(10, 2), nullable=True)

    # Наши расчётные цены (пересчитываются модулем pricing)
    our_base = Column(Numeric(10, 2), nullable=True)   # обычная розница в целых рублях
    our_card = Column(Numeric(10, 2), nullable=True)   # та же розница; старое имя поля
    our_opt = Column(Numeric(10, 2), nullable=True)    # ОПТ из подтверждённого discountPrice
    our_super_opt = Column(Numeric(10, 2), nullable=True)

    competitive_exact_opt = Column(Boolean, nullable=False, server_default=false(), default=False)
    competitive_exact_retail = Column(Boolean, nullable=False, server_default=false(), default=False)

    # Independent supplier offer. A 1C price refresh never writes these fields.
    sp_retail = Column(Numeric(10, 2))
    sp_wholesale = Column(Numeric(10, 2))
    sp_source = Column(String(1000))
    sp_checked_at = Column(DateTime(timezone=True))
    sp_preorder_paused = Column(Boolean, nullable=False, server_default=false())
    sp_delivery = Column(String(40))
    sp_image = Column(String(500))

    # Дополнительные данные
    image = Column(String(1000), nullable=True)        # ссылка на картинку
    link = Column(String(1000), nullable=True)         # ссылка на карточку на moba.ru
    specifications = Column(Text, nullable=True)       # характеристики (JSON-строка)
    tags = Column(Text, nullable=True)                 # теги (JSON-строка)

    url = Column(String(1000), nullable=True)          # откуда спарсили
    parsed_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self):
        return f"<MobaPrice {self.sku} = {self.price} (disc {self.discount_price})>"
