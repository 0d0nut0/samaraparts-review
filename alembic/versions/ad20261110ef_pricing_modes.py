"""Allow supplier-independent manual/cost policies; existing evidence is Moba."""
from alembic import op
import sqlalchemy as sa

revision = 'ad20261110ef'
down_revision = 'ac20261110ef'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('product_price_evidence', 'moba_sku', existing_type=sa.String(100), nullable=True)
    op.add_column('product_price_evidence', sa.Column('pricing_mode', sa.String(16), nullable=False, server_default='moba'))
    op.create_check_constraint('ck_evidence_pricing_mode', 'product_price_evidence', "pricing_mode IN ('moba','manual','purchase')")
    op.execute(sa.text("""
        UPDATE product_price_evidence e
        SET evidence = e.evidence::jsonb || jsonb_build_object('policy_params', b.payload::jsonb->'params')
        FROM price_import_batches b
        WHERE e.batch_id = b.id AND NOT (e.evidence::jsonb ? 'policy_params')
          AND b.payload::jsonb ? 'params'
    """))


def downgrade():
    # A destructive downgrade would lose independently priced products.
    bind = op.get_bind()
    if bind.execute(sa.text('SELECT count(*) FROM product_price_evidence WHERE moba_sku IS NULL')).scalar():
        raise RuntimeError('Manual/cost policies exist; review and export them before downgrading')
    op.drop_constraint('ck_evidence_pricing_mode', 'product_price_evidence')
    op.drop_column('product_price_evidence', 'pricing_mode')
    op.alter_column('product_price_evidence', 'moba_sku', existing_type=sa.String(100), nullable=False)
