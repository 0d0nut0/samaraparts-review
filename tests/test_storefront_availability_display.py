"""Customer comparison cards disclose availability, never warehouse quantities."""
from pathlib import Path
from types import SimpleNamespace as NS
import re

from jinja2 import Environment, FileSystemLoader, select_autoescape


def test_collapsed_and_expanded_quality_cards_keep_inventory_private():
    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "app/templates"),
        autoescape=select_autoescape(),
    )
    env.filters["public_name"] = lambda name: name
    ui = env.get_template("_ui.html").make_module({
        "request": NS(state=NS(user=None)),
        "buyer_prices": lambda *args, **kwargs: NS(price=1990),
        "product_photo": lambda product: None,
    })
    products = [NS(sku="TEST-A", name="Дисплей Test"), NS(sku="TEST-B", name="Дисплей Test")]
    options = [
        {"product": p, "title": p.name, "grade": grade, "label": grade, "detail": "", "show_sku": True}
        for p, grade in zip(products, ["OR", "InCell"])
    ]
    stocks = {"TEST-A": NS(city=7531, total=8462), "TEST-B": NS(city=0, total=0)}
    for rendered in (
        str(ui.variant_card(products[0], options, stocks, None, False)),
        str(ui.variant_options(options, stocks, None, False)),
    ):
        assert "В наличии" in rendered
        assert "7531" not in rendered and "8462" not in rendered
        assert not re.search(r"\d+\s*шт\.", rendered)
        assert "OR" in rendered and "InCell" in rendered


def test_other_city_has_a_distinct_unambiguous_availability_label():
    env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "app/templates"))
    env.filters["public_name"] = lambda name: name
    ui = env.get_template("_ui.html").module
    rendered = str(ui.stock_line(NS(city=0, total=7531), None))
    assert "В наличии в другом городе" in rendered
    assert "stock-other" in rendered and "stock-ok" not in rendered
    assert "7531" not in rendered
