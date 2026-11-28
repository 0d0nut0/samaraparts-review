"""Read-only market evidence from Poisk123's Samara results.

Never infer a Parts.Site SKU or write any selling price. Every result remains a
comparison *candidate* until quality/part identity and current 1C cost are
independently verified. Prices on Poisk123 are indicative, not vendor quotes.
"""
import argparse
import csv
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

SITE = "https://poisk123.ru"
CITY = "Самара"
HEADERS = (
    "observed_utc", "city", "query", "source_page", "vendor", "name",
    "stock_text", "fulfillment_scope", "wholesale_rub", "retail_rub",
    "quality_brand", "technology", "binding",
    "offer_link", "identity_status", "publication_status",
)


def _price(value):
    raw = str(value).strip().replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    if raw in ("", "-", "—"):
        return None
    if not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,2})?", raw):
        return None
    n = Decimal(raw.replace(",", "."))
    return int(n) if n == n.to_integral_value() else str(n)


def quality(name):
    """Keep the distinction between ready-to-attach and replacement-IC parts."""
    text = " ".join(name.lower().split())
    if re.search(r"(площадка под (?:ic|микросхем)|с заменяемой ic|меняется микросхема)", text):
        binding = "ic_transfer_required"
    elif re.search(r"(с привязкой|привязка без пайки|с верификацией|без ошибки)", text):
        binding = "preverified_claimed"
    else:
        binding = "unspecified"
    if re.search(r"\bsoft[ -]?oled\b", text):
        technology = "soft_oled"
    elif re.search(r"\bhard[ -]?oled\b", text):
        technology = "hard_oled"
    elif re.search(r"\bincell\b|\bin-cell\b", text):
        technology = "incell"
    elif re.search(r"\boled\b", text):
        technology = "oled_unspecified"
    else:
        technology = "unspecified"
    return technology, binding


def quality_brand(name):
    """Unmatched branding is not proof of comparable panel quality."""
    for brand in ("OR100", "DD", "GX", "OR"):
        if re.search(r"(?<![a-zA-Z0-9])" + brand + r"(?![a-zA-Z0-9])", name, re.I):
            return brand
    return "unspecified"


def extract_offers(html, *, query, page_url, observed_utc):
    doc = BeautifulSoup(html, "html.parser")
    offers = []
    fulfillment_scope = "samara_local"
    for tr in doc.select("table tr"):
        columns = tr.find_all("td", recursive=False)
        if len(columns) == 1 and "Доставка из других городов" in columns[0].get_text(" ", strip=True):
            fulfillment_scope = "delivery_other_city"
            continue
        if len(columns) != 6:
            continue  # headings and ad slots
        name = columns[0].get_text(" ", strip=True)
        vendor = columns[1].get_text(" ", strip=True)
        stock = columns[2].get_text(" ", strip=True)
        opt = _price(columns[3].get_text(" ", strip=True))
        retail = _price(columns[4].get_text(" ", strip=True))
        link = next((a.get("href") for a in columns[5].select("a[href]")
                     if str(a.get("href", "")).startswith("/buy/")), None)
        if not name or not vendor or not link or (opt is None and retail is None):
            continue
        technology, binding = quality(name)
        offers.append({
            "observed_utc": observed_utc,
            "city": CITY,
            "query": query,
            "source_page": page_url,
            "vendor": vendor,
            "name": name.removesuffix(" Фото"),
            "stock_text": stock,
            "fulfillment_scope": fulfillment_scope,
            "wholesale_rub": opt,
            "retail_rub": retail,
            "quality_brand": quality_brand(name),
            "technology": technology,
            "binding": binding,
            "offer_link": urljoin(SITE, link),
            "identity_status": "NOT_VERIFIED",
            "publication_status": "REVIEW_ONLY",
        })
    return offers


def fetch(query, *, client=None, timestamp=None):
    """One bounded public search page; no logins, supplier scraping or writes."""
    query = query.strip()
    if not query or len(query) > 100:
        raise ValueError("Search term must be between 1 and 100 characters")
    url = SITE + "/s/samara/?" + urlencode({"s": query})
    stamp = timestamp or datetime.now(timezone.utc).isoformat()
    own = client is None
    client = client or httpx.Client(timeout=15, follow_redirects=False, headers={"User-Agent": "Parts.Site market audit"})
    try:
        response = client.get(url)
        response.raise_for_status()
        if urlsplit(str(response.url)).hostname != "poisk123.ru":
            raise ValueError("Unexpected response host")
        return extract_offers(response.text, query=query, page_url=url, observed_utc=stamp)
    finally:
        if own:
            client.close()


def save_csv(rows, path):
    path = Path(path)
    if path.exists():
        raise FileExistsError("Refusing to overwrite an earlier market snapshot")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=HEADERS, delimiter=";")
        writer.writeheader()
        for row in rows:
            # Source text must not become a spreadsheet formula when opened.
            writer.writerow({k: ("'" + str(v) if isinstance(v, str)
                                  and v.lstrip().startswith(("=", "+", "-", "@")) else v)
                             for k, v in row.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", action="append", required=True,
                        help="Repeat to search several specific phone models/qualities")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    items = []
    for index, query in enumerate(args.query):
        if index:
            time.sleep(3)  # Be gentle with the source; no parallel traffic.
        try:
            hits = fetch(query)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                raise SystemExit("Poisk123 rate limit (429): stop collecting, do not retry automatically") from None
            raise
        items.extend(hits)
        print(f"{query}: {len(hits)} offers observed (NOT verified equivalents)")
    # Keep each source listing; don't merge separate variants by fuzzy name.
    save_csv(items, args.output)
    print(f"Saved {len(items)} candidates to {args.output}; zero prices changed")


if __name__ == "__main__":
    main()
