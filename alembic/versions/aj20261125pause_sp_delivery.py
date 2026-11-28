"""Retain a manager's per-product pause across supplier refreshes."""
from alembic import op
import sqlalchemy as sa

revision = 'aj20261125pause'
down_revision = 'ai20261125sp'
branch_labels = depends_on = None


def upgrade():
    op.add_column('moba_prices', sa.Column('sp_preorder_paused', sa.Boolean(),
                                          nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('moba_prices', 'sp_preorder_paused')
