"""Immutable reviewed price batches and explicit supplier evidence."""
from alembic import op
import sqlalchemy as sa

revision = 'ac20261110ef'
down_revision = 'aa901dbe2c11'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('price_import_batches',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('owner_id', sa.Integer(), nullable=False, index=True),
        sa.Column('state', sa.String(32), nullable=False),
        sa.Column('file_hash', sa.String(64), nullable=False),
        sa.Column('state_hash', sa.String(64), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('report', sa.JSON()),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('confirmed_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('error', sa.Text()))
    op.create_table('product_price_evidence',
        sa.Column('sku', sa.String(100), primary_key=True),
        sa.Column('barcode', sa.String(32), nullable=False, unique=True),
        sa.Column('moba_sku', sa.String(100), nullable=False, unique=True),
        sa.Column('batch_id', sa.String(36), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False))


def downgrade():
    op.drop_table('product_price_evidence')
    op.drop_table('price_import_batches')
