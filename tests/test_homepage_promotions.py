from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from app.services.homepage_promotions import build_promotions, fresh_preorder


def node(slug, name, skus, children=()):
    return SimpleNamespace(slug=slug, name=name, sku_members=skus, children=children)


def test_promo_counts_only_saleable_sp_and_never_double_counts():
    display = node("service-original-displays", "Дисплеи", ("a", "b", "unavailable"))
    battery = node("service-original-batteries", "Аккумуляторы", ("c",))
    root = node("service-original", "SP", ("a", "a", "b", "c", "unavailable"), (display, battery))
    slides = build_promotions(root, {"a": (True, True, "/static/a.webp"), "b": (False, True, None),
                                     "c": (False, False, None), "non-sp": (True, False, None)})
    assert len(slides) == 2
    assert (slides[0]["local"], slides[0]["preorder"]) == (1, 1)
    assert slides[0]["id"] == "service-original"
    assert slides[0]["image"] == "/static/a.webp"
    assert slides[1]["id"] == "service-original-displays"


def test_empty_collection_and_unavailable_offer_are_not_advertised_as_stock():
    assert build_promotions(None, {}) == []
    assert build_promotions(node("service-original", "SP", ()), {}) == []
    root = node("service-original", "SP", ("a",))
    slides = build_promotions(root, {})
    assert slides[0]["local"] == slides[0]["preorder"] == 0
    assert "in_stock" not in slides[0]["url"]


def test_preorder_requires_fresh_positive_supplier_offer_and_not_paused():
    now = datetime.now(timezone.utc)
    p = SimpleNamespace(sp_source="Sota", sp_delivery="3–4 дня", sp_preorder_paused=False,
                        sp_retail=120, sp_wholesale=100, sp_checked_at=now)
    assert fresh_preorder(p, now)
    p.sp_checked_at = now - timedelta(days=3)
    assert not fresh_preorder(p, now)
    p.sp_checked_at = now
    p.sp_preorder_paused = True
    assert not fresh_preorder(p, now)
    p.sp_preorder_paused = False
    p.sp_wholesale = 0
    assert not fresh_preorder(p, now)


def test_template_progressive_render_and_no_personal_or_price_data():
    path = Path(__file__).resolve().parents[1] / "app" / "templates"
    env = Environment(loader=FileSystemLoader(path), autoescape=True)
    root = node("service-original", "SP", ("a",), (node("service-original-batteries", "АКБ", ("a",)),))
    rendered = env.get_template("_homepage_promotions.html").render(promotions=build_promotions(root, {"a": (True, False, None)}))
    assert rendered.count("data-sp-slide=") == 2
    assert rendered.count("data-sp-link") == 2
    assert "1 поз. в наличии в Самаре" in rendered
    assert "in_stock=1" in rendered
    assert "data-sp-controls hidden" in rendered
    assert "super_opt" not in rendered


def test_catalogue_route_selects_real_stock_and_fresh_supplier_only():
    import asyncio
    from decimal import Decimal
    from zoneinfo import ZoneInfo
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.database import Base
    from app.models import Category, City, MobaPrice, Product, Stock
    from app.routers.catalog import _homepage_promotions
    from tests.test_onec_price_cycle import AsyncAdapter

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            category = Category(name="SP", slug="test-sp")
            samara = City(name="Самара", slug="samara", is_active=True)
            kazan = City(name="Казань", slug="kazan", is_active=True)
            db.add_all([category, samara, kazan])
            db.flush()
            skus = ("local", "remote", "stale", "paused", "hidden", "unpriced", "othercity")
            # SQLite does not retain tzinfo in DateTime; the actual freshness
            # gate is tested with aware timestamps above. Exercise route-level
            # availability and classification independently here.
            from unittest.mock import patch
            for sku in skus:
                p = Product(sku=sku, slug=sku, name="Дисплей Service Pack",
                            category_id=category.id, is_active=int(sku != "hidden"))
                db.add(p)
                db.flush()
                db.add(MobaPrice(sku=sku, name=p.name, price=100, our_base=None if sku == "unpriced" else Decimal(120),
                                 sp_delivery="3–4 дня" if sku in ("remote", "stale", "paused") else None))
                if sku in ("local", "hidden", "unpriced", "othercity"):
                    db.add(Stock(product_id=p.id, city_id=kazan.id if sku == "othercity" else samara.id, quantity=2))
            db.flush()
            root = node("service-original", "SP", skus)
            tree = SimpleNamespace(by_slug={root.slug: root})
            with patch("app.routers.catalog.fresh_preorder", side_effect=lambda p, now: p.sku == "remote"):
                slides = asyncio.run(_homepage_promotions(AsyncAdapter(db), tree))
            assert (slides[0]["local"], slides[0]["preorder"]) == (1, 1)
    finally:
        engine.dispose()


def test_storefront_promotions_respect_real_category_and_skip_empty_groups():
    from app.services.homepage_promotions import build_storefront_promotions
    rows = [(1, "Дисплей iPhone 13 Soft OLED", "/static/iphone.webp"),
            (1, "Аккумулятор iPhone 11", None),
            (1, "Дисплей Samsung A52", "/static/samsung.webp"),
            (2, "Кабель iPhone", "/static/cable.webp"),
            (3, "Дисплей iPhone 12", "/static/unrelated.webp")]
    slides = build_storefront_promotions([], rows, {1}, {2})
    by_id = {s["id"]: s for s in slides}
    assert set(by_id) == {"iphone-displays", "iphone-batteries", "android-samsung", "ready-stock", "accessories"}
    assert by_id["iphone-displays"]["local"] == 1
    assert by_id["ready-stock"]["local"] == 3
    assert by_id["accessories"]["local"] == 1
    assert all("in_stock=1" in s["url"] and s["preorder"] == 0 for s in slides)
    assert build_storefront_promotions([], [], {1}, {2}) == []


def test_sp_remains_first_and_regular_promotions_do_not_need_sp():
    from app.services.homepage_promotions import build_storefront_promotions
    root = node("service-original", "SP", ("a",))
    sp = build_promotions(root, {"a": (True, False, None)})
    slides = build_storefront_promotions(sp, [(1, "Дисплей iPhone", None)], {1}, set())
    assert slides[0]["group"] == "sp"
    assert slides[1]["group"] == "iphone"
    assert slides[1]["cta"] != "Смотреть SP"


def test_breaking_only_advertises_the_existing_brand_in_accessory_category():
    from app.services.homepage_promotions import build_storefront_promotions
    rows = [(2, "Кабель Breaking USB-C", "/static/breaking.webp"),
            (2, "Кабель другого бренда", None),
            (3, "Breaking нерелевантная категория", None)]
    slides = build_storefront_promotions([], rows, set(), {2})
    assert slides[0]["id"] == "breaking"
    assert slides[0]["local"] == 1
    assert slides[0]["group"] == "accessories"
    assert "brand=Breaking" in slides[0]["url"]
    assert slides[1]["local"] == 2
