from decimal import Decimal as D
from types import SimpleNamespace
from app.services.competitive_pricing import (
    target_price,
    locked,
    source_for,
    comparable,
)


def test_owner_policy_uses_parity_for_loss_and_preserves_cheaper_prices():
    assert target_price(D(980), D(680), D(500)) == (D(610), "market")
    assert target_price(D(980), D(680), D(650)) == (D(680), "market")
    assert target_price(D(980), D(680), D(700)) == (D(680), "loss")
    assert target_price(D(580), D(680), D(500)) == (D(580), "already_lower")
    assert target_price(D(980), D(680), None) == (D(680), "market_unknown_cost")


def test_sota_priority_and_exact_two_decimal_price():
    assert source_for("Дисплей Soft OLED (SERVICE PACK)", verified_sp=True) == "sota"
    assert target_price(D(980), D("666.50"), None, direct=True) == (D("660"), "sota")
    assert source_for("Защитное стекло (SP)", verified_sp=True) == "excluded"
    assert source_for("Дисплей iPhone 13 Soft OLED DD") == "ml-mos"
    assert source_for("Дисплей iPhone 13 Hard OLED GX") == "ml-mos"


def test_independent_unlock_preserves_other_legacy_lock():
    product = SimpleNamespace(
        prices_locked=True, wholesale_locked=False, retail_locked=None
    )
    assert not locked(product, "wholesale")
    assert locked(product, "retail")


def test_oled_and_frame_variants_stay_distinct():
    assert not comparable(
        "Дисплей iPhone 12 Soft OLED DD", "Дисплей iPhone 12 Hard OLED DD"
    )
    assert not comparable(
        "Дисплей Samsung A127F в рамке OR", "Дисплей Samsung A127F без рамки OR"
    )


def test_refurbishment_and_ic_transfer_do_not_disappear_in_matching():
    assert not comparable(
        "Дисплей iPhone 11 OR", "Дисплей iPhone 11 OR заменено стекло"
    )
    assert not comparable(
        "Дисплей iPhone 12 Soft OLED", "Дисплей iPhone 12 Soft OLED с привязкой"
    )


def test_fractional_selling_prices_are_rejected_at_1c_boundary():
    import pytest
    from app.services.onec_odata import changed_price_rows

    with pytest.raises(ValueError):
        changed_price_rows(
            [{"id": "g", "wholesale": D("666.50")}], {"wholesale": "opt"}, {}, "rub"
        )


def test_prices_are_tens_and_cost_gate_checks_the_rounded_amount():
    from app.services.pricing import buyer_prices
    from app.routers.feed import _positive_price

    assert target_price(D(900), D(685), D(684)) == (D(680), "loss")
    assert target_price(D(900), D(685), D(675)) == (D(680), "market")
    mp = SimpleNamespace(
        our_base=D(900),
        our_opt=D(685),
        our_super_opt=None,
        competitive_exact_opt=True,
        competitive_exact_retail=False,
    )
    assert buyer_prices(mp, True, authenticated=True)["price"] == D(690)
    assert _positive_price(D(685)) == D(690)


def test_original_name_is_restored_only_for_verified_guid_and_unchanged_display(
    monkeypatch,
):
    from scripts import run_competitive_prices as worker

    monkeypatch.setattr(
        worker,
        "original_names",
        lambda: {
            "g": {"display": "Дисплей OR (SP)", "original": "Дисплей OR100% (SP)"}
        },
    )
    assert (
        worker.full_name(SimpleNamespace(onec_id="g", name="Дисплей OR (SP)"))
        == "Дисплей OR100% (SP)"
    )
    assert (
        worker.full_name(SimpleNamespace(onec_id="g", name="Другая деталь"))
        == "Другая деталь"
    )
    assert (
        worker.full_name(SimpleNamespace(onec_id="another", name="Дисплей OR (SP)"))
        == "Дисплей OR (SP)"
    )


def test_back_glass_matches_added_model_codes_and_keeps_premium_separate():
    from app.services.competitive_pricing import Offers, candidates

    product = SimpleNamespace(
        name="Задняя крышка для iPhone 12 (Черный) - с широким вырезом",
        onec_id="test",
        sku="test",
    )
    rows = [
        dict(
            article="standard",
            vendor="Moba",
            name="Задняя крышка для iPhone 12 (A2403) Черный (стекло, широкий вырез под камеру, логотип)",
        ),
        dict(
            article="premium",
            vendor="Moba",
            name="Задняя крышка для iPhone 12 (A2403) Черный (стекло, монолит, широкий вырез под камеру, логотип) - Премиум",
        ),
    ]
    found = candidates(product, Offers(rows), {})
    assert [x["article"] for x in found] == ["standard"]


def test_framed_touch_assembly_matches_explicit_frame_and_never_unframed():
    from app.services.competitive_pricing import Offers, candidates

    product = SimpleNamespace(
        name="Дисплей в сборе с тачскрином для Xiaomi Redmi 13 4G (Черный) - в рамке OR",
        onec_id="test", sku="test",
    )
    row = dict(article="framed", vendor="Moba", name="Дисплей для Xiaomi Redmi 13 4G (24040RN64Y/2404ARN45A) модуль с рамкой Черный - OR (Full HD, 300 Кд/м², 90 Гц)")
    assert [x["article"] for x in candidates(product, Offers([row]), {})] == ["framed"]
    unframed = dict(row, article="unframed", name=row["name"].replace("модуль с рамкой", "без рамки"))
    assert not candidates(product, Offers([unframed]), {})
    assert not candidates(product, Offers([dict(row, name=row["name"].replace("Redmi 13", "Redmi Note 13"))]), {})


def test_explicit_refresh_rate_requires_the_same_supplier_rate():
    assert not comparable("Дисплей iPhone 16 Pro Max in-cell Премиум 120Гц", "Дисплей iPhone 16 Pro Max in-cell Премиум 60Гц")
    assert not comparable("Дисплей iPhone 16 Pro Max in-cell Премиум 120Гц", "Дисплей iPhone 16 Pro Max in-cell Премиум")


def test_additional_compatible_device_codes_do_not_change_a_confirmed_code():
    assert comparable('Дисплей Infinix Note 40 Pro 4G (X6850) - OR',
                      'Дисплей Infinix Note 40 Pro 4G/40 Pro+ 5G (X6850/X6851) - OR')
    assert not comparable('Дисплей Infinix Note 40 Pro 4G (X6850) - OR',
                          'Дисплей Infinix Note 40 Pro+ 5G (X6851) - OR')


def test_solins_matches_line_and_usable_volume_preserving_manufacturer():
    from app.services.competitive_pricing import Offers, candidates
    p = SimpleNamespace(sku='ours', onec_id='guid', name='Solins FLUX OFF аэрозоль - 400 мл (520 мл) (очиститель от флюса)')
    row = dict(article='solins', vendor='Moba', name='Спрей-очиститель Solins FLUX-OFF (400 мл) - заменяет изопропиловый спирт')
    assert candidates(p, Offers([row]), {}) == [row]
    assert not candidates(p, Offers([dict(row, name=row['name'].replace('Solins', 'CopyClean'))]), {})
    assert not candidates(p, Offers([dict(row, name=row['name'].replace('400 мл', '200 мл'))]), {})


def test_ios_version_is_not_a_conflicting_device_part_number():
    assert comparable('Аккумулятор для iPhone 13 - Ориг (с привязкой iOS26)',
                      'Аккумулятор для iPhone 13 (A2633) - Battery Collection с верификацией')


def test_original_grade_and_exact_device_code_allow_added_native_panel_detail():
    assert comparable('Дисплей Redmi Note 13 Pro 4G (23117RA68G) - OR',
                      'Дисплей Redmi Note 13 Pro 4G (23117RA68G) - OR OLED')
    assert not comparable('Дисплей Redmi Note 13 Pro 4G (23117RA68G) - OR',
                          'Дисплей Redmi Note 13 Pro 4G (23117RA68G) - OR Hard OLED')
    assert not comparable('Дисплей Redmi Note 13 Pro 4G (23117RA68G) - OR',
                          'Дисплей Redmi Note 13 Pro 4G (23117RA68G) - OEM OLED')


def test_gold_back_cover_synonym_keeps_the_model_and_quality():
    from app.services.competitive_pricing import Offers, candidates

    product = SimpleNamespace(name="Задняя крышка для iPhone 13 Pro Max (Золотой) - с широким вырезом", onec_id="test", sku="test")
    row = dict(article="gold", vendor="Moba", name="Задняя крышка для iPhone 13 Pro Max (A2645) Золото (стекло, широкий вырез под камеру, логотип)")
    assert [x["article"] for x in candidates(product, Offers([row]), {})] == ["gold"]
    assert not candidates(product, Offers([dict(row, name=row["name"].replace("Золото", "Черный"))]), {})


def test_missing_cost_does_not_raise_a_cheaper_price_or_invent_a_margin():
    assert target_price(D(500), D(680), None) == (D(500), "already_lower")
    assert target_price(None, D(685), None) == (D(680), "market_unknown_cost")
    assert target_price(D(500), D(680), D(800)) == (D(500), "already_lower")


def test_profi_cover_wording_keeps_model_colour_quality_and_camera_cutout():
    from app.services.competitive_pricing import Offers, candidates
    product = SimpleNamespace(name='Задняя крышка для iPhone 14 Pro Max (Белый) - с широким вырезом',onec_id='test',sku='test')
    offer = dict(article='profi-white',vendor='Профи',name='Задняя крышка (стекло корпуса) для iPhone 14 Pro Max (A2895) белая (логотип, широкий вырез под камеру)')
    assert candidates(product, Offers([offer]), {}) == [offer]
    for wrong in [offer['name'].replace('белая','черная'),offer['name'].replace('широкий','узкий'),offer['name'].replace('14 Pro Max','14 Pro'),offer['name']+' Премиум']:
        assert not candidates(product, Offers([dict(offer,name=wrong)]), {})
    body=SimpleNamespace(name='Корпус для iPhone 14 Pro Max (Белый)',onec_id='test',sku='test')
    assert not candidates(body,Offers([offer]),{})


