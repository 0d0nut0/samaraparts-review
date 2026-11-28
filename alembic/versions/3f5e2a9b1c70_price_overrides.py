"""Independent retail/wholesale/superopt overrides and last 1C values."""
from alembic import op
import sqlalchemy as sa
revision = "3f5e2a9b1c70"
down_revision = "8b7c6d5e4f30"
branch_labels = None
depends_on = None

def upgrade():
    for field in ("override_base", "override_opt", "override_super_opt",
                  "onec_seen_base", "onec_seen_opt", "onec_seen_super_opt"):
        op.add_column("moba_prices", sa.Column(field, sa.Numeric(10, 2), nullable=True))
    # Existing explicitly confirmed manual prices must not be lost during recalculation.
    op.execute("""UPDATE moba_prices SET override_base = our_base,
                override_opt = our_opt, override_super_opt = our_super_opt
                WHERE price_source = 'manual'""")

def downgrade():
    for field in ("onec_seen_super_opt", "onec_seen_opt", "onec_seen_base",
                  "override_super_opt", "override_opt", "override_base"):
        op.drop_column("moba_prices", field)
