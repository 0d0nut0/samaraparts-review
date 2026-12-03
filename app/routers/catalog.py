import json
from collections import Counter, defaultdict
from urllib.parse import urlencode
from decimal import Decimal
from typing import Annotated
from pydantic import BeforeValidator
from fastapi import Query

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from types import SimpleNamespace

from sqlalchemy import select, func, exists, case, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.templating import templates
from app.models import MobaPrice, Product, Stock, City
from app.services import catalog_tree, catalog_variants, search, catalog_facets
from app.services.pricing import buyer_prices
from app.services.homepage_promotions import (build_promotions, fresh_preorder, build_storefront_promotions, PHONE_ROOT, ACCESSORY_ROOT)

router = APIRouter(prefix="/catalog", tags=["catalog"])


PAGE_SIZE = 24
SUGGEST_LIMIT = 12


def _visible_filter():
    """Показываем все товары, кроме скрытых в админке (Product.is_active = 0); без цены — «Цена по запросу»."""
    hidden = exists().where(Product.sku == MobaPrice.sku, Product.is_active == 0)
    return [~hidden]


OptionalPrice = Annotated[Decimal | None, Query(ge=0, le=99999999), BeforeValidator(lambda value: None if isinstance(value, str) and not value.strip() else value)]
GROUPS = {'protection': ('razdel-zashchita-i-pamyat', 'Броня / стёкла'),
          'accessories': ('razdel-aksessuary', 'Аксессуары')}

BRANDS = ("Apple", "Samsung", "Xiaomi", "Huawei", "Honor", "Realme", "Infinix", "Tecno", "Alcatel", "Asus", "Remax", "Breaking")
SORTS = {"relevance": "По соответствию", "newest": "Сначала новые", "price_asc": "Сначала дешевле", "price_desc": "Сначала дороже", "name": "По названию"}


def _catalog_price(user):
    """Use the buyer tariff and the same final ten-ruble step as buyer_prices."""
    base = case((MobaPrice.our_base > 0, MobaPrice.our_base), else_=None)
    opt = case((MobaPrice.our_opt > 0, MobaPrice.our_opt), else_=base)
    if user and user.is_wholesale:
        if user.effective_price_type == 'super_wholesale':
            price = case((MobaPrice.our_super_opt > 0, MobaPrice.our_super_opt), else_=opt)
        else:
            price = opt
    else:
        price = base
    return case((MobaPrice.sp_retail.isnot(None), MobaPrice.sp_wholesale if user else MobaPrice.sp_retail),
                else_=func.ceil(price / 10) * 10)


def _catalog_filters(price, *, min_price=None, max_price=None, brand='', with_photo=False):
    filters = []
    if min_price is not None:
        filters.append(or_(price.is_(None), price >= min_price))
    if max_price is not None:
        filters.append(or_(price.is_(None), price <= max_price))
    if brand in BRANDS:
        filters.append(MobaPrice.name.ilike('%' + brand + '%'))
    if with_photo:
        from app.services.product_photos import BREAKING_PHOTOS, reviewed_photos
        bundled = [p.stem for p in BREAKING_PHOTOS.glob('*.jpg') if p.stem.isascii() and p.stem.isdigit()] + list(reviewed_photos())
        filters.append(or_(func.length(func.trim(func.coalesce(MobaPrice.image, ''))) > 0,
                           MobaPrice.sp_image.isnot(None), MobaPrice.sku.in_(bundled)))
    return filters


def _category_filter(category_ids: list[int]):
    return exists().where(Product.sku == MobaPrice.sku, Product.category_id.in_(category_ids))


def _node_filter(tree, node):
    if node.sku_members is not None:
        return MobaPrice.sku.in_(node.sku_members)
    return _category_filter(tree.descendant_ids(node))


