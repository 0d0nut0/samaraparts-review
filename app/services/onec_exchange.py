"""
Обмен с 1С:Управление торговлей 11 по CommerceML 2 (стандартный «Обмен с сайтами»).

1С сама обращается к сайту (/1c_exchange) и:
  - выгружает каталог: import.xml (группы, товары) и offers.xml (цены, остатки) → import_catalog / import_offers;
  - забирает новые заказы сайта (orders_xml) и подтверждает их получение (mark_exported).

Сопоставление:
  - товар: сначала по Ид 1С (products.onec_id), затем по артикулу (= sku сайта); новый товар создаётся
    в категории «Новые товары из 1С» — переложите его в нужный раздел в админке;
  - цены: закупочная и подтверждённые изменения продажных цен по ИдТипаЦены;
    первый импорт сохраняет снимок, следующие изменения получают приоритет над Moba;
  - остатки: склад 1С → город сайта по cities.onec_warehouse_id или совпадению названия;
    без разбивки по складам — в ONEC_DEFAULT_CITY_ID.
"""
import logging
import re
import uuid
import json
from pathlib import Path
import xml.etree.ElementTree as ET  # только для построения XML заказов
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from defusedxml.ElementTree import fromstring as safe_fromstring  # XML от 1С: защита от XXE/«billion laughs»
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models import Category, City, MobaPrice, Order, OrderItem, Product, Stock
from app.models.inventory_transaction import InventoryTransaction, TransactionType
from app.models.order import OrderStatus
from app.services import catalog_tree
from app.services.pricing import reference_prices, assign_prices, _positive
from app.services.brand_names import public_name
from app.services.onec_identity import identity_indexes, resolve_identity, CatalogPlan

logger = logging.getLogger(__name__)

NEW_FROM_1C_SLUG = "novye-iz-1c"
CML_VERSION = "2.08"


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    prices: int = 0
    stocks: int = 0
    photos_staged: int = 0
    photo_errors: int = 0
    skipped: list[str] = field(default_factory=list)
    quarantined: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (f"создано {self.created}, обновлено {self.updated}, цен {self.prices}, остатков {self.stocks}"
                + (f", фото к проверке {self.photos_staged}, ошибок фото {self.photo_errors}" if self.photos_staged or self.photo_errors else "")
                + (f", пропущено {len(self.skipped)}" if self.skipped else ""))


# ───────────────────────── XML-утилиты ─────────────────────────


def _strip_ns(root: ET.Element) -> ET.Element:
    """CommerceML бывает с пространством имён urn:1C.ru:commerceml_2 и без — приводим к именам без него."""
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _text(el: ET.Element | None, path: str, default: str = "") -> str:
    found = el.find(path) if el is not None else None
    return (found.text or "").strip() if found is not None and found.text else default


def _decimal(value: str) -> Decimal | None:
    try:
        number = Decimal(value.replace(",", ".").replace("\xa0", "").replace(" ", "")) if value else None
        return number if number is not None and number.is_finite() and number >= 0 else None
    except InvalidOperation:
        return None


def _product_id(offer_id: str) -> str:
    """Ид предложения бывает «ИдТовара#ИдХарактеристики» — остатки и цены относим к товару."""
    return offer_id.split("#", 1)[0]


# ───────────────────────── Импорт каталога ─────────────────────────


async def _new_items_category(db: AsyncSession) -> Category:
    cat = (await db.execute(select(Category).where(Category.slug == NEW_FROM_1C_SLUG))).scalar_one_or_none()
    if not cat:
        cat = Category(name="Новые товары из 1С", slug=NEW_FROM_1C_SLUG, position=999)
        db.add(cat)
        await db.flush()
    return cat


async def _find_product(db: AsyncSession, onec_id: str, sku: str, barcode: str = "") -> Product | None:
    identifiers = {value for value in (sku, barcode) if value}
    rows = list((await db.execute(select(Product).where(or_(
        Product.onec_id == onec_id, Product.sku.in_(identifiers))))).scalars())
    return resolve_identity(*identity_indexes(rows), onec_id, sku, barcode)


def _catalog_maps():
    mapping_path = Path(settings.ONEC_CATALOG_MAP)
    display_path = Path('deploy/catalog_source_names.json')
    return (json.loads(mapping_path.read_text(encoding='utf-8')) if mapping_path.is_file() else {},
            json.loads(display_path.read_text(encoding='utf-8')) if display_path.is_file() else {})


