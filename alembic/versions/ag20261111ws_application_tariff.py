"""Record the requested tariff on existing wholesale applications."""
import sqlalchemy as sa
from alembic import op

revision = 'ag20261111ws'
down_revision = 'af20261111ps'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('wholesale_applications', sa.Column('tariff', sa.String(24), nullable=False, server_default='wholesale'))
    op.create_check_constraint('ck_wholesale_tariff', 'wholesale_applications', "tariff IN ('wholesale', 'super_wholesale')")


def downgrade():
    op.drop_constraint('ck_wholesale_tariff', 'wholesale_applications', type_='check')
    op.drop_column('wholesale_applications', 'tariff')