def _in_stock_filter():
    """Use the same active Samara warehouse as the product cards."""
    return exists(select(Stock.id).join(Product, Product.id == Stock.product_id)
                  .join(City, City.id == Stock.city_id)
                  .where(Product.sku == MobaPrice.sku, Stock.quantity > 0,
                         City.is_active.is_(True), City.name == "Самара"))


# Примеры запросов под строкой поиска — показывают, что можно искать моделью и деталью
SEARCH_EXAMPLES = ["iPhone 11 дисплей", "realme c67 акб", "honor 10i дисплей в рамке", "iPhone 13 pro max шлейф", "A51 крышка"]


async def _stock_map(db: AsyncSession, skus: list[str], city_id: int | None) -> dict:
    """sku → SimpleNamespace(city=остаток в выбранном городе, total=всего) для карточек."""
    if not skus:
        return {}
    in_city = func.sum(case((Stock.city_id == city_id, Stock.quantity), else_=0)) if city_id else func.sum(0)
    rows = (
        await db.execute(
            select(Product.sku, in_city, func.sum(Stock.quantity))
            .join(Stock, Stock.product_id == Product.id)
            .join(City, City.id == Stock.city_id)
            .where(Product.sku.in_(skus), City.is_active.is_(True), City.name == "Самара")
            .group_by(Product.sku)
        )
    ).all()
    return {sku: SimpleNamespace(city=int(c or 0), total=int(t or 0)) for sku, c, t in rows}


def _related_order(name: str) -> list:
    """Сначала товары для той же модели: совпадение латинских слов названия («iphone 11»)."""
    words = search.parse(name)["latin"][:2]  # обычно это бренд/линейка и номер модели
    if not words:
        return [MobaPrice.id]
    phrase = r"\m" + r"[\s/]+".join(words) + r"\M"
    return [case((MobaPrice.name.op("~*")(phrase), 0), else_=1), MobaPrice.id]


def _card_context(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    return {"city": getattr(request.state, "city", None), "wholesale": bool(user and user.is_wholesale)}


def _parse_specs(raw: str | None) -> list[dict]:
    """specifications хранится JSON-строкой: список {key, value} или словарь."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if isinstance(data, dict):
        return [{"key": k, "value": v} for k, v in data.items()]
    if isinstance(data, list):
        return [s for s in data if isinstance(s, dict) and "key" in s]
    return []


async def _homepage_promotions(db: AsyncSession, tree):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.services.product_photos import product_photo
    from app.services.service_original import ROOT_SLUG

    root = tree.by_slug.get(ROOT_SLUG)
    sp_skus = set(root.sku_members or ()) if root else set()
    phone = tree.by_slug.get(PHONE_ROOT)
    accessory = tree.by_slug.get(ACCESSORY_ROOT)
    phone_ids = set(tree.descendant_ids(phone)) if phone else set()
    accessory_ids = set(tree.descendant_ids(accessory)) if accessory else set()
    if not (sp_skus or phone_ids or accessory_ids):
        return []
    available = _in_stock_filter()
    rows = (await db.execute(
        select(MobaPrice, available.label("local"), Product.category_id)
        .join(Product, Product.sku == MobaPrice.sku)
        .where(Product.is_active == 1,
               or_(
                   (MobaPrice.sku.in_(sp_skus)) & or_(available, MobaPrice.sp_delivery.isnot(None)),
                   Product.category_id.in_(phone_ids | accessory_ids) & available,
               ))
        .order_by(MobaPrice.id.desc())
    )).all()
    now = datetime.now(ZoneInfo("Europe/Moscow"))
    offers = {}
    local_rows = []
    for product, in_samara, category_id in rows:
        local = bool(in_samara and buyer_prices(product, False)["price"] is not None)
        preorder = bool(product.sku in sp_skus and not in_samara and fresh_preorder(product, now))
        if not (local or preorder):
            continue
        photo = product_photo(product)
        if not photo or not photo.startswith(("/static/", "/media/")) or photo.startswith("//"):
            photo = None
        if product.sku in sp_skus:
            offers[product.sku] = (local, preorder, photo)
        elif local:
            local_rows.append((category_id, product.name or "", photo))
    return build_storefront_promotions(build_promotions(root, offers), local_rows, phone_ids, accessory_ids)


@router.get("", response_class=HTMLResponse)
async def catalog_list(
    request: Request,
    q: str | None = None,
    cat: str | None = None,
    page: int = 1,
    in_stock: bool = False,
    min_price: OptionalPrice = None,
    max_price: OptionalPrice = None,
    brand: str = "",
    group: str = "",
    price_state: str = "all",
    with_photo: bool = False,
    sort: str = "relevance",
    model: str = "",
    availability: str = "",
    db: AsyncSession = Depends(get_db),
):
    """
    Каталог: разделы, фильтр по категории (?cat=slug, включая подкатегории), поиск (?q=) и пагинация.
    """
    page = max(page, 1)
    brand = brand.strip()[:90]
    sort = sort if sort in SORTS else 'relevance'
    # Availability of a published price never hides products from search.
    price_state = 'all'
    # Treat accidentally reversed bounds as the intended range.
    if min_price is not None and max_price is not None and min_price > max_price:
        min_price, max_price = max_price, min_price
    price = _catalog_price(getattr(request.state, 'user', None))
    tree = await catalog_tree.get_tree(db)
    choices = {}
    def add_groups(nodes, depth=0):
        for item in nodes:
            if item.count or item.sku_members is not None:
                label = 'Броня / стёкла' if item.slug == GROUPS['protection'][0] else item.name
                choices[item.slug] = ('— ' * depth) + label + f' ({item.count})'
                add_groups(item.children, depth + 1)
    add_groups(tree.sections)
    group = GROUPS[group][0] if group in GROUPS else group
    group = group if group in tree.by_slug else ''
    node = tree.by_slug.get(cat) if cat else None
    if cat and not node:
        raise HTTPException(status_code=404)  # несуществующий раздел — не дубль всего каталога для поисковиков

    if group:
        group_node = tree.by_slug.get(group)
        if group_node:
            ids = tree.descendant_ids(group_node)
            if node is None or node.id not in ids:
                node = None
        else:
            ids = []
    conditions = _visible_filter() + _catalog_filters(price, min_price=min_price, max_price=max_price, brand='', with_photo=with_photo)
    if group:
        conditions.append(_node_filter(tree, group_node))
    if in_stock:
        conditions.append(_in_stock_filter())
    availability = availability if availability in ('preorder', 'unavailable') else ''
    model = model.strip()[:100]
    if model:
        conditions.extend(search.conditions(model))
    if availability:
        conditions.extend([~_in_stock_filter(), MobaPrice.sp_delivery.isnot(None) if availability == 'preorder' else MobaPrice.sp_delivery.is_(None)])
    if node:
        conditions.append(_node_filter(tree, node))
    if q and q.strip():
        conditions.extend(search.conditions(q))

    # Без поиска — сначала новые поступления
    order = search.order_by(q) if q and q.strip() else [search.availability().desc(), MobaPrice.id.desc()]
    if sort == 'price_asc':
        order = [price.asc().nulls_last(), MobaPrice.id]
    elif sort == 'price_desc':
        order = [price.desc().nulls_last(), MobaPrice.id]
    elif sort == 'name':
        order = [MobaPrice.name.asc(), MobaPrice.id]
    elif sort == 'newest':
        order = [MobaPrice.id.desc()]
    metadata = (await db.execute(
        select(MobaPrice.id, MobaPrice.sku, MobaPrice.name, MobaPrice.specifications, MobaPrice.sp_source)
        .where(*conditions).order_by(*order)
    )).all()
    requested_facets = {}
    for key in request.query_params:
        if key in ('quality', 'brand') or key.startswith('f_'):
            requested_facets[key[2:] if key.startswith('f_') else key] = [v[:90] for v in request.query_params.getlist(key)[:30] if v]
    if 'quality' in requested_facets:
        requested_facets['quality'] = list(dict.fromkeys(catalog_facets.commercial_quality(v) for v in requested_facets['quality']))
    def facet_family(row):
        return ('sku', row.sku) if row.sp_source else catalog_variants.family_key(row.sku, row.name)
    matches, facets, selected_facets = catalog_facets.evaluate(metadata, requested_facets, facet_family)
    def query_url(remove=None, value=None, **changes):
        pairs = [(k,v) for k,v in request.query_params.multi_items()
                 if k != 'page' and not (k == remove and (value is None or value == v)) and k not in changes]
        pairs.extend((k,str(v)) for k,v in changes.items() if v not in (None,''))
        return '/catalog' + ('?' + urlencode(pairs) if pairs else '')
    chips = []
    for facet in facets:
        for option in facet['options']:
            if option['selected']:
                chips.append(dict(label=facet['label'] + ': ' + option['value'],
                                  url=query_url(facet['param'], option['value'])))
    for key,label in [('model','Модель'),('availability','Доступность'),('min_price','Цена от'),('max_price','Цена до'),('with_photo','С фото')]:
        if request.query_params.get(key):
            value = {'preorder':'Под заказ','unavailable':'Нет в наличии'}.get(request.query_params[key],request.query_params[key])
            chips.append(dict(label=label + ': ' + value, url=query_url(key)))
    active_pairs = [(k,v) for k,v in request.query_params.multi_items() if k != 'page']
    active_qs = urlencode(active_pairs)
    reset_pairs = [(k,v) for k,v in active_pairs if k in ('q','cat','group')]
    reset_url = '/catalog' + ('?' + urlencode(reset_pairs) if reset_pairs else '')
    # Per-supplier SKU offers have their own fulfillment and customer prices.
    sp_skus = set((await db.execute(select(MobaPrice.sku).where(MobaPrice.sp_source.isnot(None)))).scalars())
    families = defaultdict(list)
    for row in matches:
        families[row.sku if row.sku in sp_skus else catalog_variants.family_key(row.sku, row.name)].append(row.id)
    total = len(families)
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > total_pages:
        raise HTTPException(status_code=404)
    page_groups = list(families.values())[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]

    result_groups = []
    if q and total and not node and not group:
        matching = select(MobaPrice.sku).where(MobaPrice.id.in_([r.id for r in matches])).subquery()
        counts = (await db.execute(
            select(Product.category_id, func.count(Product.id))
            .join(matching, matching.c.sku == Product.sku).group_by(Product.category_id)
        )).all()
        grouped = Counter()
        for category_id, count in counts:
            if match := tree.by_id.get(category_id):
                path = tree.path(match)
                grouped[path[min(1, len(path) - 1)].slug] += count
        result_groups = [(tree.by_slug[slug], count) for slug, count in grouped.most_common(10)]
    ids = [product_id for group_ids in page_groups for product_id in group_ids]
    rows = (await db.execute(select(MobaPrice).where(MobaPrice.id.in_(ids)))).scalars().all() if ids else []
    by_id = {product.id: product for product in rows}
    ctx = _card_context(request)
    stocks = await _stock_map(db, [p.sku for p in rows],
                              ctx["city"].id if ctx["city"] else None)
    user = getattr(request.state, "user", None)
    cards = []
    for group_ids in page_groups:
        members = [by_id[product_id] for product_id in group_ids if product_id in by_id]
        if not members:
            continue
        saleable = [p for p in members if
                    stocks.get(p.sku) and stocks[p.sku].total > 0
                    and buyer_prices(p, ctx["wholesale"],
                                     authenticated=user is not None,
                                     price_type=user.effective_price_type if user else None)["price"] is not None]
        # The catalog card also must not offer ghost variants. Prefer a real
        # in-stock representative; if none exist retain the searchable family
        # as unavailable rather than silently deleting the catalog item.
        representative = saleable[0] if saleable else members[0]
        cards.append((representative, [] if representative.sku in sp_skus else catalog_variants.variants(saleable)))

    filtered = bool(requested_facets or model or availability or group or in_stock or min_price is not None or max_price is not None or with_photo or sort != 'relevance')
    is_home = not node and not q and not filtered and page == 1
    promotions = await _homepage_promotions(db, tree) if is_home else []
    home_categories = []
    for slug, label in (('дисплей','Дисплеи'), ('аккумулятор','Аккумуляторы'), ('шлейф','Шлейфы'), ('задняя','Задние крышки'), ('защитное','Защитные стёкла'), ('service-original','Сервисные оригиналы SP')):
        candidate = tree.by_slug.get(slug)
        if candidate:
            home_categories.append({'slug':candidate.slug, 'home_label':label, 'count':candidate.count})
    return templates.TemplateResponse(
        request=request,
        name="catalog.html",
        context={
            "cards": cards[:12] if is_home else cards,
            "facets": facets, "selected_facets": selected_facets, "chips": chips,
            "active_qs": active_qs, "reset_url": reset_url, "query_url": query_url,
            "home_categories": home_categories, "is_home": is_home,
            "products": [product for product, _ in cards],
            "total": total,
            "total_pages": total_pages,
            "page": page,
            "in_stock": in_stock,
            "result_groups": result_groups,
            "group": group, "groups": choices, "group_label": choices.get(group, ""), "price_state": price_state,
            "min_price": min_price, "max_price": max_price, "brand": brand,
            "with_photo": with_photo, "sort": sort, "sorts": SORTS, "brands": BRANDS,
            "model": model, "availability": availability,
            "filtered": filtered,
            "promotions": promotions,
            "q": q,
            "cat": node.slug if node else None,
            "node": node,
            "path": tree.path(node) if node else [],
            "sections": tree.sections,
            "stocks": stocks,
            "examples": SEARCH_EXAMPLES,
            **ctx,
        },
    )


@router.get("/suggest")
async def catalog_suggest(request: Request, q: str = "", in_stock: bool = False, db: AsyncSession = Depends(get_db)):
    """Подсказки с ценой текущего тарифа и наличием на складе витрины."""
    if len(q.strip()) < 2:
        return JSONResponse({"items": []})
    from app.services.product_photos import product_photo
    available = _in_stock_filter()
    conditions = [*_visible_filter(), *search.conditions(q)]
    if in_stock:
        conditions.append(available)
    rows = (
        await db.execute(
            select(MobaPrice, available.label('available'))
            .where(*conditions)
            .order_by(*search.order_by(q))
            .limit(SUGGEST_LIMIT)
        )
    ).all()
    user = getattr(request.state, "user", None)
    wholesale = bool(user and user.is_wholesale)
    return JSONResponse({"items": [
        {
            "sku": p.sku,
            "name": p.name,
            "price": float(price) if (price := buyer_prices(p, wholesale, authenticated=bool(user), price_type=user.effective_price_type if user else None)["price"]) is not None else None,
            "url": f"/catalog/{p.sku}",
            "available": in_samara,
            "delivery": p.sp_delivery,
            "image": product_photo(p),
        }
        for p, in_samara in rows
    ]})


@router.get("/{sku}", response_class=HTMLResponse)
async def product_detail(
    request: Request,
    sku: str,
    db: AsyncSession = Depends(get_db),
):
    """
    Страница отдельного товара.
    """
    from app.services.photo_import import gallery_urls
    from app.services.product_photos import quality_photo_url
    moba_price = (await db.execute(select(MobaPrice).where(MobaPrice.sku == sku))).scalars().first()
    product = (await db.execute(select(Product).where(Product.sku == sku))).scalar_one_or_none()

    if not moba_price or (product and not product.is_active):
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"title": "Товар не найден", "detail": f"Артикул {sku} отсутствует в каталоге."},
            status_code=404,
        )

    # Остатки по всем городам (Stock + City)
    stocks = []
    path = []
    if product:
        stock_stmt = (
            select(Stock, City)
            .join(City, City.id == Stock.city_id)
            .where(Stock.product_id == product.id, City.is_active.is_(True), City.name == "Самара")
            .order_by(City.id)
        )
        stocks = (await db.execute(stock_stmt)).all()
        tree = await catalog_tree.get_tree(db)
        node = tree.by_id.get(product.category_id)
        path = tree.path(node) if node else []

    # Candidate family membership comes from actual catalogue SKUs, never a
    # generated list of theoretical OLED/InCell qualities. A product with no
    # Samara stock or no published price is NOT an offer in the picker.
    candidate_options = []
    title = catalog_variants.display_title(sku, moba_price.name)
    if title:
        siblings = (await db.execute(
            select(MobaPrice).where(*_visible_filter(),
                                    MobaPrice.name.istartswith(title[0], autoescape=True))
            .order_by(search.availability().desc(), MobaPrice.id)
        )).scalars().all()
        key = catalog_variants.family_key(sku, moba_price.name)
        candidate_options = catalog_variants.variants(
            [p for p in siblings if catalog_variants.family_key(p.sku, p.name) == key])

    # Похожие товары: та же категория, сначала с той же моделью в названии
    related = []
    if product:
        related = (
            await db.execute(
                select(MobaPrice)
                .where(*_visible_filter(), MobaPrice.sku != sku, MobaPrice.sku.not_in([o["product"].sku for o in candidate_options]),
                       exists().where(Product.sku == MobaPrice.sku, Product.category_id == product.category_id))
                .order_by(*_related_order(moba_price.name))
                .limit(8)
            )
        ).scalars().all()
    ctx = _card_context(request)
    related_stocks = await _stock_map(
        db, [r.sku for r in related] + [o["product"].sku for o in candidate_options],
        ctx["city"].id if ctx["city"] else None,
    )
    user = getattr(request.state, "user", None)
    saleable_options = [
        option for option in candidate_options
        if related_stocks.get(option["product"].sku)
        and related_stocks[option["product"].sku].total > 0
        and buyer_prices(option["product"], ctx["wholesale"],
                         authenticated=user is not None,
                         price_type=user.effective_price_type if user else None)["price"] is not None
    ]
    # No switcher for a single real purchasable quality. A direct visit to
    # an unavailable SKU may still link to the one available alternative.
    options = saleable_options if len(saleable_options) > 1 and not moba_price.sp_source else []
    single_alternative = (
        saleable_options[0] if len(saleable_options) == 1 and not moba_price.sp_source
        and saleable_options[0]["product"].sku != sku else None
    )

    from app.models.product import ProductBarcode
    barcodes = set((await db.execute(select(ProductBarcode.value).where(ProductBarcode.product_id == product.id))).scalars()) if product else set()
    if product and product.barcode:
        barcodes.add(product.barcode)
    return templates.TemplateResponse(
        request=request,
        name="product.html",
        context={
            "product": product,
            "gallery": list(dict.fromkeys(quality_photo_url(image) for image in gallery_urls(product))),
            "moba_price": moba_price,
            "specs": _parse_specs(moba_price.specifications),
            "stocks": stocks,
            "sku": sku,
            "path": path,
            "related": related,
            "options": options,
            "single_alternative": single_alternative,
            "display_title": title[0] if (options or
                any(o["product"].sku == sku for o in saleable_options)) else moba_price.name,
            "barcodes": sorted(barcodes),
            "selected_option": next((o for o in saleable_options if o["product"].sku == sku), None),
            "related_stocks": related_stocks,
            **ctx,
        },
    )
