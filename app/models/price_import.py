from sqlalchemy import Column, Integer, String, Text, DateTime, JSON, func
from app.database import Base


class PriceImportBatch(Base):
    __tablename__ = 'price_import_batches'
    id = Column(String(36), primary_key=True)
    owner_id = Column(Integer, nullable=False, index=True)
    state = Column(String(32), nullable=False, default='preview')
    file_hash = Column(String(64), nullable=False)
    state_hash = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False)
    report = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    error = Column(Text, nullable=True)


class ProductPriceEvidence(Base):
    __tablename__ = 'product_price_evidence'
    sku = Column(String(100), primary_key=True)
    barcode = Column(String(32), unique=True, nullable=True)
    moba_sku = Column(String(100), unique=True, nullable=True)
    pricing_mode = Column(String(16), nullable=False, default='moba', server_default='moba')
    batch_id = Column(String(36), nullable=False)
    evidence = Column(JSON, nullable=False)
