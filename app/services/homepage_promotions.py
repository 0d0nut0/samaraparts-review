"""Read-only, stock-aware homepage promotions based on the verified SP collection."""
from datetime import timedelta
from urllib.parse import urlencode

from app.services.service_original import ROOT_SLUG


def fresh_preorder(product, now):
    stamp = getattr(product, "sp_checked_at", None)
    if not stamp or stamp.tzinfo is None:
        return False
    return bool(
        product.sp_source and product.sp_delivery and not product.sp_preorder_paused
        and product.sp_retail and product.sp_retail > 0
        and product.sp_wholesale and product.sp_wholesale > 0
        and now.date() - timedelta(days=1) <= stamp.astimezone(now.tzinfo).date() <= now.date()
    )


def build_promotions(root, offers):
    """Offers: SKU -> (local stock, fresh preorder, verified local image or None)."""
    if root is None or root.slug != ROOT_SLUG or not root.sku_members:
        return []

    def make_slide(node, title, lead, allow_empty=False):
        entries = [offers[sku] for sku in dict.fromkeys(node.sku_members or ()) if sku in offers]
        local = sum(bool(item[0]) for item in entries)
        preorder = sum(bool(item[1]) and not item[0] for item in entries)
        if not (local or preorder or allow_empty):
            return None
        image = next((item[2] for item in entries if item[0] and item[2]), None)
        image = image or next((item[2] for item in entries if item[1] and item[2]), None)
        params = {"cat": node.slug}
        if local and not preorder:
            params["in_stock"] = "1"
        elif preorder and not local:
            params["availability"] = "preorder"
        return dict(id=node.slug, title=title, lead=lead, local=local,
                    preorder=preorder, image=image, url="/catalog?" + urlencode(params))

    slides = [make_slide(root, "Service Pack / SP",
                         "Оригинальные сервисные запчасти для профессионального ремонта.",
                         allow_empty=True)]
    children = []
    for child in root.children:
        slide = make_slide(child, child.name + " SP", "Выберите запчасть под модель устройства.")
        if slide:
            children.append(slide)
    children.sort(key=lambda s: (not bool(s["local"]), -(s["local"] + s["preorder"]), s["id"]))
    for slide in slides + children[:1]:
        slide.update(group="sp", kicker="ПАРТС / SERVICE PACK", cta="Смотреть SP", mark="SP", theme="sp")
    return slides + children[:1]


PHONE_ROOT = "razdel-zapchasti-telefony"
ACCESSORY_ROOT = "razdel-aksessuary"
ANDROID_BRANDS = ("Samsung", "Xiaomi", "Honor", "Huawei", "Realme", "Infinix", "Tecno", "OPPO", "Vivo")


def build_storefront_promotions(sp_slides, rows, phone_ids, accessory_ids):
    """Rows are priced, visible, local-stock non-SP products only.
    Each row is (category id, name, local image); no personal tariffs.
    """
    phones = [r for r in rows if r[0] in phone_ids]
    accessories = [r for r in rows if r[0] in accessory_ids]
    iphone = [r for r in phones if "iphone" in r[1].casefold()]
    slides = list(sp_slides)

    def add(key, group, title, lead, kicker, cta, mark, theme, matches, params):
        if not matches:
            return
        slides.append(dict(id=key, group=group, title=title, lead=lead, kicker=kicker,
                           cta=cta, mark=mark, theme=theme, local=len(matches), preorder=0,
                           image=next((r[2] for r in matches if r[2]), None),
                           url="/catalog?" + urlencode({**params, "in_stock": "1"})))

    for key, word, title, mark in (
        ("iphone-displays", "диспле", "Дисплеи iPhone", "OLED"),
        ("iphone-batteries", "аккумулятор", "Аккумуляторы iPhone", "АКБ"),
    ):
        matching = [r for r in iphone if word in r[1].casefold()]
        add(key, "iphone", title, "Комплектующие для ежедневных ремонтов.", "ПАРТС / IPHONE",
            "Выбрать запчасти", mark, "iphone", matching, {"cat": PHONE_ROOT, "q": "iPhone " + ("дисплей" if key.endswith("displays") else "акб")})
    android = []
    for brand in ANDROID_BRANDS:
        matches = [r for r in phones if brand.casefold() in r[1].casefold() and "iphone" not in r[1].casefold()]
        if matches:
            android.append((brand, matches))
    if android:
        brand, matching = max(android, key=lambda x: len(x[1]))
        add("android-" + brand.lower(), "android", "Запчасти " + brand,
            "Подберите детали для ремонта Android.", "ПАРТС / ANDROID", "Смотреть запчасти",
            "AND", "android", matching, {"cat": PHONE_ROOT, "q": brand})
    add("ready-stock", "stock", "Всё для ремонта", "Выбирайте запчасти с реального склада.",
        "ПАРТС / САМАРА", "Смотреть наличие", "PARTS", "stock", phones, {"cat": PHONE_ROOT, "sort": "newest"})
    breaking = [r for r in accessories if "breaking" in r[1].casefold()]
    add("breaking", "accessories", "Breaking", "Зарядные устройства, кабели и другие аксессуары.",
        "ПАРТС / BREAKING", "Смотреть Breaking", "BRK", "accessories", breaking, {"cat": ACCESSORY_ROOT, "brand": "Breaking"})
    add("accessories", "accessories", "Аксессуары", "Дополните заказ полезными аксессуарами.",
        "ПАРТС / ACCESSORIES", "Смотреть аксессуары", "ACC", "accessories", accessories, {"cat": ACCESSORY_ROOT})
    return slides
