"""Keep a durable unique checkout attempt ID for retries after lost responses.

Revision ID: aa901dbe2c11
Revises: f71a6c2d43e0
"""
from alembic import op
import sqlalchemy as sa

revision = 'aa901dbe2c11'
down_revision = 'f71a6c2d43e0'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('orders', sa.Column('checkout_token', sa.String(length=64), nullable=True))
    op.create_unique_constraint('uq_orders_checkout_token', 'orders', ['checkout_token'])


def downgrade():
    op.drop_constraint('uq_orders_checkout_token', 'orders', type_='unique')
    op.drop_column('orders', 'checkout_token')
