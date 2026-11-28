"""Offline tests: REMAX invoice must not silently mutate 1C or guess SKU/stock."""
from decimal import Decimal
from pathlib import Path

import pytest

from scripts.reconcile_remax_invoice import (
    csv_safe, models, money, read_catalogue, read_invoice, reconcile,
)


INVOICE = Path(__file__).resolve().parents[1] / "data/imports/remax_glass_2026-10-05.csv"


def catalogue_row(sku, name, cost="125.00", guid="guid-test"):
    return {
        "Артикул": sku, "Ид 1С": guid,
        "Наименование": name, "Закупка": cost,
    }


def test_invoice_totals_and_privacy_separate():
    entries = read_invoice(INVOICE)
    assert len(entries) == 44
    assert sum(r["qty"] for r in entries) == 443
    assert sum((r["qty"] * r["cost"] for r in entries), Decimal(0)) == Decimal("92975")
    privacy = [r for r in entries if r["privacy"]]
    assert len(privacy) == 12
    assert sum(r["qty"] for r in privacy) == 120


def test_model_set_normalization_and_strict_validation():
    assert models("iPhone 13/13 Pro/14") == models("iPhone 14/13/13 Pro (6.1)")
    assert models("iPhone 15 Pro Max (6.7)") == ("15promax",)
    assert models("iPhone 16 Pro/17 (6.3)") == ("16pro", "17")
    with pytest.raises(ValueError):
        models("Samsung Galaxy S24")
    with pytest.raises(ValueError):
        models("iPhone 14/14")


def test_reconcile_privacy_exact_and_cost_difference():
    entries = read_invoice(INVOICE)
    regular = next(r for r in entries if r["series"] == "GL-27" and not r["privacy"] and r["devices"] == ("15promax",))
    private = next(r for r in entries if r["series"] == "GL-27" and r["privacy"] and r["devices"] == ("15promax",))
    catalogue = {
        ("GL-27", False, ("15promax",)): [
            catalogue_row("SKU-CLEAR", "Стекло Remax GL-27 для iPhone 15 Pro Max", "125", "guid-clear")
        ],
        ("GL-27", True, ("15promax",)): [
            catalogue_row("SKU-PRIVACY", "Стекло антишпион Remax GL-27 для iPhone 15 Pro Max", "175", "guid-privacy")
        ],
    }
    result = reconcile([regular, private], catalogue)
    assert [x["SKU 1С"] for x in result] == ["SKU-CLEAR", "SKU-PRIVACY"]
    assert all(x["Статус"] == "КАНДИДАТ_ТРЕБУЕТ_ПРОВЕРКИ_ПРИХОДА" for x in result)
    assert all(x["Склад"] == "НЕ ПРОВЕРЕН" for x in result)
    assert all(x["Проведение прихода"] == "НЕ ПРОВЕРЕНО" for x in result)
    catalogue[("GL-27", True, ("15promax",))][0]["Закупка"] = "200"
    mismatch = reconcile([private], catalogue)
    assert mismatch[0]["Статус"] == "РАСХОЖДЕНИЕ_ЗАКУПКИ"


def test_ambiguous_or_unmapped_never_auto_selected():
    entry = read_invoice(INVOICE)[0]
    key = (entry["series"], entry["privacy"], entry["devices"])
    duplicates = {
        key: [
            catalogue_row("SKU-A", "Remax GL-27 Privacy for iPhone 17 Pro Max", "175", "guid-a"),
            catalogue_row("SKU-B", "Remax Medicine GL-27 Privacy for iPhone 17 Pro Max", "175", "guid-b"),
        ]
    }
    result = reconcile([entry], duplicates)
    assert result[0]["Статус"] == "НЕОДНОЗНАЧНО_НЕСКОЛЬКО_SKU"
    assert not result[0]["GUID 1С"]
    assert reconcile([entry], {})[0]["Статус"] == "НЕТ_ОДНОЗНАЧНОГО_СОВПАДЕНИЯ"


