"""Read-only REMAX invoice-to-current-1C-catalogue reconciliation.

This tool NEVER writes to 1C, site databases or inventory. A catalogue GUID
and matching purchase cost DO NOT prove receipt posting or available stock.
Only exact series + Privacy flag + set of iPhone models are auto-candidates;
duplicate, missing and cost-mismatched records require manual review.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path


SERIES_PATTERN = re.compile(r"(?<![a-z0-9])gl\s*[- ]?\s*(27|83|86)\b", re.I)
IPHONE_PATTERN = re.compile(r"(?:\b(?:для|for)\s+)?(?:apple\s*)?i(?:phone|ph)\s*", re.I)
DEVICE_PATTERN = re.compile(r"^\s*(?:\d{1,2})\s*(?:mini|plus|pro\s*max|pro)?\s*$", re.I)
REPORT_COLUMNS = (
    "Строка накладной", "Серия", "Privacy", "Модели", "Кол-во накладная",
    "Закупка накладная", "Сумма накладная", "Статус", "SKU 1С", "GUID 1С",
    "Закупка 1С", "Наименование 1С", "Склад", "Проведение прихода",
)


def money(raw: str, *, field: str) -> Decimal:
    try:
        value = Decimal(str(raw).strip().replace(" ", "").replace("\u00a0", "").replace("\u202f", "").replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Некорректно поле {field}") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError(f"Поле {field} должно быть положительным")
    return value


def models(raw: str) -> tuple[str, ...]:
    """Normalize only explicitly listed phone models; never infer aliases."""
    name = str(raw).lower().replace("айфон", "iphone")
    name = re.sub(r"\([^)]*\)", "", name)  # screen inches / colour
    name = IPHONE_PATTERN.sub("", name)
    parts = name.split("/")
    normalized = []
    for part in parts:
        model = re.sub(r"[^a-z0-9]", "", part)
        if not DEVICE_PATTERN.fullmatch(part.replace("-", " ")) or not model:
            raise ValueError(f"Неоднозначная модель: {raw!r}")
        normalized.append(model)
    if not normalized or len(set(normalized)) != len(normalized):
        raise ValueError(f"Повтор или отсутствие моделей: {raw!r}")
    return tuple(sorted(normalized))


def read_invoice(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        expected = {"line", "series", "privacy", "model", "qty", "cost"}
        if not reader.fieldnames or not expected.issubset(reader.fieldnames):
            raise ValueError("Неверные колонки накладной")
        seen_lines, records = set(), []
        for row in reader:
            line = int(row["line"])
            qty = int(row["qty"])
            if line < 1 or line in seen_lines or qty < 1:
                raise ValueError("Повтор строки накладной или неверное количество")
            seen_lines.add(line)
            series = str(row["series"]).strip().upper()
            if series not in {"GL-27", "GL-83", "GL-86"}:
                raise ValueError("Неизвестная серия накладной")
            flag = str(row["privacy"]).strip()
            if flag not in {"0", "1"}:
                raise ValueError("Неверный флаг Privacy")
            cost = money(row["cost"], field=f"закупка строки {line}")
            records.append({
                "line": line, "series": series, "privacy": flag == "1",
                "model": row["model"], "devices": models(row["model"]),
                "qty": qty, "cost": cost,
            })
    if not records:
        raise ValueError("Пустая накладная")
    return sorted(records, key=lambda r: r["line"])


def read_catalogue(path: Path) -> dict[tuple, list[dict]]:
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        required = {"Артикул", "Ид 1С", "Наименование", "Закупка"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError("Неверные колонки экспорта каталога")
        for row in reader:
            name = row["Наименование"]
            if not re.search(r"(?i)remax", name):
                continue
            matches = SERIES_PATTERN.findall(name)
            # Multiple series in one title are ambiguous, never infer the first.
            if len(matches) != 1:
                continue
            iphone = re.search(r"(?i)\b(?:для|for)\s+(?:apple\s*)?i(?:phone|ph)\s*(.*)", name)
            if not iphone:
                continue
            try:
                devices = models(iphone.group(1))
            except ValueError:
                continue  # no guessed model link
            privacy = bool(re.search(r"(?i)анти[- ]?шпион|privacy|anti[- ]?spy|приватн|конфиденц|confidential", name))
            privacy_hint = bool(re.search(r"(?i)шпион|privacy|приват|spy|confiden", name))
            if privacy_hint and not privacy:
                continue  # Unknown privacy wording: never classify as ordinary glass.
            key = (f"GL-{matches[0]}", privacy, devices)
            by_key[key].append(row)
    return by_key


def csv_safe(value: object) -> str:
    s = str(value if value is not None else "")
    # A report may be opened in Excel; never execute formula-like source text.
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else s


def reconcile(invoice: list[dict], catalogue: dict[tuple, list[dict]]) -> list[dict]:
    result = []
    used_skus: Counter = Counter()
    used_guids: Counter = Counter()
    for line in invoice:
        key = (line["series"], line["privacy"], line["devices"])
        candidates = catalogue.get(key, [])
        status = "НЕТ_ОДНОЗНАЧНОГО_СОВПАДЕНИЯ"
        product = None
        if len(candidates) > 1:
            status = "НЕОДНОЗНАЧНО_НЕСКОЛЬКО_SKU"
        elif len(candidates) == 1:
            product = candidates[0]
            sku, guid = product["Артикул"].strip(), product["Ид 1С"].strip()
            if not sku or not guid:
                status = "НЕТ_SKU_ИЛИ_GUID"
            else:
                used_skus[sku] += 1
                used_guids[guid] += 1
                cost = product["Закупка"].strip()
                if not cost:
                    status = "НЕТ_ЗАКУПКИ_В_1С"
                else:
                    try:
                        status = ("КАНДИДАТ_ТРЕБУЕТ_ПРОВЕРКИ_ПРИХОДА"
                                  if money(cost, field="закупка 1С") == line["cost"]
                                  else "РАСХОЖДЕНИЕ_ЗАКУПКИ")
                    except ValueError:
                        status = "НЕКОРРЕКТНАЯ_ЗАКУПКА_1С"
        result.append({
            "Строка накладной": line["line"],
            "Серия": line["series"], "Privacy": "ДА" if line["privacy"] else "НЕТ",
            "Модели": line["model"], "Кол-во накладная": line["qty"],
            "Закупка накладная": str(line["cost"]),
            "Сумма накладная": str(line["qty"] * line["cost"]),
            "Статус": status,
            "SKU 1С": product["Артикул"] if product else "",
            "GUID 1С": product["Ид 1С"] if product else "",
            "Закупка 1С": product["Закупка"] if product else "",
            "Наименование 1С": product["Наименование"] if product else "",
            "Склад": "НЕ ПРОВЕРЕН",
            "Проведение прихода": "НЕ ПРОВЕРЕНО",
        })
    for row in result:
        issues = []
        if row["SKU 1С"] and used_skus[row["SKU 1С"]] > 1:
            issues.append("ОДИН_SKU_НА_НЕСКОЛЬКО_СТРОК")
        if row["GUID 1С"] and used_guids[row["GUID 1С"]] > 1:
            issues.append("ОДИН_GUID_НА_НЕСКОЛЬКО_СТРОК")
        if issues:
            row["Статус"] = " | ".join([*issues, row["Статус"]])
    return result


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--invoice", type=Path, required=True)
    p.add_argument("--catalogue", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--summary", type=Path, required=True)
    p.add_argument("--expect-qty", type=int, default=None)
    p.add_argument("--expect-cost", type=Decimal, default=None)
    args = p.parse_args()
    paths = [x.resolve() for x in (args.invoice, args.catalogue, args.output, args.summary)]
    if len(set(paths)) != 4:
        p.error("Входные и выходные пути не должны совпадать")
    invoice = read_invoice(args.invoice)
    total_qty = sum(row["qty"] for row in invoice)
    total_cost = sum((row["qty"] * row["cost"] for row in invoice), Decimal(0))
    if args.expect_qty is not None and total_qty != args.expect_qty:
        p.error(f"Контроль количества не пройден: {total_qty}")
    if args.expect_cost is not None and total_cost != args.expect_cost:
        p.error(f"Контроль закупочной суммы не пройден: {total_cost}")
    report = reconcile(invoice, read_catalogue(args.catalogue))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REPORT_COLUMNS, delimiter=";", lineterminator="\n")
        w.writeheader()
        for row in report:
            w.writerow({key: csv_safe(value) for key, value in row.items()})
    summary = {
        "invoice_lines": len(invoice), "invoice_qty": total_qty, "invoice_total_cost": str(total_cost),
        "by_status": dict(Counter(row["Статус"] for row in report)),
        "stock_verified": False, "receipt_posted_verified": False,
        "write_performed": False,
        "note": "GUID и закупка не подтверждают остаток или проведённый документ в 1С",
    }
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
