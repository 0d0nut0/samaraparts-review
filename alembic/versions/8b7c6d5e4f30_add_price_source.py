"""Track the provenance of catalog prices."""

from alembic import op
import sqlalchemy as sa

revision = "8b7c6d5e4f30"
down_revision = "d412ac7e9032"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "moba_prices",
        sa.Column(
            "price_source",
            sa.String(length=20),
            nullable=False,
            server_default="unknown",
        ),
    )


def downgrade():
    op.drop_column("moba_prices", "price_source")
