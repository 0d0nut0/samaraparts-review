"""Publish the owner-approved ordinary OPT lines of posted 1C document 00-00000133."""
import json
import logging
from alembic import op
import sqlalchemy as sa

revision = 'ak20261127opt133'
down_revision = 'aj20261125pause'
branch_labels = depends_on = None

# Site SKU, 1C GUID, previous verified wholesale, posted wholesale.
LINES = (
    ('2000000000220', '212697c2-d6ea-11f1-a2af-00155d01c829', 950, 880),
    ('2000000000237', '2c454e1c-d6ea-11f1-a2af-00155d01c829', 950, 880),
    ('2000000000763', '2c454e27-d6ea-11f1-a2af-00155d01c829', 960, 860),
    ('2000000000770', '2c454e2a-d6ea-11f1-a2af-00155d01c829', 960, 860),
    ('2000000000527', '2c454e2d-d6ea-11f1-a2af-00155d01c829', 990, 850),
    ('2000000000534', '2c454e30-d6ea-11f1-a2af-00155d01c829', 990, 890),
    ('2000000000480', '2c454e33-d6ea-11f1-a2af-00155d01c829', 1020, 910),
    ('2000000000497', '2c454e36-d6ea-11f1-a2af-00155d01c829', 930, 830),
    ('2000000050607', '85933370-d6ea-11f1-a2af-00155d01c829', 1080, 1060),
    ('2000000028156', 'bdccd93b-d6eb-11f1-a2af-00155d01c829', 280, 250),
    ('2000000039695', 'bdccd956-d6eb-11f1-a2af-00155d01c829', 440, 390),
    ('2000000048864', 'bdccd958-d6eb-11f1-a2af-00155d01c829', 470, 440),
)


def upgrade():
    db = op.get_bind()
    for sku, guid, previous, target in LINES:
        params = dict(sku=sku, guid=guid, previous=previous, target=target)
        row = db.execute(sa.text("""
            SELECT p.price_opt, m.our_opt, m.override_opt
            FROM products p JOIN moba_prices m USING (sku)
            WHERE p.sku=:sku AND p.onec_id=:guid AND p.prices_locked
              AND coalesce(m.sp_wholesale, 0)=0
            FOR UPDATE OF p,m
        """), params).first()
        if row is None:
            continue
        if any(price not in (previous, target) for price in row[:2]) or row[2] not in (None, previous, target):
            logging.getLogger('alembic.runtime.migration').warning('Preserved later wholesale edit for %s', sku)
            continue
        db.execute(sa.text("UPDATE products SET price_opt=:target WHERE sku=:sku AND onec_id=:guid"), params)
        db.execute(sa.text("""
            UPDATE moba_prices SET our_opt=:target, override_opt=:target, onec_seen_opt=:target
            WHERE sku=:sku
        """), params)
        # The normal synchronization checks this saved manual decision before supplier pricing.
        fallback = {'opt':str(target), 'source':'manual', 'document':'00-00000133'}
        db.execute(sa.text("""
            INSERT INTO product_price_evidence (sku, pricing_mode, batch_id, evidence)
            VALUES (:sku, 'manual', 'onec-opt-133', CAST(:details AS json))
            ON CONFLICT (sku) DO UPDATE SET pricing_mode='manual', batch_id='onec-opt-133',
                evidence=(product_price_evidence.evidence::jsonb || excluded.evidence::jsonb)::json
        """), dict(sku=sku, details=json.dumps({'fallback':fallback})))


def downgrade():
    # 1C owns this posted business document. A software downgrade must not reverse sales prices.
    pass
