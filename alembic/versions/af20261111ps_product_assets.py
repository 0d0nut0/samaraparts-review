"""Store 1C barcodes and reviewed product photo sets."""
import sqlalchemy as sa
from alembic import op

revision = 'af20261111ps'
down_revision = 'ad20261110ef'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('products', sa.Column('barcode', sa.String(32)))
    op.create_index('ix_products_barcode', 'products', ['barcode'])
    op.add_column('products', sa.Column('photo_sets', sa.JSON()))


def downgrade():
    op.drop_column('products', 'photo_sets')
    op.drop_index('ix_products_barcode', table_name='products')
    op.drop_column('products', 'barcode')