def _catalog_identity(item, name_to_sku, approved_names):
    onec_id = _text(item, 'Ид')
    original_name = _text(item, 'Наименование')
    approved = approved_names.get(onec_id, {})
    renamed = bool(approved and original_name in (approved['original'], approved['display']))
    if renamed:
        original_name = approved['original']
    name = public_name(approved['display'] if renamed else original_name)
    barcode = _text(item, 'Штрихкод')
    sku = _text(item, 'Артикул') or barcode or name_to_sku.get(original_name.casefold()) or onec_id
    return dict(onec_id=onec_id, original_name=original_name, approved_rename=renamed, name=name,
                barcode=barcode, sku=sku, mapped_sku=name_to_sku.get(original_name.casefold()),
                deleted=item.get('Статус') == 'Удален' or _text(item, 'ПометкаУдаления').lower() == 'true')


async def import_catalog(db: AsyncSession, xml_bytes: bytes, *, photo_upload_dir: Path | None = None,
                         plan: CatalogPlan | None = None) -> ImportResult:
    """import.xml: создаёт/обновляет товары. Коммит делает вызывающий код."""
    if plan is not None:
        from hashlib import sha256
        if plan.source_sha256 != sha256(xml_bytes).hexdigest():
            raise ValueError('План карантина относится к другому снимку каталога')
    root = _strip_ns(safe_fromstring(xml_bytes))
    result = ImportResult()
    fallback_cat = None
    name_to_sku, approved_names = _catalog_maps()
    group_to_cat = {
        c.onec_id: c.id for c in (await db.execute(select(Category).where(Category.onec_id.isnot(None)))).scalars()
    }
    categories_by_slug = {c.slug:c.id for c in (await db.execute(select(Category))).scalars()}

    goods = (root.findall('Товары/Товар') if root.tag == 'Каталог'
             else root.findall('Каталог/Товары/Товар'))
    from collections import Counter
    guid_counts = Counter(_text(item, "Ид") for item in goods)
    from app.services.barcode_sync import reconcile, xml_codes
    incoming_codes = []
    photo_items = set(goods)
    for item in root.iter("Товар"):
        identity = _catalog_identity(item, name_to_sku, approved_names)
        onec_id, original_name, approved_rename, name, barcode, sku = (
            identity[k] for k in ('onec_id', 'original_name', 'approved_rename', 'name', 'barcode', 'sku'))
        if not onec_id or not name or "#" in onec_id:
            result.skipped.append(onec_id or "?")
            continue
        if plan is not None and onec_id in plan.excluded_onec_ids:
            result.quarantined.append(onec_id)
            continue
        if identity['deleted']:
            p = await _find_product(db, onec_id, sku)
            if p:
                p.is_active = 0
                result.updated += 1
            continue

        group_ids = [g.text.strip() for g in item.findall("Группы/Ид") if g.text]
        category_id = next((group_to_cat[g] for g in group_ids if g in group_to_cat), None)
        if category_id is None and settings.ONEC_SOURCE_ONLY:
            first_word = re.sub(r'[^a-zа-яё0-9]+', '', name.casefold().split()[0])
            category_id = categories_by_slug.get(first_word)

        product = await _find_product(db, onec_id, sku, barcode)
        already_linked = product is None or product.onec_id == onec_id
        mapped_sku = name_to_sku.get(original_name.casefold())
        if product is None and mapped_sku:
            product = await _find_product(db, onec_id, mapped_sku)
        if product is None:
            if category_id is None:
                fallback_cat = fallback_cat or await _new_items_category(db)
                category_id = fallback_cat.id
            slug = re.sub(r"[^a-z0-9]+", "-", sku.lower()).strip("-") or onec_id
            product = Product(sku=sku, name=name, slug=slug, category_id=category_id, is_active=1, onec_id=onec_id)
            db.add(product)
            result.created += 1
        else:
            product.onec_id = onec_id
            # The previous manual import used 1C's 100-character name field.
            # Keep our full name when the incoming name is just its truncation.
            if approved_rename or (mapped_sku != product.sku and not (len(name) == 100 and product.name.startswith(name))):
                product.name = name
            if category_id:
                product.category_id = category_id
            result.updated += 1
        current_codes = xml_codes(item)
        if current_codes is not None:
            incoming_codes.append((onec_id, current_codes))
        description = _text(item, "Описание")
        if description:
            product.description = description

        await db.flush()
        references = [node.text.strip() for node in item.findall("Картинка") if node.text and node.text.strip()]
        if photo_upload_dir is not None and item in photo_items and references:
            from asyncio import to_thread
            from app.services.excel_prices import guid
            from app.services.photo_import import stage_onec
            try:
                guid(onec_id)
                if not already_linked or guid_counts[onec_id] != 1:
                    raise ValueError('Соответствие GUID для фотографий требует проверки')
                result.photos_staged += await to_thread(stage_onec, product, references, photo_upload_dir)
            except (OSError, ValueError) as exc:
                result.photo_errors += 1
                logger.warning("1С: фото товара %s требует проверки (%s)", product.id, type(exc).__name__)
        mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalars().first()
        if mp:
            mp.name = product.name
        else:
            # The storefront reads moba_prices, so preserve already stored
            # Product prices even if this SKU has never been through Moba.
            db.add(MobaPrice(sku=product.sku, name=name, price=0,
                             our_base=product.price_base, our_card=product.price_card,
                             our_opt=product.price_opt,
                             our_super_opt=product.price_super_opt))
        await db.flush()

    if incoming_codes:
        await reconcile(db, incoming_codes, apply=True)
    catalog_tree.invalidate()
    return result