def test_confirmed_graphite_colour_is_scoped_to_iphone_13_pro_covers():
    from app.services.competitive_pricing import Offers, candidates
    for model, code in [('13 Pro', 'A2640'), ('13 Pro Max', 'A2645')]:
        product = SimpleNamespace(name=f'Задняя крышка для iPhone {model} (Черный) - с широким вырезом', onec_id='test', sku='test')
        offer = dict(article='graphite', vendor='Профи', name=f'Задняя крышка (стекло корпуса) для iPhone {model} ({code}) графитовая (логотип, широкий вырез под камеру)')
        assert candidates(product, Offers([offer]), {}) == [offer]
        for wrong in [offer['name'].replace('графитовая', 'синяя'), offer['name'].replace('широкий', 'узкий'), offer['name'] + ' Премиум', offer['name'].replace(model, '12 Pro')]:
            assert not candidates(product, Offers([dict(offer, name=wrong)]), {})
    product.name = 'Задняя крышка для iPhone 12 Pro (Черный) - с широким вырезом'
    assert not candidates(product, Offers([dict(offer, name=offer['name'].replace('13 Pro Max', '12 Pro'))]), {})
    product.name = 'Корпус для iPhone 13 Pro Max (Черный)'
    assert not candidates(product, Offers([offer]), {})


def test_spreadsheet_supplier_alias_cannot_change_pro_max_to_pro():
    from app.services.competitive_pricing import Offers, candidates
    product = SimpleNamespace(name='Задняя крышка для iPhone 13 Pro Max (Черный) - Премиум', onec_id='test', sku='2000000018294')
    wrong = 'Задняя крышка для iPhone 13 Pro Серый (стекло, узкий вырез под камеру, логотип) - Премиум'
    offer = dict(article='wrong-pro', vendor='Moba', name=wrong)
    assert not candidates(product, Offers([offer]), {'moba_name': wrong})


def test_ml_required_discount_is_applied_without_cost_or_below_cost_and_keeps_cheaper_price():
    assert target_price(None,D(2350),None,discount_required=True)==(D(2110),'market_unknown_cost')
    assert target_price(D(2500),D(2350),D(2200),discount_required=True)==(D(2110),'loss')
    assert target_price(D(2000),D(2350),D(2200),discount_required=True)==(D(2000),'already_lower')


def test_required_discount_never_publishes_zero_after_rounding():
    assert target_price(None,D(10),None,discount_required=True)==(None,'rounding_below_minimum')


def test_housing_supplier_added_device_code_preserves_sim_colour_model_and_quality():
    from app.services.competitive_pricing import Offers,candidates
    p=SimpleNamespace(name='Корпус для iPhone 12 (1 Sim) Белый - Премиум',onec_id='g',sku='s')
    q=dict(article='body',vendor='Moba',name='Корпус для iPhone 12 (A2403) (1 Sim) Белый - Премиум')
    assert candidates(p,Offers([q]),{})==[q]
    for bad in [q['name'].replace('1 Sim','2 Sim'),q['name'].replace('Белый','Черный'),q['name'].replace('12','12 Pro'),q['name'].replace('Премиум','OEM')]:
        assert not candidates(p,Offers([dict(q,name=bad)]),{})
    p.name=p.name.replace('Премиум','OEM')
    assert not candidates(p,Offers([q]),{})


def test_isopropanol_requires_same_concentration_absolute_grade_packaging_and_volume():
    from app.services.competitive_pricing import Offers,candidates
    p=SimpleNamespace(name='Изопропанол абсолютированный -99,7 % , бутылка ПЭТ - 0,1л , ГОСТ 9805-84',onec_id='g',sku='s')
    q=dict(article='iso',vendor='Профи',name='Растворитель изопропиловый спирт, изопропанол абсолютированный -99,7 % , бутылка ПЭТ - 0,1л')
    assert candidates(p,Offers([q]),{})==[q]
    for bad in [q['name'].replace('99,7','99,0'),q['name'].replace('0,1л','0,5л'),q['name'].replace('абсолютированный','технический'),q['name'].replace('ПЭТ','стекло')]:
        assert not candidates(p,Offers([dict(q,name=bad)]),{})


def test_ml_binding_wording_preserves_binding_condition_and_brand():
    from app.services.competitive_pricing import Offers,candidates
    p=SimpleNamespace(name='Дисплей в сборе с тачскрином для iPhone 13 Pro (Черный) - Soft OLED (с привязкой) (120Гц) DD',onec_id='g',sku='s')
    q=dict(article='dd-bound',vendor='ML-MOS',name='Дисплей в сборе с тачскрином для iPhone 13 Pro (Черный) - DD Soft OLED 120 Hz (Под привязку Orig)')
    assert candidates(p,Offers([q]),{})==[q]
    assert not candidates(p,Offers([dict(q,name=q['name'].replace(' (Под привязку Orig)',''))]),{})
    assert not candidates(p,Offers([dict(q,name=q['name'].replace('120 Hz','60 Hz'))]),{})
