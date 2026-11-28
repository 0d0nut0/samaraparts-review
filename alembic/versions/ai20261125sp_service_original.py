"""Supplier offers, order fulfillment split and current 1C barcode identities."""
from alembic import op
import sqlalchemy as sa

revision = 'ai20261125sp'
down_revision = 'ah20261111mp'
branch_labels = depends_on = None


def upgrade():
    for key in ('sp_retail', 'sp_wholesale'):
        op.add_column('moba_prices', sa.Column(key, sa.Numeric(10, 2)))
    for key, size in [('sp_source', 1000), ('sp_delivery', 40), ('sp_image', 500)]:
        op.add_column('moba_prices', sa.Column(key, sa.String(size)))
    op.add_column('moba_prices', sa.Column('sp_checked_at', sa.DateTime(timezone=True)))
    op.add_column('order_items', sa.Column('preorder_quantity', sa.Integer, nullable=False, server_default='0'))
    op.add_column('order_items', sa.Column('preorder_delivery', sa.String(40)))
    op.create_table('product_barcodes', sa.Column('value', sa.String(32), primary_key=True),
                    sa.Column('product_id', sa.Integer, sa.ForeignKey('products.id', ondelete='CASCADE'), nullable=False, index=True))
    op.create_table('sp_offer_events', sa.Column('id', sa.Integer, primary_key=True),
                    sa.Column('sku', sa.String(100), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
                    sa.Column('detail', sa.JSON, nullable=False))
    op.create_table('barcode_events', sa.Column('id', sa.Integer, primary_key=True),
                    sa.Column('guid', sa.String(80), nullable=False, index=True),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
                    sa.Column('detail', sa.JSON, nullable=False))


def downgrade():
    op.drop_table('sp_offer_events')
    op.drop_table('barcode_events')
    op.drop_table('product_barcodes')
    op.drop_column('order_items', 'preorder_delivery')
    op.drop_column('order_items', 'preorder_quantity')
    for key in ('sp_retail','sp_wholesale','sp_source','sp_delivery','sp_image','sp_checked_at'):
        op.drop_column('moba_prices', key)
