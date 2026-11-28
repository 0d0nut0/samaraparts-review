"""Independent wholesale and retail locks, retaining existing manual protection."""

from alembic import op
import sqlalchemy as sa

revision = "al20261127locks"
down_revision = "ak20261127opt133"
branch_labels = depends_on = None


def upgrade():
    op.add_column(
        "products", sa.Column("wholesale_locked", sa.Boolean(), nullable=True)
    )
    op.add_column("products", sa.Column("retail_locked", sa.Boolean(), nullable=True))

    op.add_column(
        "moba_prices",
        sa.Column(
            "competitive_exact_opt",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "moba_prices",
        sa.Column(
            "competitive_exact_retail",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade():
    op.drop_column("moba_prices", "competitive_exact_retail")
    op.drop_column("moba_prices", "competitive_exact_opt")
    op.drop_column("products", "retail_locked")
    op.drop_column("products", "wholesale_locked")
