"""Publish the explicitly approved Honor 30i OPT from posted 1C document 134."""
import json
from alembic import op
import sqlalchemy as sa

revision = 'am20261127honor'
down_revision = 'al20261127locks'
branch_labels = depends_on = None


def upgrade():
    db = op.get_bind()
    args = dict(sku='2000000022505', guid='9c28d4c7-d6ea-11f1-a2af-00155d01c829')
    row = db.execute(sa.text("""
        SELECT p.price_opt, m.our_opt, m.override_opt FROM products p
        JOIN moba_prices m USING (sku) WHERE p.sku=:sku AND p.onec_id=:guid
        FOR UPDATE OF p,m
    """), args).first()
    if row is None or any(value not in (680, 980) for value in row[:2]) or row[2] not in (None, 680, 980):
        return
    db.execute(sa.text("""
        UPDATE products SET price_opt=680, wholesale_locked=false
        WHERE sku=:sku AND onec_id=:guid
    """), args)
    db.execute(sa.text("""
        UPDATE moba_prices SET our_opt=680, override_opt=680, onec_seen_opt=680,
            competitive_exact_opt=true WHERE sku=:sku
    """), args)
    db.execute(sa.text("""
        INSERT INTO product_price_evidence (sku, pricing_mode, batch_id, evidence)
        VALUES (:sku, 'manual', 'onec-opt-134', CAST(:evidence AS json))
        ON CONFLICT (sku) DO UPDATE SET batch_id='onec-opt-134',
            evidence=(product_price_evidence.evidence::jsonb || excluded.evidence::jsonb)::json
    """), dict(sku=args['sku'], evidence=json.dumps({
        'fallback':{'opt':'680', 'source':'manual', 'document':'00-00000134'}
    })))


def downgrade():
    # Reversing software does not reverse a posted business price document.
    pass
