"""The reviewed XLSX-to-manual-price draft must never mutate site or 1C."""
import csv
from decimal import Decimal

import pytest
from openpyxl import Workbook

from scripts.prepare_manual_prices_from_export import (
    choose_manual_opt, extract_manual_prices, export_review,
)

HEADERS = ["Артикул", "Наименование", "Столбец1", "Закупка, ₽",
           "ОПТ, ₽", "Столбец2", "Столбец3"]


@pytest.mark.parametrize("third,fmt,expected,source", [
    (None, "General", 1100, "Столбец2"),
    ("", "General", 1100, "Столбец2"),
    ("33%", "General", 1100, "Столбец2"),
    (1.025, "General", 1100, "Столбец2"),
    (1.025, "0.0%", 1100, "Столбец2"),
    (100, "0%", 1100, "Столбец2"),
    (1550, '#,##0.00 "₽"', 1550, "Столбец3"),
    ("1 450", "General", 1450, "Столбец3"),
])
def test_column_3_preferred_only_for_real_ruble_price(third, fmt, expected, source):
    opt, used, _ = choose_manual_opt(1100, third, third_format=fmt, row=31)
    assert opt == Decimal(expected) and used == source


@pytest.mark.parametrize("second,third", [
    (0, None), (None, "20%"), ("10%", None),
    (1100, "=F2*1.2"), (1100, -25), (1100, float("nan")),
    (1100, 1250.5), (1100, True),
])
def test_invalid_manual_prices_fail_closed(second, third):
    with pytest.raises(ValueError):
        choose_manual_opt(second, third, row=3)


def make_workbook(path, *, duplicated=False, invalid_header=False):
    book = Workbook()
    ws = book.active
    ws.title = "Прайс все товары"
    h = HEADERS.copy()
    if invalid_header:
        h[6] = "Другое поле"
    ws.append(h)
    ws.append(["000123", "REMAX тест", "вручную", 500, 610, 1100, 0.58])
    ws.append(["000124", "Обычный товар", None, None, 900, None, 1090])
    ws.append(["000125", "Ручной с ценой в третьем столбце", "вручную", 800, 1100, 1300, 2000])
    if duplicated:
        ws.append(["000123", "Дубликат", "вручную", 500, 610, 1200, None])
    book.save(path)


def test_conversion_only_manual_with_identity_and_no_cost_override(tmp_path):
    source = tmp_path / "prices.xlsx"
    make_workbook(source)
    prices = extract_manual_prices(source)
    assert [p.sku for p in prices] == ["000123", "000125"]
    assert [p.approved_opt for p in prices] == [Decimal("1100"), Decimal("2000")]
    assert [p.source_column for p in prices] == ["Столбец2", "Столбец3"]
    path = tmp_path / "manual.csv"
    report = tmp_path / "review.csv"
    export_review(prices, path, report)
    with path.open(encoding="utf-8-sig", newline="") as f:
        data = list(csv.DictReader(f, delimiter=";"))
    assert data == [{"Артикул": "000123", "Утверждённый ОПТ": "1100"},
                    {"Артикул": "000125", "Утверждённый ОПТ": "2000"}]
    assert "Закупка" not in path.read_text(encoding="utf-8-sig")
    assert "Установить замок" in report.read_text(encoding="utf-8-sig")


def test_duplicate_sku_is_rejected(tmp_path):
    source = tmp_path / "duplicates.xlsx"
    make_workbook(source, duplicated=True)
    with pytest.raises(ValueError, match="повторный"):
        extract_manual_prices(source)


def test_schema_drift_is_rejected(tmp_path):
    source = tmp_path / "different.xlsx"
    make_workbook(source, invalid_header=True)
    with pytest.raises(ValueError, match="заголовок"):
        extract_manual_prices(source)


def test_does_not_silently_overwrite_same_csv_with_report(tmp_path):
    source = tmp_path / "prices.xlsx"
    make_workbook(source)
    with pytest.raises(ValueError):
        export_review(extract_manual_prices(source), tmp_path / "same.csv", tmp_path / "same.csv")
