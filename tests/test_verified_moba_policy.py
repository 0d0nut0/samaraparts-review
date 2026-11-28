from copy import deepcopy
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Category, MobaPrice, Product, ProductPriceEvidence
from app.services.catalog_sync import sync_snapshot
from app.services.price_matching import PriceMatcher, identity_conflicts
from app.services.price_policy import validate_snapshot


@pytest.fixture
def catalogue():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        category = Category(name='Дисплеи', slug='display')
        db.add(category)
        db.flush()
        p = Product(sku='own', onec_id='guid', name='Дисплей iPhone 13 OLED Черный',
                    slug='own', category_id=category.id, prices_locked=True,
                    purchase_price=700, price_opt=1000, price_base=1200, price_super_opt=900)
        mp = MobaPrice(sku='own', price=1000, price_source='manual', override_opt=1000,
                       override_base=1200, override_super_opt=900, our_opt=1000)
        db.add_all([p, mp])
        db.flush()
        yield db, p, mp
    engine.dispose()


def source(price=800):
    return dict(complete=True, errors=[], fetched_at=datetime.now(timezone.utc).isoformat(),
                products=[dict(article='LCD-13', name='Дисплей iPhone 13 OLED Черный',
                               link='/catalog/display/lcd-13/', price=9999, discountPrice=price)])


def policy():
    return {'own':dict(sku='own', onec_id='guid', moba_sku='LCD-13',
                       moba_name=source()['products'][0]['name'],
                       moba_url='https://moba.ru/catalog/display/lcd-13/',
                       fallback=dict(source='excel', opt='1500'))}


def test_green_overrides_false_manual_lock_and_next_snapshot_refreshes(catalogue):
    db, p, mp = catalogue
    for price in (800, 823):
        sync_snapshot(db, source(price), apply=True, policies=policy(), require_fresh=True,
                      verified_costs={'guid':dict(cost=Decimal(700))})
        db.flush()
        assert p.price_opt == price and mp.our_opt == price
        assert not p.prices_locked and mp.price_source == 'moba'
        assert mp.moba_article == 'LCD-13'
        assert mp.override_opt == 1000
    proof = db.get(ProductPriceEvidence, 'own')
    assert proof.moba_sku == 'LCD-13' and proof.evidence['fallback']['opt'] == '1500'
    assert proof.evidence['moba_at']


def test_missing_article_uses_excel_and_restores_moba_on_return(catalogue):
    db, p, mp = catalogue
    sync_snapshot(db, source(), apply=True, policies=policy())
    db.flush()
    missing = source()
    missing['products'][0]['article'] = 'REUSED-NAME'
    result = sync_snapshot(db, missing, apply=True, policies=policy())
    db.flush()
    assert p.price_opt == 1500 and p.prices_locked
    assert 'moba_article_missing_or_duplicate' in result['products'][0]['warnings']
    sync_snapshot(db, source(850), apply=True, policies=policy())
    assert p.price_opt == 850 and not p.prices_locked


def test_unknown_purchase_does_not_reuse_cached_cost_but_keeps_existing_private_superopt(catalogue):
    db, p, mp = catalogue
    result = sync_snapshot(db, source(), apply=True, policies=policy(), verified_costs={})
    assert p.price_opt == 800 and p.price_base == 960
    assert p.price_super_opt == mp.our_super_opt == 900
    assert p.purchase_price == 700
    assert 'verified_purchase_required' in result['products'][0]['warnings']


def test_margin_conflict_blocks_unsafe_supplier_price(catalogue):
    db, p, mp = catalogue
    result = sync_snapshot(db, source(500), apply=True, policies=policy(),
                           verified_costs={'guid': dict(cost=Decimal(700))})
    assert p.price_opt == 1000 and p.price_super_opt == 900
    assert result['summary'] == {'unsafe_price_blocked': 1}
    assert 'price_publication_blocked' in result['products'][0]['warnings']
    assert 'opt_below_purchase_plus_10' in result['products'][0]['warnings']
    assert 'superopt_above_opt' not in result['products'][0]['warnings']
    assert db.get(ProductPriceEvidence, 'own') is None


def test_safe_opt_below_private_superopt_keeps_both_independent(catalogue):
    db, p, mp = catalogue
    result = sync_snapshot(db, source(800), apply=True, policies=policy(),
                           verified_costs={'guid': dict(cost=Decimal(700))})
    assert p.price_opt == mp.our_opt == 800
    assert p.price_super_opt == mp.our_super_opt == 900
    assert result['summary'] == {'moba': 1}
    assert 'superopt_suspended_until_safe' not in result['products'][0]['warnings']


def test_explicitly_saved_owner_manual_lock_never_overwritten(catalogue):
    db, p, mp = catalogue
    saved = ProductPriceEvidence(
        sku='own', pricing_mode='manual', batch_id='owner-approved',
        evidence={'fallback': {'opt': '1000', 'source': 'manual'}})
    db.add(saved)
    db.flush()
    result = sync_snapshot(db, source(1200), apply=True, policies=policy(),
                           verified_costs={'guid': dict(cost=Decimal(700))})
    assert p.price_opt == 1000 and p.price_base == 1200
    assert mp.price_source == 'manual' and p.prices_locked
    assert result['summary'] == {'owner_manual_protected': 1}
    assert 'explicit_manual_price_locked' in result['products'][0]['warnings']



def test_dry_run_and_collisions_do_not_mutate(catalogue):
    db, p, mp = catalogue
    sync_snapshot(db, source(), policies=policy())
    assert p.price_opt == 1000 and p.prices_locked
    assert db.scalar(select(func.count()).select_from(ProductPriceEvidence)) == 0
    other = Product(sku='other', onec_id='other-guid', name=p.name, slug='other', category_id=p.category_id,
                    price_opt=2000)
    db.add(other)
    db.flush()
    policies = policy()
    policies['other'] = {**policies['own'], 'sku':'other', 'onec_id':'other-guid'}
    result = sync_snapshot(db, source(), apply=True, policies=policies)
    assert result['summary'] == {'binding_collision':2}
    assert p.price_opt == 1000 and other.price_opt == 2000


@pytest.mark.parametrize('field,value', [('name','Дисплей iPhone 13 Pro OLED Черный'),
                                         ('link','/catalog/display/another/'), ('discountPrice',None)])
def test_reused_supplier_identity_or_missing_green_uses_fallback(catalogue, field, value):
    db, p, mp = catalogue
    snapshot = source()
    snapshot['products'][0][field] = value
    sync_snapshot(db, snapshot, apply=True, policies=policy())
    assert p.price_opt == 1500


def test_duplicate_article_cannot_hide_conflicting_price(catalogue):
    db, p, mp = catalogue
    snapshot = source()
    snapshot['products'].append({**snapshot['products'][0], 'discountPrice':1})
    assert PriceMatcher(snapshot['products']).strict_match(p.name).product is None
    sync_snapshot(db, snapshot, apply=True, policies=policy())
    assert p.price_opt == 1500


@pytest.mark.parametrize('own,supplier,feature', [
    ('Дисплей Infinix Hot 11 (X662) OR', 'Дисплей Infinix Hot 11 (X689F) OR', 'model_code'),
    ('Дисплей iPhone 13 Pro OLED', 'Дисплей iPhone 13 Pro Max OLED', 'model_variant'),
    ('Дисплей Redmi 13 4G OR', 'Дисплей Redmi 13 5G OR', 'platform'),
    ('Дисплей Hot 50 OR', 'Дисплей Hot 50 OR100', 'quality'),
    ('Дисплей iPhone 13 Hard OLED', 'Дисплей iPhone 13 Soft OLED', 'panel'),
    ('Дисплей Hot 11 без рамки', 'Дисплей Hot 11 с рамкой', 'frame'),
])
def test_critical_identity_features_remain_distinct(own, supplier, feature):
    assert feature in identity_conflicts(own, supplier)


def test_resolution_hd_plus_is_not_plus_model():
    assert 'model_variant' not in identity_conflicts('Дисплей Hot 40 Pro', 'Дисплей Hot 40 Pro (HD+)')


def test_explicit_frame_overrides_generic_assembly_phrase():
    assert 'frame' not in identity_conflicts('Дисплей в сборе с тачскрином Hot 40 — в рамке OR',
                                            'Дисплей Hot 40 модуль с рамкой OR')


def test_battery_component_and_quality_match_can_repair_an_old_wrong_alias():
    correct = dict(article='ULTRA', name='Аккумулятор Samsung S23 Ultra (EB-BS918ABY) — Премиум')
    wrong = dict(article='BASE', name='Аккумулятор Samsung S23 (EB-BS912ABY) — Премиум')
    matcher = PriceMatcher([correct, wrong])
    hit = matcher.component_match('Аккумулятор Samsung S23 Ultra (S918B) (EB-BS918ABY) — Премиум')
    assert hit.product == correct
    assert matcher.component_match('Аккумулятор Samsung S23 Ultra (EB-BS918ABY) — OR').product is None


def test_component_code_shared_by_two_same_quality_articles_requires_review():
    rows = [dict(article=key, name='Аккумулятор Samsung (EB-BS918ABY) — Премиум') for key in ('A','B')]
    assert PriceMatcher(rows).component_match(rows[0]['name']).reason == 'ambiguous'


