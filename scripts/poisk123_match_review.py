"""Match public Poisk123 observations to current Parts.Site public feed for review.

This module NEVER reads credentials, writes to 1C, computes a purchase cost,
or publishes prices. Similarity is not proof of product identity.
"""
import argparse
import csv
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET

from scripts.poisk123_snapshot import quality, quality_brand

HEADER = (
    "checked_utc", "parts_sku", "parts_name", "parts_opt_rub",
    "parts_retail_rub", "market_vendor", "market_name",
    "market_opt_rub", "market_retail_rub", "market_scope",
    "market_stock", "market_url", "market_observed_utc",
    "part_type", "model", "parts_brand", "market_brand",
    "parts_panel", "market_panel", "parts_binding", "market_binding",
    "comparison_status", "opt_difference_rub",
    "requires_verified_1c_purchase", "publication_status",
)

IPHONE = re.compile(r"\b(?:iphone|айфон)\s*(\d{1,2}|xr|xs|x)(?:\s*(pro\s*max|pro|plus|mini|max))?(?![\w])", re.I)
SAMSUNG = re.compile(r"\b(?:samsung\s*)?(?:galaxy\s*)?s\s*(2[0-6])\s*(ultra|plus|fe)?\b", re.I)


def model_of(name):
    candidates = set()
    for match in IPHONE.finditer(name):
        variant = re.sub(r"\s+", " ", (match.group(2) or "").strip().lower())
        candidates.add(f"iphone {match.group(1).lower()} {variant}".strip())
    if len(candidates) == 1:
        return next(iter(candidates))
    if candidates:
        return None  # Compatibility lists are not exact product models.
    candidates = set()
    for match in SAMSUNG.finditer(name):
        variant = (match.group(2) or "").lower()
        candidates.add(f"samsung s{match.group(1)} {variant}".strip())
    return next(iter(candidates)) if len(candidates) == 1 else None


def part_type_of(name):
    lowered = name.lower()
    display = bool(re.search(r"диспле|экран|матриц|\blcd\b", lowered))
    battery = bool(re.search(r"аккумулятор|\bакб\b|\bbattery\b|батаре", lowered))
    if display == battery:
        return None  # Ambiguous or unrecognized.
    return "display" if display else "battery"


def money(value):
    raw = str(value or "").strip().replace(" ", "")
    if not raw or raw == "—":
        return None
    try:
        result = Decimal(raw.replace(",", "."))
    except InvalidOperation:
        return None
    return result if result.is_finite() and result > 0 else None


def feed_entries(xml_bytes):
    root = ET.fromstring(xml_bytes)
    rows = []
    for offer in root.findall("./shop/offers/offer"):
        sku = (offer.findtext("vendorCode") or "").strip()
        name = (offer.findtext("name") or "").strip()
        if not sku or not name:
            continue
        retail = money(offer.findtext("price"))
        opt = next((money(param.text) for param in offer.findall("param")
                    if param.attrib.get("name") == "Оптовая цена"), None)
        rows.append(dict(sku=sku, name=name, opt=opt, retail=retail))
    return rows


def review_status(product, market):
    own_tech, own_binding = quality(product["name"])
    other_tech, other_binding = market["technology"], market["binding"]
    own_brand, other_brand = quality_brand(product["name"]), market["quality_brand"]
    if (own_tech != "unspecified" and other_tech != "unspecified"
            and own_tech != other_tech):
        return "INCOMPATIBLE_PANEL"
    if own_tech == "unspecified" or other_tech == "unspecified":
        return "VERIFY_PANEL"
    if (own_binding != "unspecified" and other_binding != "unspecified"
            and own_binding != other_binding):
        return "INCOMPATIBLE_BINDING"
    if own_binding == "unspecified" or other_binding == "unspecified":
        return "VERIFY_BINDING"
    if (own_brand != "unspecified" and other_brand != "unspecified"
            and own_brand != other_brand):
        return "INCOMPATIBLE_BRAND"
    if own_brand == "unspecified" or other_brand == "unspecified":
        return "VERIFY_BRAND"
    return "REVIEW_EXACT_IDENTITY"  # Even this is NOT a verified exact match.


def compare(products, market_rows, *, checked_utc):
    indexed = {}
    for row in market_rows:
        key = (model_of(row["name"]), part_type_of(row["name"]))
        if None not in key:
            indexed.setdefault(key, []).append(row)
    out = []
    for product in products:
        part_type, model = part_type_of(product["name"]), model_of(product["name"])
        if not part_type or not model:
            continue
        own_tech, own_binding = quality(product["name"])
        for market in indexed.get((model, part_type), []):
            market_opt = money(market.get("wholesale_rub"))
            if market_opt is None:
                continue
            status = review_status(product, market)
            # A differing panel technology is not a meaningful price reference.
            if status == "INCOMPATIBLE_PANEL":
                continue
            own_opt = product["opt"]
            delta = (own_opt - market_opt) if own_opt is not None and status not in (
                "INCOMPATIBLE_BINDING", "INCOMPATIBLE_BRAND") else None
            out.append({
                "checked_utc": checked_utc,
                "parts_sku": product["sku"], "parts_name": product["name"],
                "parts_opt_rub": str(own_opt) if own_opt is not None else "",
                "parts_retail_rub": str(product["retail"]) if product["retail"] else "",
                "market_vendor": market["vendor"], "market_name": market["name"],
                "market_opt_rub": str(market_opt),
                "market_retail_rub": market.get("retail_rub") or "",
                "market_scope": market["fulfillment_scope"],
                "market_stock": market.get("stock_text") or "",
                "market_url": market["offer_link"],
                "market_observed_utc": market["observed_utc"],
                "part_type": part_type, "model": model,
                "parts_brand": quality_brand(product["name"]),
                "market_brand": market["quality_brand"],
                "parts_panel": own_tech, "market_panel": market["technology"],
                "parts_binding": own_binding, "market_binding": market["binding"],
                "comparison_status": status,
                "opt_difference_rub": str(delta) if delta is not None else "",
                "requires_verified_1c_purchase": "YES",
                "publication_status": "REVIEW_ONLY",
            })
    return sorted(out, key=lambda item: (
        item["market_scope"] != "samara_local",
        item["parts_sku"], item["market_vendor"], item["market_url"],
    ))


def load_market(path):
    with Path(path).open(newline="", encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream, delimiter=";"))


def write_csv(rows, output):
    output = Path(output)
    if output.exists():
        raise FileExistsError("Refusing to overwrite earlier review data")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=HEADER, delimiter=";")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: ("'" + str(value) if isinstance(value, str)
                                   and value.lstrip().startswith(("=", "+", "-", "@"))
                                   else value)
                             for key, value in row.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", required=True, help="Local, read-only exported feed.xml")
    parser.add_argument("--market", required=True, help="Poisk123 CSV snapshot")
    parser.add_argument("--output", required=True, help="New review-only CSV, never overwrite")
    args = parser.parse_args()
    products = feed_entries(Path(args.feed).read_bytes())
    market_rows = load_market(args.market)
    pairs = compare(products, market_rows,
                    checked_utc=datetime.now(timezone.utc).isoformat())
    write_csv(pairs, args.output)
    print(f"Public feed SKUs: {len(products)}, Poisk123 observations: {len(market_rows)}")
    print(f"Review-only pairs: {len(pairs)}, Parts.Site SKUs: {len(set(x['parts_sku'] for x in pairs))}")
    print("Updated production prices: ZERO; verified 1C costs: NOT AVAILABLE")


if __name__ == "__main__":
    main()