async def import_offers(db: AsyncSession, xml_bytes: bytes) -> ImportResult:
    """offers.xml: цены и остатки по складам. Коммит делает вызывающий код."""
    root = _strip_ns(safe_fromstring(xml_bytes))
    result = ImportResult()

    price_types = {_text(t, "Ид"): _text(t, "Наименование") for t in root.iter("ТипЦены")}
    cost_type = next((i for i, n in price_types.items() if n == settings.ONEC_PRICE_TYPE_PURCHASE), None)
    def normalized(name):
        return re.sub(r'[^а-яёa-z0-9]+', '', name.casefold().replace('ё', 'е'))

    # 1С may export names as "ОПТ [PARTS_wholesale]" and "Розница [PARTS_Retail]".
    # Use the declared IdTypePrice; never interpret the price list by column position.
    sale_names = {
        'base': {'розница', 'розничная', 'розничнаяцена', 'partsretail'},
        'opt': {'опт', 'оптовая', 'оптоваяцена', 'partswholesale'},
        'super_opt': {'суперопт', 'супероптовая', 'супероптоваяцена',
                      'partssuperopt', 'partssuperwholesale'},
    }

    def price_name_variants(name):
        return {normalized(name), normalized(name.split('[', 1)[0]),
                *[normalized(alias) for alias in re.findall(r'\[([^]]+)\]', name)]}

    sale_type_ids = {}
    for tier, variants in sale_names.items():
        matching = [price_id for price_id, name in price_types.items()
                    if price_id != cost_type and price_name_variants(name) & variants]
        if len(matching) == 1:
            sale_type_ids[tier] = matching[0]
        elif len(matching) > 1:
            logger.warning("1С: несколько видов цен для %s — пропущено: %s", tier, matching)

    cities = (await db.execute(select(City))).scalars().all()
    warehouses = {_text(w, "Ид"): _text(w, "Наименование") for w in root.iter("Склад") if _text(w, "Ид")}
    city_by_wh: dict[str, int] = {}
    for wh_id, wh_name in warehouses.items():
        city = next((c for c in cities if c.onec_warehouse_id == wh_id), None) or next(
            (c for c in cities if c.name.lower() in wh_name.lower()), None
        )
        if city:
            city_by_wh[wh_id] = city.id
    for c in cities:
        if c.onec_warehouse_id:
            city_by_wh.setdefault(c.onec_warehouse_id, c.id)

    for offer in root.iter("Предложение"):
        raw_id = _text(offer, "Ид")
        if "#" in raw_id:
            result.skipped.append(raw_id)
            continue  # характеристики нельзя молча смешивать с базовым товаром
        onec_id = _product_id(raw_id)
        product = await _find_product(db, onec_id, _text(offer, "Артикул"))
        if not product:
            result.skipped.append(onec_id)
            continue

        prices = {}
        for price in offer.findall("Цены/Цена"):
            value = _decimal(_text(price, "ЦенаЗаЕдиницу"))
            if value is not None:
                prices[_text(price, "ИдТипаЦены")] = value
        # Lock protects cost and all selling tiers. Stock updates below remain active.
        from app.services.onec_glass_prices import protective_glass, import_glass_prices
        glass = protective_glass(product.name)
        if glass:
            mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalars().first()
            if mp is None:
                mp = MobaPrice(sku=product.sku, name=product.name, price=0)
                db.add(mp)
            changed, _ = import_glass_prices(product, mp, {'retail':prices.get(sale_type_ids.get('base')),
                                                           'wholesale':prices.get(sale_type_ids.get('opt'))})
            result.prices += len(changed)
        if not glass and not getattr(settings, 'COMPETITIVE_PRICING_ENABLED', False) and not settings.ONEC_SOURCE_ONLY and not product.prices_locked:
            mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku))).scalars().first()
            cost = prices.get(cost_type) if cost_type else None
            if cost is not None and cost > 0 and product.purchase_price != cost:
                product.purchase_price = cost
                result.prices += 1

            if mp is None and any(prices.get(pid) for pid in sale_type_ids.values()):
                # A product may have been created outside import_catalog.
                mp = MobaPrice(sku=product.sku, name=product.name, price=0,
                               price_source='unknown', our_base=product.price_base,
                               our_card=product.price_card, our_opt=product.price_opt,
                               our_super_opt=product.price_super_opt)
                db.add(mp)

            changed_sale_price = False
            if mp is not None:
                for tier, price_id in sale_type_ids.items():
                    incoming = prices.get(price_id)
                    if incoming is None or incoming <= 0:
                        continue
                    override_col = 'override_' + tier
                    seen_col = 'onec_seen_' + tier
                    current_col = {'base': 'our_base', 'opt': 'our_opt',
                                   'super_opt': 'our_super_opt'}[tier]
                    product_col = {'base': 'price_base', 'opt': 'price_opt',
                                   'super_opt': 'price_super_opt'}[tier]
                    previous = getattr(mp, seen_col)
                    current = getattr(mp, current_col) or getattr(product, product_col)
                    if previous is None:
                        # The first incoming price is a baseline, not a manual change.
                        # Exception: an entirely unpriced tier can be initialized from 1C.
                        changed = current is None and not _positive(mp.price)
                    else:
                        # A matching site price is an echo, not an instruction to overwrite.
                        changed = incoming != previous and (current is None or incoming != current)
                    if changed:
                        from app.services.pricing import round_money
                        setattr(mp, override_col, round_money(incoming))
                        if settings.ONEC_SOURCE_ONLY:
                            # This value already exists in 1C. Publish just this
                            # tariff; derive others in the verified OData job.
                            setattr(mp, current_col, round_money(incoming))
                            setattr(product, product_col, round_money(incoming))
                            if tier == 'base':
                                mp.our_card = product.price_card = round_money(incoming)
                        changed_sale_price = True
                        result.prices += 1
                    setattr(mp, seen_col, incoming)
                if changed_sale_price:
                    mp.price_source = 'manual'
                if (not settings.ONEC_SOURCE_ONLY and settings.MOBA_AUTO_PRICING_ENABLED
                        and (mp.price > 0 or any(_positive(getattr(mp, 'override_' + t, None))
                                         for t in ('base', 'opt', 'super_opt')))):
                    assign_prices(mp, product, reference_prices(mp.price,
                                                                 purchase_price=product.purchase_price))

        if not settings.ONEC_IMPORT_STOCKS or settings.ONEC_SOURCE_ONLY:
            # The verified OData snapshot applies availability together with
            # outstanding site holds. A second raw CommerceML writer would
            # overwrite those holds and make the same goods saleable again.
            await db.flush()
            continue
        # Остатки: <Склад ИдСклада=".." КоличествоНаСкладе=".."/> или <Остатки><Остаток><Склад><Ид/><Количество/>
        per_city: dict[int, int] = {}
        for wh in offer.findall("Склад"):
            city_id = city_by_wh.get(wh.get("ИдСклада", ""))
            qty = _decimal(wh.get("КоличествоНаСкладе", ""))
            if city_id and qty is not None and qty == qty.to_integral_value():
                per_city[city_id] = per_city.get(city_id, 0) + int(qty)
        for rest in ([] if per_city else offer.findall("Остатки/Остаток/Склад")):
            city_id = city_by_wh.get(_text(rest, "Ид"))
            qty = _decimal(_text(rest, "Количество"))
            if city_id and qty is not None and qty == qty.to_integral_value():
                per_city[city_id] = per_city.get(city_id, 0) + int(qty)
        if not per_city and settings.ONEC_DEFAULT_CITY_ID:
            qty = _decimal(_text(offer, "Количество"))
            if qty is not None and qty == qty.to_integral_value():
                per_city[settings.ONEC_DEFAULT_CITY_ID] = int(qty)

        for city_id, qty in per_city.items():
            qty = max(qty, 0)
            stock = (
                await db.execute(select(Stock).where(Stock.product_id == product.id, Stock.city_id == city_id))
            ).scalar_one_or_none()
            old = stock.quantity if stock else 0
            if stock:
                stock.quantity = qty
            else:
                db.add(Stock(product_id=product.id, city_id=city_id, quantity=qty))
            if qty != old:
                db.add(InventoryTransaction(
                    product_id=product.id, type=TransactionType.ADJUSTMENT, quantity=qty - old,
                    to_city_id=city_id if qty > old else None, from_city_id=city_id if qty < old else None,
                    notes="Остаток из 1С",
                ))
            result.stocks += 1
        await db.flush()

    catalog_tree.invalidate()
    return result


