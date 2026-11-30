from copy import deepcopy
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from scripts.apply_owner_locked_prices import decide, set_selling_prices, native_prices_allowed


def fixture():
    row = dict(sku='test-battery', id='native-guid', name='Аккумулятор iPhone 11 Премиум',
        before=dict(wholesale=700, retail=840,
                    prices_locked=True, wholesale_locked=True, retail_locked=True),
        target=dict(wholesale=640, retail=750))
    product = SimpleNamespace(sku=row['sku'], onec_id=row['id'], name=row['name'], is_active=True,
        price_opt=Decimal(700), price_base=Decimal(840), price_card=Decimal(840),
        price_super_opt=Decimal(650), purchase_price=Decimal('400.01'),
        prices_locked=True, wholesale_locked=True, retail_locked=True, barcode='native-barcode')
    mp = SimpleNamespace(price=Decimal(720), our_opt=Decimal(700), our_base=Decimal(840),
        our_card=Decimal(840), our_super_opt=Decimal(650), override_super_opt=Decimal(650),
        price_source='manual', moba_article='supplier-article')
    return product, mp, row


def test_authorized_reduction_is_idempotent_and_preserves_accounting_private_tariff_and_locks():
    p, mp, row = fixture()
    now = datetime.now(timezone.utc)
    assert decide(p, row, now=now, expires=now+timedelta(hours=1)) == 'update'
    before_p, before_mp = deepcopy(vars(p)), deepcopy(vars(mp))
    set_selling_prices(p, mp, row)
    assert (p.price_opt, p.price_base, mp.override_opt, mp.override_base) == tuple(map(Decimal, (640,750,640,750)))
    for field in ('purchase_price','price_super_opt','prices_locked','wholesale_locked','retail_locked','barcode','onec_id'):
        assert getattr(p, field) == before_p[field]
    for field in ('price','our_super_opt','override_super_opt','moba_article'):
        assert getattr(mp, field) == before_mp[field]
    # A restart never reapplies or unlocks a completed reduction, even after quote expiry.
    assert decide(p, row, now=now, expires=now-timedelta(hours=1)) == 'already'


@pytest.mark.parametrize('field,value', [('sku','other'),('onec_id','other'),('name','Дисплей iPhone 11'),
    ('prices_locked',False),('wholesale_locked',False),('retail_locked',False),
    ('price_opt',Decimal(690)),('price_base',Decimal(830))])
def test_later_manual_changes_or_identity_changes_are_never_overwritten(field, value):
    p, _, row = fixture()
    setattr(p, field, value)
    now=datetime.now(timezone.utc)
    with pytest.raises(ValueError):
        decide(p, row, now=now, expires=now+timedelta(hours=1))


@pytest.mark.parametrize('target', [dict(wholesale=710,retail=850),dict(wholesale=640,retail=630),
    dict(wholesale=645,retail=750),dict(wholesale=0,retail=750)])
def test_never_increases_prices_swaps_tariffs_or_publishes_unrounded_prices(target):
    p, _, row=fixture();row['target']=target;now=datetime.now(timezone.utc)
    with pytest.raises(ValueError):
        decide(p,row,now=now,expires=now+timedelta(hours=1))


def test_expired_unapplied_quote_requires_new_verification():
    p, _, row=fixture();now=datetime.now(timezone.utc)
    with pytest.raises(ValueError,match='expired'):
        decide(p,row,now=now,expires=now-timedelta(seconds=1))


def test_startup_publication_waits_for_database_and_migrations():
    from pathlib import Path
    source=(Path(__file__).resolve().parents[1]/'deploy/entrypoint.sh').read_text()
    command='as_app python -m scripts.apply_owner_locked_prices --apply'
    assert source.count(command)==1
    assert source.index('as_app alembic upgrade head') < source.index(command)
    assert source.index(command) < source.index('if [ -n "$TELEGRAM_BOT_TOKEN" ]')


def test_native_private_tariff_mismatch_cannot_be_republished_from_stale_site_value():
    _, _, row=fixture();row['_private_super']='650'
    types=dict(wholesale='opt',retail='retail',super_wholesale='private')
    current={('native-guid','opt'):{'Цена':700},('native-guid','retail'):{'Цена':840},
             ('native-guid','private'):{'Цена':650}}
    assert native_prices_allowed(row,current,types)
    current[('native-guid','private')]={'Цена':620}
    assert not native_prices_allowed(row,current,types)


def test_legacy_null_tier_flags_inherit_global_protection_without_being_rewritten():
    p,mp,row=fixture();p.wholesale_locked=None;p.retail_locked=None
    now=datetime.now(timezone.utc)
    assert decide(p,row,now=now,expires=now+timedelta(hours=1))=='update'
    set_selling_prices(p,mp,row)
    assert p.prices_locked is True and p.wholesale_locked is None and p.retail_locked is None


def test_finite_batches_have_separate_completion_markers_and_bound_identities():
    import json
    from scripts.apply_owner_locked_prices import BATCHES
    assert set(BATCHES) == {'locked', 'kelai-fhd'}
    assert len({v[3] for v in BATCHES.values()}) == 2
    for path, approval, count, prefix in BATCHES.values():
        manifest = json.loads(path.read_text())
        assert manifest['approval'] == approval
        rows = manifest['items']
        assert len(rows) == len({r['id'] for r in rows}) == len({r['sku'] for r in rows}) == count
        assert prefix and all('purchase' not in r and '_private_super' not in r for r in rows)
    source = (path.parents[1] / 'deploy/entrypoint.sh').read_text()
    command = 'as_app python -m scripts.apply_owner_locked_prices --batch kelai-fhd --apply'
    assert source.count(command) == 1
    assert source.index('as_app alembic upgrade head') < source.index(command)
