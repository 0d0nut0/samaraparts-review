"""Read-only SKU-by-SKU comparison against a complete, recent Moba snapshot.

Never publishes prices. Name matches are candidates for human review, not
authorizations to link an Moba article or update 1C/site prices.
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook
from app.services.price_matching import PriceMatcher


def _positive(value):
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        num = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return num if num.is_finite() and num > 0 else None


def load_manual_prices(path: Path) -> dict[str, Decimal]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        if not reader.fieldnames or not {"Артикул", "Утверждённый ОПТ"}.issubset(reader.fieldnames):
            raise ValueError("Нужен утверждённый CSV с SKU и ОПТ")
        result = {}
        for row in reader:
            sku = str(row["Артикул"]).strip()
            opt = _positive(row["Утверждённый ОПТ"])
            if not sku or sku in result or opt is None or opt != opt.to_integral_value():
                raise ValueError("Неверный, повторяющийся SKU или ручной ОПТ")
            result[sku] = opt
    return result


def load_site_export(path: Path) -> list[dict]:
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book["Прайс все товары"]
        it = sheet.iter_rows(values_only=True)
        headers = [str(h or "").strip() for h in next(it)]
        required = ("Артикул", "Наименование", "ОПТ, ₽")
        if not all(h in headers for h in required):
            raise ValueError("Неверный формат выгрузки сайта")
        idx = {h: headers.index(h) for h in required}
        result, seen = [], set()
        for row in it:
            sku = str(row[idx["Артикул"]] or "").strip()
            if not sku:
                continue
            if sku in seen:
                raise ValueError("Повтор артикула сайта: "+sku)
            seen.add(sku)
            result.append({"sku":sku,"name":str(row[idx["Наименование"]] or "").strip(),
                           "old_opt":_positive(row[idx["ОПТ, ₽"]])})
        return result
    finally:
        book.close()


def audit_prices(rows: list[dict], supplier: dict, manual: dict[str, Decimal]) -> list[dict]:
    if not supplier.get("complete") or supplier.get("errors"):
        raise ValueError("Снимок Moba неполный или содержит ошибки: сверка запрещена")
    date = datetime.fromisoformat(supplier["fetched_at"].replace("Z","+00:00"))
    if date.tzinfo is None or not datetime.now(timezone.utc)-timedelta(hours=48) <= date <= datetime.now(timezone.utc):
        raise ValueError("Снимок Moba устарел или имеет неверную дату")
    products = supplier.get("products")
    if not isinstance(products,list) or not products:
        raise ValueError("Пустой снимок Moba")
    matcher = PriceMatcher(products)
    report = []
    checked = set()
    for row in rows:
        sku=row["sku"]
        checked.add(sku)
        opt=manual.get(sku,row["old_opt"])
        result=matcher.match({"name":row["name"]})
        candidate=result.product
        green=_positive(candidate.get("discountPrice")) if candidate else None
        retail=_positive(candidate.get("price")) if candidate else None
        if result.reason=="ambiguous":
            status="НЕОДНОЗНАЧНО: требуется ручная связка"
        elif candidate is None:
            status="НЕТ ТОЧНОГО СОВПАДЕНИЯ: не менять цену"
        elif green is None:
            status="НЕТ ЗЕЛЁНОГО ОПТ MOBA: не менять цену"
        elif opt is None:
            status="НЕТ ТЕКУЩЕГО ОПТ: только предложение"
        elif opt == green:
            status="СОВПАДАЕТ"
        else:
            status="РАСХОЖДЕНИЕ: проверка человеком"
        if sku in manual:
            status="РУЧНАЯ / ЗАМОК: " + status
        report.append({
          "Артикул сайта":sku,"Наименование":row["name"],
          "ОПТ из локальной выгрузки":str(row["old_opt"] or ""),
          "ОПТ к сверке":str(opt or ""), "Ручная цена защищена":"ДА" if sku in manual else "НЕТ",
          "Кандидат Moba артикул":str(candidate.get("article","")) if candidate else "",
          "ОПТ Moba discountPrice":str(green or ""),
          "Розница Moba price":str(retail or ""),
          "Разница с Moba":str(opt-green) if opt is not None and green is not None else "",
          "Причина совпадения":result.reason, "Статус":status,
        })
    if set(manual)-checked:
        raise ValueError("Часть ручных SKU не найдена в выгрузке: "+str(len(set(manual)-checked)))
    return report


HEADERS=("Артикул сайта","Наименование","ОПТ из локальной выгрузки",
         "ОПТ к сверке","Ручная цена защищена","Кандидат Moba артикул",
         "ОПТ Moba discountPrice","Розница Moba price","Разница с Moba",
         "Причина совпадения","Статус")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-xlsx",required=True,type=Path)
    parser.add_argument("--moba-json",required=True,type=Path)
    parser.add_argument("--manual-csv",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--summary",required=True,type=Path)
    args=parser.parse_args()
    site=load_site_export(args.site_xlsx)
    supplier=json.loads(args.moba_json.read_text(encoding="utf-8"))
    manual=load_manual_prices(args.manual_csv)
    report=audit_prices(site,supplier,manual)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=HEADERS,delimiter=";",lineterminator="\n")
        w.writeheader();w.writerows(report)
    counters=Counter(r["Статус"] for r in report)
    summary={"total_site":len(site),"manual_locked":len(manual),
             "exact_moba_article_candidates":sum(bool(r["Кандидат Moba артикул"]) for r in report),
             "matched_same_opt":sum("СОВПАДАЕТ" in r["Статус"] for r in report),
             "require_review":sum("РАСХОЖДЕНИЕ" in r["Статус"] for r in report),
             "by_status":dict(counters),
             "note":"Только сверка по названию. Не является утверждённым сопоставлением артикулов и не пишет в 1С."}
    args.summary.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False))


if __name__=="__main__":
    main()