# ───────────────────────── Выгрузка заказов ─────────────────────────


async def pending_orders(db: AsyncSession) -> list[Order]:
    """Заказы, которые 1С ещё не забрала (кроме отменённых до выгрузки)."""
    return (
        await db.execute(
            select(Order)
            .options(selectinload(Order.items).selectinload(OrderItem.product), selectinload(Order.city))
            .where(Order.onec_exported_at.is_(None), Order.status != OrderStatus.CANCELLED)
            .order_by(Order.id)
            .limit(100)  # Bound response size; subsequent cycles export the next batch.
        )
    ).scalars().all()


def _validate_export_order(order: Order) -> None:
    """Fail closed rather than producing an order with incorrect prices or IDs."""
    if not order.items:
        raise ValueError(f'1C order #{order.id} has no lines')
    line_total = Decimal('0')
    for item in order.items:
        product = item.product
        if not product:
            raise ValueError(f'1C order #{order.id}: product is missing')
        if settings.ONEC_SOURCE_ONLY and not product.onec_id:
            raise ValueError(f'1C order #{order.id}: product {product.id} has no 1C identifier')
        quantity = Decimal(str(item.quantity))
        price = Decimal(str(item.price_at_time))
        if (not quantity.is_finite() or quantity <= 0 or quantity != quantity.to_integral_value()
                or not price.is_finite() or price <= 0):
            raise ValueError(f'1C order #{order.id}: invalid quantity or price')
        line_total += quantity * price
    total = Decimal(str(order.total_amount))
    if not total.is_finite() or total != line_total:
        raise ValueError(f'1C order #{order.id}: order total differs from line totals')


