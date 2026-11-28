"""Build a review-only, approved-OPT CSV from a supplier/1C price export.

The output is for the existing signed admin preview/import, NEVER an automatic
database or 1C update. No credentials or live endpoints are used.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook


REQUIRED_COLUMNS = {
    "Артикул": 0,
    "Наименование": 1,
    "Столбец1": 2,
    "ОПТ, ₽": 4,
    "Столбец2": 5,
    "Столбец3": 6,
}
MAX_FILE_BYTES = 20 * 1024 * 1024


@dataclass(frozen=True)
class ManualPrice:
    source_row: int
    sku: str
    name: str
    old_opt: Decimal | None
    approved_opt: Decimal
    source_column: str
    reason: str


def _money(value: object, row: int, column: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Строка {row}: в {column} нет рублёвой цены")
    if isinstance(value, str):
        value = value.replace("\u00a0", "").replace(" ", "").replace(",", ".").strip()
        if not value or "%" in value or value.startswith("="):
            raise ValueError(f"Строка {row}: {column} не является рублёвой ценой")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Строка {row}: некорректная цена в {column}") from exc
    if not amount.is_finite() or amount < 10 or amount > 99_999_999 or amount != amount.to_integral_value():
        raise ValueError(f"Строка {row}: {column} должна содержать целую цену в рублях (>= 10)")
    return amount


def choose_manual_opt(second: object, third: object, *, third_format: str = "General",
                      row: int = 0) -> tuple[Decimal, str, str]:
    """Column 3 wins if it is an actual RUB price; percentages/blanks fall back to 2.

    Excel percentage cells can store 1.025 for 102.5%. Values below 10 without
    a currency format are *not* trusted as ruble prices. Such ambiguous values
    take the documented column-2 fallback, avoiding a 1-ruble wholesale price.
    """
    if third is None or str(third).strip() == "":
        return _money(second, row, "Столбец2"), "Столбец2", "Столбец3 пуст"
    if isinstance(third, str) and "%" in third:
        return _money(second, row, "Столбец2"), "Столбец2", "Столбец3 содержит процент"
    if "%" in (third_format or ""):
        return _money(second, row, "Столбец2"), "Столбец2", "Процентный формат Столбец3"
    if isinstance(third, bool):
        raise ValueError(f"Строка {row}: в Столбец3 логическое значение")
    if isinstance(third, (int, float, Decimal)):
        try:
            amount = Decimal(str(third))
        except InvalidOperation as exc:
            raise ValueError(f"Строка {row}: некорректное число в Столбец3") from exc
        if not amount.is_finite():
            raise ValueError(f"Строка {row}: неконечное число в Столбец3")
        if 0 < amount < 10:
            return _money(second, row, "Столбец2"), "Столбец2", "Столбец3 содержит коэффициент вместо рублей"
    return _money(third, row, "Столбец3"), "Столбец3", "Цена в рублях"


def extract_manual_prices(source: Path) -> list[ManualPrice]:
    if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("Исходный файл отсутствует или превышает 20 МБ")
    if source.suffix.lower() != ".xlsx":
        raise ValueError("Ожидается файл .xlsx")
    book = load_workbook(source, read_only=True, data_only=False, keep_links=False)
    try:
        if "Прайс все товары" not in book.sheetnames:
            raise ValueError("Не найден лист «Прайс все товары»")
        sheet = book["Прайс все товары"]
        cells = sheet.iter_rows(max_col=7)
        try:
            header = next(cells)
        except StopIteration as exc:
            raise ValueError("Пустая таблица") from exc
        for name, index in REQUIRED_COLUMNS.items():
            if str(header[index].value or "").strip() != name:
                raise ValueError(f"Неверный заголовок {name}: структура выгрузки изменилась")
        results, seen = [], set()
        for rownum, row in enumerate(cells, start=2):
            flag = str(row[2].value or "").strip().casefold()
            if flag != "вручную":
                continue
            raw_sku = row[0].value
            if not isinstance(raw_sku, str) or not raw_sku.strip():
                raise ValueError(f"Строка {rownum}: артикул должен быть текстом с сохранением ведущих нулей")
            sku = raw_sku.strip()
            if sku in seen:
                raise ValueError(f"Строка {rownum}: повторный артикул {sku}")
            seen.add(sku)
            opt, column, reason = choose_manual_opt(
                row[5].value, row[6].value,
                third_format=row[6].number_format or "General", row=rownum,
            )
            old = _money(row[4].value, rownum, "ОПТ, ₽") if row[4].value is not None else None
            results.append(ManualPrice(rownum, sku, str(row[1].value or ""), old, opt, column, reason))
        if not results:
            raise ValueError("Не найдено строк с признаком «вручную»")
        return results
    finally:
        book.close()


def export_review(prices: list[ManualPrice], output: Path, report: Path) -> None:
    if output.resolve() == report.resolve():
        raise ValueError("Файл импорта и отчёт должны быть разными")
    output.parent.mkdir(parents=True, exist_ok=True)
    report.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Артикул", "Утверждённый ОПТ"])
        writer.writerows((p.sku, str(p.approved_opt)) for p in prices)
    with report.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Строка", "Артикул", "Наименование", "Старый ОПТ", "Утверждённый ОПТ",
                         "Источник", "Основание", "Установить замок", "Требует сверки с 1С"])
        writer.writerows((p.source_row, p.sku,
                          ("'" + p.name if p.name[:1] in ("=", "+", "-", "@") else p.name),
                          str(p.old_opt) if p.old_opt is not None else "", str(p.approved_opt),
                          p.source_column, p.reason, "ДА", "ДА") for p in prices)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    prices = extract_manual_prices(args.input)
    export_review(prices, args.output, args.report)
    print(f"Подготовлено {len(prices)} ручных цен. Изменений в БД/1С нет.")


if __name__ == "__main__":
    main()
