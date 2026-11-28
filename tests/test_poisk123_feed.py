"""Poisk123 must publish in-stock, priced 1C/manual goods without a Moba row."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from xml.etree.ElementTree import fromstring

from app.routers.feed import product_feed


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, rows):
        self.rows = rows
        self.sql = None

    async def execute(self, query):
        self.sql = str(query)
        return FakeResult(self.rows)


def product(sku, retail, opt, *, id=1):
    return SimpleNamespace(
        id=id, sku=sku, name="Test replacement screen",
        price_base=retail, price_opt=opt, image_url=None, brand=None,
    )


def offer_root(session):
    return fromstring(asyncio.run(product_feed(db=session)).body)


def test_query_keeps_products_without_moba_when_in_stock_and_priced():
    db = FakeSession([(product("manual-only", Decimal("123"), Decimal("101")), None, 2)])
    root = offer_root(db)
    assert "LEFT OUTER JOIN" in db.sql.upper()
    assert "moba_prices" in db.sql.lower()
    offer = root.find("./shop/offers/offer")
    assert offer is not None
    assert offer.findtext("vendorCode") == "manual-only"
    assert offer.findtext("price") == "130.00"
    assert offer.findtext("quantity") == "1"  # Never leak true warehouse stock.
    assert offer.find("./param[@name='Оптовая цена']").text == "110.00"


def test_feed_keeps_correct_tiers_and_moba_priority():
    own = product("bound", Decimal("200"), Decimal("170"))
    supplier = SimpleNamespace(our_base=Decimal("245"), our_opt=Decimal("190"), image=None, sku="bound")
    root = offer_root(FakeSession([(own, supplier, 5)]))
    offer = root.find("./shop/offers/offer")
    assert offer.findtext("price") == "250.00"
    assert offer.find("./param[@name='Оптовая цена']").text == "190.00"


def test_feed_suppresses_zero_quantity_and_does_not_substitute_retail_for_opt():
    root = offer_root(FakeSession([
        (product("soldout", 200, 150), None, 0),
        (product("retail-only", 200, None, id=2), None, 1),
    ]))
    offers = root.findall("./shop/offers/offer")
    assert len(offers) == 1
    assert offers[0].findtext("vendorCode") == "retail-only"
    assert offers[0].findtext("price") == "200.00"
    assert offers[0].find("./param[@name='Оптовая цена']") is None


def test_feed_rounds_supplier_prices_to_tens_only_for_local_stock():
    own = product("sp", 200, 170)
    supplier = SimpleNamespace(sp_source="sota", sp_retail=Decimal("5880.55"),
                               sp_wholesale=Decimal("4950.45"), image=None, sku="sp")
    root = offer_root(FakeSession([(own, supplier, 1), (own, supplier, 0)]))
    offers = root.findall("./shop/offers/offer")
    assert len(offers) == 1
    assert offers[0].findtext("price") == "5890.00"
    assert offers[0].find("./param[@name='Оптовая цена']").text == "4960.00"