def test_catalogue_parsing_requires_series_privacy_and_model(tmp_path):
    path = tmp_path / "catalogue.csv"
    path.write_text(
        "Артикул;Ид 1С;Наименование;Закупка\n"
        "P;gp;Защитное стекло антишпион Remax GL-27 для iPhone 15/16 (Черный);175\n"
        "N;gn;Защитное стекло Remax GL-27 для iPhone 15/16 (Черный);125\n"
        "X;gx;Remax GL-27 для Samsung S24;125\n",
        encoding="utf-8-sig",
    )
    catalogue = read_catalogue(path)
    key = ("GL-27", True, ("15", "16"))
    assert len(catalogue[key]) == 1
    assert catalogue[key][0]["Артикул"] == "P"
    assert catalogue[("GL-27", False, ("15", "16"))][0]["Артикул"] == "N"
    assert sum(map(len, catalogue.values())) == 2


def test_report_cells_escape_spreadsheet_formulas():
    assert csv_safe("=HYPERLINK(\"evil\")").startswith("'")
    assert csv_safe("+cmd").startswith("'")
    assert csv_safe("обычное наименование") == "обычное наименование"


def test_duplicate_guid_across_different_skus_keeps_price_issue():
    first, second = read_invoice(INVOICE)[:2]
    k1 = (first["series"], first["privacy"], first["devices"])
    k2 = (second["series"], second["privacy"], second["devices"])
    catalogue = {
        k1: [catalogue_row("SKU-A", "Remax GL-27 Privacy for iPhone 17 Pro Max", "175", "SAME-GUID")],
        k2: [catalogue_row("SKU-B", "Remax GL-27 Privacy for iPhone 17 Pro", "199", "SAME-GUID")],
    }
    rows = reconcile([first, second], catalogue)
    assert all("ОДИН_GUID_НА_НЕСКОЛЬКО_СТРОК" in r["Статус"] for r in rows)
    assert "РАСХОЖДЕНИЕ_ЗАКУПКИ" in rows[1]["Статус"]


def test_privacy_synonyms_and_ambiguous_series_are_not_auto_matched(tmp_path):
    path = tmp_path / "catalogue.csv"
    path.write_text(
        "Артикул;Ид 1С;Наименование;Закупка\n"
        "P1;g1;Стекло анти-шпион Remax GL-27 для iPhone 15;175\n"
        "P2;g2;Стекло Anti Spy Remax GL-27 for iPhone 16;175\n"
        "P3;g3;Стекло приватное Remax GL-27 для iPhone 17;175\n"
        "AMB;g4;Стекло Remax GL-27/GL-83 для iPhone 14;175\n"
        "UNKNOWN;g5;Стекло Spyware Remax GL-27 для iPhone 18;175\n"
        "WRONG;g6;Стекло Remax GL-270 для iPhone 19;175\n",
        encoding="utf-8-sig",
    )
    catalogue = read_catalogue(path)
    assert catalogue[("GL-27", True, ("15",))][0]["Артикул"] == "P1"
    assert catalogue[("GL-27", True, ("16",))][0]["Артикул"] == "P2"
    assert catalogue[("GL-27", True, ("17",))][0]["Артикул"] == "P3"
    assert sum(map(len, catalogue.values())) == 3


def test_nbsp_purchase_price_and_subset_device_do_not_match():
    assert money("1\u00a0250,00", field="purchase") == Decimal(1250)
    assert money("1\u202f250,00", field="purchase") == Decimal(1250)
    entry = next(r for r in read_invoice(INVOICE) if r["devices"] == ("15", "16"))
    wrong = ("GL-27", entry["privacy"], ("15",))
    assert reconcile([entry], {wrong: [catalogue_row("X", "Remax GL-27 для iPhone 15", "125")]})[0]["Статус"] == "НЕТ_ОДНОЗНАЧНОГО_СОВПАДЕНИЯ"