def _xml_safe_text(value: str) -> str:
    """Keep XML 1.0 allowed characters, excluding invalid controls/surrogates."""
    return ''.join(ch for ch in value if ch in '\t\n\r'
                   or 0x20 <= ord(ch) <= 0xD7FF
                   or 0xE000 <= ord(ch) <= 0xFFFD
                   or 0x10000 <= ord(ch) <= 0x10FFFF)


def orders_xml(orders: list[Order]) -> bytes:
    """КоммерческаяИнформация с документами «Заказ товара» (CommerceML 2.08)."""
    for order in orders:
        _validate_export_order(order)
    now = datetime.now()
    root = ET.Element("КоммерческаяИнформация", {"ВерсияСхемы": CML_VERSION, "ДатаФормирования": now.strftime("%Y-%m-%dT%H:%M:%S")})
    for o in orders:
        doc = ET.SubElement(root, "Документ")
        for tag, value in (
            ("Ид", f"site-order-{o.id}"),
            ("Номер", str(o.id)),
            ("Дата", o.created_at.strftime("%Y-%m-%d")),
            ("Время", o.created_at.strftime("%H:%M:%S")),
            ("ХозОперация", "Заказ товара"),
            ("Роль", "Продавец"),
            ("Валюта", "руб"),
            ("Курс", "1"),
            ("Сумма", f"{o.total_amount:.2f}"),
            ("Комментарий", f"Заказ с сайта #{o.id}. Город: {o.city.name if o.city else '—'}. Адрес: {o.address or 'самовывоз'}"),
        ):
            ET.SubElement(doc, tag).text = value
        agents = ET.SubElement(ET.SubElement(doc, "Контрагенты"), "Контрагент")
        ET.SubElement(agents, "Ид").text = f"site-user-{o.user_id or 'guest'}"
        ET.SubElement(agents, "Наименование").text = o.customer_name
        ET.SubElement(agents, "ПолноеНаименование").text = o.customer_name
        ET.SubElement(agents, "Роль").text = "Покупатель"
        contact = ET.SubElement(ET.SubElement(agents, "Контакты"), "Контакт")
        ET.SubElement(contact, "Тип").text = "Телефон рабочий"
        ET.SubElement(contact, "Значение").text = o.customer_phone

        goods = ET.SubElement(doc, "Товары")
        for it in o.items:
            g = ET.SubElement(goods, "Товар")
            p = it.product
            ET.SubElement(g, "Ид").text = (p.onec_id if p and p.onec_id else (p.sku if p else str(it.product_id)))
            ET.SubElement(g, "Артикул").text = p.sku if p else ""
            ET.SubElement(g, "Наименование").text = p.name if p else f"Товар #{it.product_id}"
            ET.SubElement(g, "БазоваяЕдиница", {"Код": "796", "НаименованиеПолное": "Штука"}).text = "шт"
            ET.SubElement(g, "ЦенаЗаЕдиницу").text = f"{it.price_at_time:.2f}"
            ET.SubElement(g, "Количество").text = str(it.quantity)
            ET.SubElement(g, "Сумма").text = f"{it.price_at_time * it.quantity:.2f}"
            props = ET.SubElement(ET.SubElement(g, "ЗначенияРеквизитов"), "ЗначениеРеквизита")
            ET.SubElement(props, "Наименование").text = "ТипНоменклатуры"
            ET.SubElement(props, "Значение").text = "Товар"

        reqs = ET.SubElement(doc, "ЗначенияРеквизитов")
        for name, value in (("Статус заказа", o.status.name), ("Тип заказа", o.order_type.name)):
            r = ET.SubElement(reqs, "ЗначениеРеквизита")
            ET.SubElement(r, "Наименование").text = name
            ET.SubElement(r, "Значение").text = value
    # XML 1.0 forbids most ASCII control characters and lone surrogates.
    # A customer name or address must never break the entire CommerceML batch.
    for element in root.iter():
        if element.text:
            element.text = _xml_safe_text(element.text)
        if element.tail:
            element.tail = _xml_safe_text(element.tail)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


