from types import SimpleNamespace
from decimal import Decimal as D
from app.services.onec_glass_prices import import_glass_prices, protective_glass


def test_glass_uses_1c_for_open_tier_and_preserves_locked_tier():
    p = SimpleNamespace(price_base=D(210),price_card=D(210),price_opt=D(180),prices_locked=True,
                        wholesale_locked=True,retail_locked=False)
    mp = SimpleNamespace(our_base=D(210),our_card=D(210),our_opt=D(180))
    changes,blocked=import_glass_prices(p,mp,{'retail':D(200),'wholesale':D(170)})
    assert changes=={'retail':'200'} and blocked==['wholesale']
    assert p.price_base==mp.our_base==D(200)
    assert p.price_opt==mp.our_opt==D(180)


def test_repair_camera_glass_is_not_protective_glass():
    assert protective_glass('Защитное стекло Remax GL-83')
    assert not protective_glass('Стекло основной камеры iPhone 13')