def test_expired_snapshot_cannot_be_published(catalogue):
    snapshot = source()
    snapshot['fetched_at'] = (datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
    with pytest.raises(ValueError, match='свежий'):
        validate_snapshot(snapshot)


def test_outage_uses_only_approved_fallback(catalogue):
    db, p, mp = catalogue
    sync_snapshot(db, None, apply=True, policies=policy(), allow_fallback=True, verified_costs={})
    assert p.price_opt == 1500 and p.prices_locked and p.price_super_opt == 900


def test_owner_edit_preserves_active_moba_and_updates_its_fallback(catalogue):
    from app.services.manual_price_edit import apply_values, persist_fallback
    db, p, mp = catalogue
    sync_snapshot(db, source(), apply=True, policies=policy())
    db.flush()
    apply_values(p, mp, dict(base=2400, opt=2000, super_opt=1800))
    assert p.price_opt == 800 and not p.prices_locked
    class Adapter:
        async def get(self, model, key):
            return db.get(model, key)
        def add(self, value):
            db.add(value)
    asyncio.run(persist_fallback(Adapter(), p, 2000))
    db.flush()
    sync_snapshot(db, None, apply=True, policies=policy(), allow_fallback=True)
    assert p.price_opt == 2000 and p.prices_locked
    sync_snapshot(db, source(830), apply=True, policies=policy())
    assert p.price_opt == 830 and not p.prices_locked


def test_manual_price_editor_promotes_known_fresh_moba_and_saves_owner_fallback():
    from app.services.price_center import prefer_moba_for_manual
    row = dict(mode='Ручная', manual_opt=2000)
    promoted = prefer_moba_for_manual(row, policy()['own'], source())
    assert promoted['mode'] == 'Moba' and promoted['moba_opt'] == 800
    assert promoted['fallback'] == dict(opt='2000', source='manual')
    assert prefer_moba_for_manual(row, policy()['own'], None) == row


def test_explicit_auto_refresh_setting_is_respected():
    from app.config import Settings
    configured = Settings(_env_file=None, DATABASE_URL='postgresql://test:test@127.0.0.1/parts_ci_test',
                          REDIS_URL='redis://127.0.0.1:6379/1',SECRET_KEY='unit-test',
                          MOBA_AUTO_PRICING_ENABLED=True)
    assert configured.MOBA_AUTO_PRICING_ENABLED is True


@pytest.mark.parametrize('review', [None, 'multiple_parts_skus'])
def test_unapproved_name_match_cannot_unlock_or_reprice_locked_product(catalogue, review):
    db, p, mp = catalogue
    unbound = {'own': dict(sku='own', onec_id='guid', matching_review=review,
                          fallback=dict(source='excel', opt='1500'))}
    result = sync_snapshot(db, source(), apply=True, policies=unbound, require_fresh=True)
    db.flush()
    assert p.price_opt == 1000 and p.prices_locked
    assert result['summary'] == {'unbound_lock_protected': 1}


def test_an_unlocked_new_exact_supplier_card_can_still_attach(catalogue):
    db, p, mp = catalogue
    p.prices_locked = False
    mp.price_source = 'unknown'
    unbound = {'own': dict(sku='own', onec_id='guid',
                          fallback=dict(source='excel', opt='1500'))}
    result = sync_snapshot(db, source(), apply=True, policies=unbound, require_fresh=True)
    assert p.price_opt == 800 and not p.prices_locked
    assert result['summary'] == {'moba': 1}


def test_locked_product_without_any_evidence_preserves_manual_opt(catalogue):
    db, p, mp = catalogue
    unbound = {'own': dict(sku='own', onec_id='guid', matching_review='review_required',
                          fallback=dict(source='excel', opt='4010'))}
    p.price_opt = 4620
    mp.our_opt = 4620
    result = sync_snapshot(db, source(), apply=True, policies=unbound)
    assert p.price_opt == 4620 and mp.our_opt == 4620
    assert result['summary'] == {'unbound_lock_protected': 1}


@pytest.mark.parametrize('approved_sku', ['own', 'other'])
def test_manual_approval_does_not_leak_between_skus(catalogue, approved_sku):
    """A saved lock must protect only its own SKU, regardless of row ordering."""
    db, first, first_mp = catalogue
    second = Product(
        sku='other', onec_id='other-guid', name='Battery iPhone 14',
        slug='other', category_id=first.category_id, prices_locked=True,
        purchase_price=700, price_opt=1000, price_base=1200, price_super_opt=900,
    )
    second_mp = MobaPrice(
        sku='other', price=1000, price_source='manual',
        override_opt=1000, our_opt=1000,
    )
    db.add_all([second, second_mp])
    db.flush()
    db.add(ProductPriceEvidence(
        sku=approved_sku, pricing_mode='manual', batch_id='owner-approved',
        evidence={'fallback': {'opt': '1000', 'source': 'manual'}},
    ))
    db.flush()

    policies = policy()
    policies['other'] = {
        'sku': 'other', 'onec_id': 'other-guid',
        'matching_review': 'manual_review_required',
        'fallback': {'source': 'excel', 'opt': '1600'},
    }
    result = sync_snapshot(
        db, source(1200), apply=True, policies=policies,
        verified_costs={
            'guid': {'cost': Decimal(700)},
            'other-guid': {'cost': Decimal(700)},
        },
    )
    by_sku = {row['sku']: row['status'] for row in result['products']}
    assert by_sku[approved_sku] == 'owner_manual_protected'

    if approved_sku == 'own':
        assert first.price_opt == first_mp.our_opt == 1000
        # Another historical lock without approved binding stays protected.
        assert by_sku['other'] == 'unbound_lock_protected'
        assert second.price_opt == second_mp.our_opt == 1000
    else:
        assert second.price_opt == second_mp.our_opt == 1000
        # The first SKU has its own independently approved Moba binding.
        assert by_sku['own'] == 'moba'
        assert first.price_opt == first_mp.our_opt == 1200