async def mark_exported(db: AsyncSession, order_ids: list[int]) -> None:
    if not order_ids:
        return
    # Duplicate success acknowledgements must not rewrite the original receipt
    # timestamp. Keep the first confirmed transport acknowledgement immutable.
    for o in (await db.execute(select(Order).where(
        Order.id.in_(order_ids), Order.onec_exported_at.is_(None)
    ).with_for_update())).scalars():
        o.onec_exported_at = datetime.now()


def new_session_token() -> str:
    return uuid.uuid4().hex


async def price_feed(db: AsyncSession, *, locked_only: bool = False) -> dict:
    """Website's current selling prices, including locked manual products.

    This is a read-only feed; 1C UT11 needs a separately configured importer.
    """
    query = (select(Product, MobaPrice)
             .outerjoin(MobaPrice, Product.sku == MobaPrice.sku)
             .where(Product.is_active == 1, Product.price_base.isnot(None),
                    Product.price_opt.isnot(None))
             .order_by(Product.id))
    if locked_only:
        query = query.where(Product.prices_locked.is_(True))
    rows = (await db.execute(query)).all()
    items = []
    for p, mp in rows:
        items.append(dict(
            id=p.onec_id,
            sku=p.sku,
            name=public_name(p.name),
            retail=float(p.price_base),
            wholesale=float(p.price_opt),
            purchase=float(p.purchase_price) if p.purchase_price is not None else None,
            super_wholesale=float(p.price_super_opt) if p.price_super_opt is not None else None,
            super_status='ready' if p.price_super_opt is not None else 'purchase_price_required',
            prices_locked=bool(p.prices_locked),
            wholesale_locked=bool(p.prices_locked if p.wholesale_locked is None else p.wholesale_locked),
            retail_locked=bool(p.prices_locked if p.retail_locked is None else p.retail_locked),
            parsed_at=mp.parsed_at.isoformat() if mp and mp.parsed_at else None,
        ))
    return dict(version=1, currency='RUB', price_types=['Розница', 'ОПТ', 'СуперОПТ'], items=items)
