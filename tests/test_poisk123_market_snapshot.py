"""Poisk123 market evidence is deliberately review-only, not a price writer."""
import csv
from pathlib import Path

import httpx
import pytest

from scripts.poisk123_snapshot import extract_offers, fetch, quality, quality_brand, save_csv


HTML = """<table><tr><th>Item</th></tr>
<tr><td>iPhone 13 Pro Max DD Soft OLED 120Hz (с привязкой) Фото</td>
<td>Профи</td><td>Да</td><td>3990</td><td>4700</td>
<td><a href="/buy/123/456/789/">В магазин</a></td></tr>
<tr><td>iPhone 13 Pro Max DD Soft OLED (площадка под IC)</td>
<td>Moba</td><td>2 шт</td><td>3580</td><td>4200</td>
<td><a href="/buy/123/456/790/">В магазин</a></td></tr>
<tr><td>Доставка из других городов:</td></tr>
<tr><td>iPhone 13 Pro Max GX Hard OLED</td><td>Other</td>
<td>Нет</td><td>—</td><td>3000</td>
<td><a href="/buy/321/654/999/">В магазин</a></td></tr>
</table>"""


def test_extract_preserves_exact_names_and_distinguishes_binding():
    rows = extract_offers(HTML, query="13 pro max DD", page_url="https://poisk123.ru/s/samara/?s=dd",
                          observed_utc="2026-11-18T10:00:00+00:00")
    assert len(rows) == 3
    assert rows[0]["vendor"] == "Профи"
    assert rows[0]["wholesale_rub"] == 3990
    assert rows[0]["binding"] == "preverified_claimed"
    assert rows[0]["technology"] == "soft_oled"
    assert rows[0]["quality_brand"] == "DD"
    assert rows[0]["fulfillment_scope"] == "samara_local"
    assert rows[1]["binding"] == "ic_transfer_required"
    assert rows[1]["wholesale_rub"] == 3580
    assert rows[2]["technology"] == "hard_oled"
    assert rows[2]["fulfillment_scope"] == "delivery_other_city"
    assert rows[2]["wholesale_rub"] is None
    assert all(row["publication_status"] == "REVIEW_ONLY" and
               row["identity_status"] == "NOT_VERIFIED" for row in rows)
    assert all(row["city"] == "Самара" for row in rows)


def test_transfer_or_unspecified_cannot_appear_verified():
    for name in ("DD Soft OLED площадка под IC", "DD Soft OLED с заменяемой IC",
                 "DD Soft OLED меняется микросхема"):
        assert quality(name) == ("soft_oled", "ic_transfer_required")
    assert quality("DD Soft OLED 120Hz") == ("soft_oled", "unspecified")
    assert quality("JCID In-Cell с верификацией") == ("incell", "preverified_claimed")
    assert quality_brand("OR100 display") == "OR100"
    assert quality_brand("GX Soft OLED") == "GX"
    assert quality_brand("DD Soft OLED") == "DD"
    assert quality_brand("no panel details") == "unspecified"


def test_fetch_uses_only_fixed_samara_query_and_is_read_only():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, request=request, text=HTML)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rows = fetch("iphone 13 pro max DD", client=client,
                     timestamp="2026-11-18T10:00:00+00:00")
    assert len(calls) == 1 and calls[0].startswith("https://poisk123.ru/s/samara/?")
    assert len(rows) == 3
    with pytest.raises(ValueError):
        fetch("../" * 101, client=client)


def test_csv_sanitizes_formula_and_refuses_overwrite(tmp_path):
    rows = extract_offers(HTML.replace("iPhone 13 Pro Max DD", "=iPhone 13 Pro Max DD", 1),
                          query="DD", page_url="https://poisk123.ru/s/samara/?s=DD",
                          observed_utc="2026-11-18T10:00:00+00:00")
    path = tmp_path / "market.csv"
    save_csv(rows, path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        content = list(csv.DictReader(stream, delimiter=";"))
    assert content[0]["name"].startswith("'=iPhone")
    assert content[0]["publication_status"] == "REVIEW_ONLY"
    with pytest.raises(FileExistsError):
        save_csv(rows, path)
