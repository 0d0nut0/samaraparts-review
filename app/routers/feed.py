"""Товарный XML/YML-фид для Поиск123."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urljoin
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import Product, MobaPrice
from app.models.stock import Stock
from app.models.city import City
from app.services.product_photos import product_photo
from app.services.pricing import buyer_prices, selling_price

router = APIRouter(tags=["feed"])


def add(parent, tag, value):
    element = SubElement(parent, tag)
    element.text = str(value)
    return element


def absolute(path):
    if not path:
        return None
    path = str(path).strip()
    if path.startswith(("http://", "https://")):
        return path
    if path.startswith("//"):
        return "https:" + path
    return urljoin(settings.SITE_URL.rstrip("/") + "/", path.lstrip("/"))


def _positive_price(*candidates):
    """Return the first finite positive price without cross-tier fallback."""
    for candidate in candidates:
        try:
            amount = Decimal(str(candidate))
        except (TypeError, ValueError, InvalidOperation):
            continue
        if amount.is_finite() and amount > 0:
            return selling_price(amount)
    return None


@router.get("/feed.xml", include_in_schema=False)
async def product_feed(db: AsyncSession = Depends(get_db)):
    stocks = (
        select(
            Stock.product_id.label("product_id"),
            func.sum(func.greatest(Stock.quantity, 0)).label("quantity"),
        )
        .join(City, City.id == Stock.city_id)
        .where(City.is_active.is_(True), City.name == "Самара")
        .group_by(Stock.product_id)
        .subquery()
    )

    query = (
        select(Product, MobaPrice, stocks.c.quantity)
        .outerjoin(MobaPrice, Product.sku == MobaPrice.sku)
        .outerjoin(stocks, Product.id == stocks.c.product_id)
        .where(
            Product.is_active == 1,
            or_(MobaPrice.sp_retail > 0, MobaPrice.our_base > 0, Product.price_base > 0),
            stocks.c.quantity > 0,
        )
        .order_by(Product.id)
    )

    rows = (await db.execute(query)).all()

    root = Element(
        "yml_catalog",
        date=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )
    shop = SubElement(root, "shop")
    add(shop, "name", "ПАРТС")
    add(shop, "company", "ПАРТС")
    add(shop, "url", settings.SITE_URL.rstrip("/") + "/")

    currencies = SubElement(shop, "currencies")
    SubElement(currencies, "currency", id="RUR", rate="1")

    categories = SubElement(shop, "categories")
    add_category = SubElement(categories, "category", id="1")
    add_category.text = "Запчасти и аксессуары"

    offers = SubElement(shop, "offers")

    for product, moba, quantity in rows:
        quantity = max(int(quantity or 0), 0)
        # Separate retail and wholesale prices. Never substitute one for the other.
        # Existing Moba fields have priority over the corresponding Product fields.
        if getattr(moba, "sp_source", None) and moba.sp_retail is not None:
            retail_price = buyer_prices(moba, False)["price"]
            wholesale_price = buyer_prices(moba, True, authenticated=True)["price"]
        else:
            retail_price = _positive_price(moba.our_base if moba else None, product.price_base)
            wholesale_price = _positive_price(moba.our_opt if moba else None, product.price_opt)
        if retail_price is None or quantity <= 0:
            continue

        offer = SubElement(
            offers,
            "offer",
            id=str(product.id),
            available="true" if quantity > 0 else "false",
        )

        add(offer, "url", absolute(
            "/catalog/" + quote(product.sku, safe="")
        ))
        # <price> remains the public retail price.
        add(offer, "price", f"{retail_price:.2f}")
        add(offer, "currencyId", "RUR")
        add(offer, "categoryId", "1")
        add(offer, "name", product.name)
        add(offer, "vendorCode", product.sku)
        # Poisk123 requires quantity to show availability. Expose only the
        # minimum confirmed amount, never the actual warehouse balance.
        # Product descriptions are intentionally omitted: internal source
        # descriptions can contain supplier and purchasing information.
        add(offer, "quantity", 1)

        # YML custom param for wholesale (not an oldprice/discount).
        # Poisk123 must confirm mapping this param to its second-price field.
        if wholesale_price is not None:
            opt_param = SubElement(offer, "param", name="Оптовая цена")
            opt_param.text = f"{wholesale_price:.2f}"

        if product.brand:
            add(offer, "vendor", product.brand)

        picture = product.image_url or product_photo(moba or product)
        if picture:
            add(offer, "picture", absolute(picture))

    return Response(
        content=tostring(
            root, encoding="utf-8", xml_declaration=True
        ),
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )
