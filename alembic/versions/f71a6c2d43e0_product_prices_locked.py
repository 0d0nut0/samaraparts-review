"""One price lock per product (automatic imports skip all prices)."""
from alembic import op
import sqlalchemy as sa

revision = "f71a6c2d43e0"
down_revision = "3f5e2a9b1c70"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("products", sa.Column("prices_locked", sa.Boolean(),
                                        nullable=False, server_default=sa.false()))

def downgrade():
    op.drop_column("products", "prices_locked")
