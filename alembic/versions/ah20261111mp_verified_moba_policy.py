"""Allow an unknown barcode while preserving unique known identifiers."""
from alembic import op
import sqlalchemy as sa

revision = 'ah20261111mp'
down_revision = 'ag20261111ws'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('product_price_evidence', 'barcode', existing_type=sa.String(32), nullable=True)
    op.add_column('moba_prices', sa.Column('moba_article', sa.String(100), nullable=True))


def downgrade():
    op.drop_column('moba_prices', 'moba_article')
    op.alter_column('product_price_evidence', 'barcode', existing_type=sa.String(32), nullable=False)
