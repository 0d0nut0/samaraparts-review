"""Do not confuse similar descriptions or public OPT with verified cost."""
import csv

import pytest

from scripts.poisk123_match_review import (
    compare, feed_entries, model_of, part_type_of, review_status, write_csv,
)


def offer_xml():
    return """<?xml version="1.0" encoding="utf-8"?>
    <yml_catalog><shop><offers>
      <offer id="1"><vendorCode>2000000049076</vendorCode>
        <name>Дисплей iPhone 13 Pro Max SOFT OLED с привязкой 120Гц</name>
        <price>5550.00</price>
        <param name="Оптовая цена">4620.00</param></offer>
      <offer id="2"><vendorCode>13pro</vendorCode>
        <name>Дисплей iPhone 13 Pro SOFT OLED с привязкой 120Гц</name>
        <price>4600.00</price><param name="Оптовая цена">3900</param></offer>
    </offers></shop></yml_catalog>""".encode("utf-8")


def market(name, opt, *, vendor="Профи", scope="samara_local", binding=None, panel=None, brand=None):
    from scripts.poisk123_snapshot import quality, quality_brand
    q_panel, q_binding = quality(name)
    return dict(name=name, vendor=vendor, wholesale_rub=opt, retail_rub="4700",
                technology=panel or q_panel, binding=binding or q_binding,
                quality_brand=brand or quality_brand(name),
                fulfillment_scope=scope, stock_text="Да",
                offer_link="https://poisk123.ru/buy/160/5607272/2284/",
                observed_utc="2026-11-18T09:00:00+00:00")


def test_distinguishes_iphone_model_variants_and_multidevice_lists():
    assert model_of("Дисплей iPhone 13 Pro Max") == "iphone 13 pro max"
    assert model_of("Дисплей iPhone 13 Pro") == "iphone 13 pro"
    assert model_of("iPhone 13 Pro/iPhone 13 Pro Max") is None
    assert model_of("Samsung Galaxy S23 Ultra аккумулятор") == "samsung s23 ultra"
    assert part_type_of("Аккумулятор iPhone 13 Pro Max") == "battery"
    assert part_type_of("Дисплей iPhone 13 Pro Max") == "display"


def test_matching_is_review_only_even_with_same_120hz_claim_and_market_price():
    row = market("Дисплей iPhone 13 Pro Max DD Soft OLED 120 Гц с привязкой",
                 "3990")
    results = compare(feed_entries(offer_xml()), [row],
                      checked_utc="2026-11-18T10:00:00+00:00")
    assert len(results) == 1
    assert results[0]["parts_sku"] == "2000000049076"
    assert results[0]["parts_opt_rub"] == "4620.00"
    assert results[0]["market_opt_rub"] == "3990"
    assert results[0]["opt_difference_rub"] == "630.00"
    assert results[0]["comparison_status"] == "VERIFY_BRAND"
    assert results[0]["requires_verified_1c_purchase"] == "YES"
    assert results[0]["publication_status"] == "REVIEW_ONLY"


def test_transfer_ic_is_not_comparable_to_preverified_screen():
    row = market("Дисплей iPhone 13 Pro Max DD Soft OLED 120Гц площадка под IC",
                 "3440")
    results = compare(feed_entries(offer_xml()), [row],
                      checked_utc="2026-11-18T10:00:00+00:00")
    assert len(results) == 1
    assert results[0]["comparison_status"] == "INCOMPATIBLE_BINDING"
    assert results[0]["opt_difference_rub"] == ""


def test_hard_oled_and_different_model_are_not_offered_as_alternatives():
    rows = [
        market("Дисплей iPhone 13 Pro Max DD Hard OLED с привязкой", "3000"),
        market("Дисплей iPhone 14 Pro Max DD Soft OLED с привязкой", "3000"),
    ]
    result = compare(feed_entries(offer_xml()), rows,
                     checked_utc="2026-11-18T10:00:00+00:00")
    assert result == []


def test_remote_delivery_is_separate_and_csv_safe(tmp_path):
    row = market("Дисплей iPhone 13 Pro Max DD Soft OLED с привязкой",
                 "4200", scope="delivery_other_city", vendor="=SUM(1,2)")
    results = compare(feed_entries(offer_xml()), [row],
                      checked_utc="2026-11-18T10:00:00+00:00")
    assert len(results) == 1
    assert results[0]["market_scope"] == "delivery_other_city"
    file = tmp_path / "review.csv"
    write_csv(results, file)
    with file.open(encoding="utf-8-sig", newline="") as stream:
        saved = list(csv.DictReader(stream, delimiter=";"))
    assert saved[0]["market_vendor"].startswith("'=SUM")
    with pytest.raises(FileExistsError):
        write_csv(results, file)
