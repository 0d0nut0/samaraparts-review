"""
Поиск товаров по ключевым словам (витрина, подсказки, приход/списание в админке).

Запрос разбивается на слова. Для слов допускается одна опечатка, номера моделей совпадают целиком:
- латиница и цифры ищутся как целое слово: «11» не находит «110», «c67» находит «C53/C67»;
- русские слова сводятся к основе («рамке» → «рамк») и расширяются синонимами («акб» → «аккумулятор»);
- предлоги («в», «для», «с» …) отбрасываются.
Ранжирование: точный артикул → артикул с префикса → название начинается с типа детали →
меньше «лишних» модификаторов модели (Pro, Max, Plus… которых нет в запросе) → короче название.

Пример: «iPhone 11 дисплей», «realme c67 акб», «honor 10i дисплей в рамке», «iPhone 13 pro max шлейф», «BTT-PMIG110-HC».
"""
import re

from sqlalchemy import and_, or_, case, exists, false, func, literal
from sqlalchemy.sql.elements import ColumnElement

from app.models import MobaPrice, Product, Stock

STOPWORDS = {"в", "во", "на", "для", "с", "со", "и", "из", "по", "к", "от", "под", "без"}

# Синонимы: основа слова в запросе → основы, которые ищем в названиях
SYNONYMS = {
    "оригинал": ["оригинал", "or", "or100", "sp"],
    "акб": ["аккумулятор", "акб", "батаре"],
    "аккум": ["аккумулятор", "акб"],
    "батар": ["батаре", "аккумулятор"],
    "диспл": ["диспле", "экран"],
    "экран": ["диспле", "экран"],
    "модул": ["диспле", "модул"],
    "тач": ["тачскрин"],
    "тачскрин": ["тачскрин"],
    "крышк": ["крышк"],
    "корпус": ["корпус", "крышк"],
    "зарядк": ["заряд", "системн"],  # «шлейф зарядки» в названиях — «на системный разъем»
    "заряд": ["заряд", "системн"],
    "разъем": ["разъем", "разъём"],
    "разъём": ["разъем", "разъём"],
    "стекл": ["стекл"],
    "шлейф": ["шлейф"],
    "камер": ["камер"],
    "динамик": ["динамик"],
    "рамк": ["рамк"],
    "наушник": ["наушник", "гарнитур"],
    "пауэрбанк": ["power bank", "внешн"],
    # бренды кириллицей
    "айфон": ["iphone"],
    "айпад": ["ipad"],
    "самсунг": ["samsung"],
    "ксиоми": ["xiaomi"],
    "сяоми": ["xiaomi"],
    "редми": ["redmi"],
    "хонор": ["honor"],
    "хуавей": ["huawei"],
    "реалми": ["realme"],
    "техно": ["tecno"],
    "инфиникс": ["infinix"],
    "поко": ["poco"],
    "ноут": ["note"],
    "нот": ["note"],
    "нокиа": ["nokia"],
    "моторола": ["motorola"],
    "виво": ["vivo"],
    "оппо": ["oppo"],
    "ван": ["one"],
    "плюс": ["plus"],
    "про": ["pro"],
    "макс": ["max"],
    "мини": ["mini"],
    "лайт": ["lite"],
}

# Кириллица, похожая на латиницу: «а51», «с67», «м31», набранные в русской раскладке, — это A51, C67, M31
LOOKALIKE = str.maketrans("авекмнорстух", "abekmhopctyx")
# Слитно набранные модель и номер: «iphone11» → «iphone 11», «redmi9a» → «redmi 9a», «11pro» → «11 pro»
GLUED = re.compile(r"^([a-zа-я]{4,})(\d.*)$")

# Модификаторы модели: если их нет в запросе, такие товары опускаются ниже
QUALIFIERS = ("pro", "max", "plus", "mini", "lite", "ultra", "se", "fe", "prime", "neo", "air")

ENDINGS = sorted(
    ("ами", "ями", "ого", "ему", "ыми", "ими", "ах", "ях", "ов", "ев", "ей", "ой", "ый", "ий", "ая", "яя",
     "ое", "ее", "ые", "ие", "ом", "ем", "ам", "ям", "а", "я", "ы", "и", "е", "у", "ю", "о", "ь"),
    key=len, reverse=True,
)

TOKEN_RE = re.compile(r"[0-9a-zа-яё]+", re.IGNORECASE)
ARTICLE_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z\-_.]{2,}$")


def _stem(word: str) -> str:
    if len(word) <= 4:
        return word
    for e in ENDINGS:
        if word.endswith(e) and len(word) - len(e) >= 3:
            return word[: -len(e)]
    return word


BRANDS = {
    "iphone", "ipad", "apple", "samsung", "galaxy", "xiaomi", "redmi", "poco", "honor",
    "huawei", "realme", "tecno", "infinix", "motorola", "nokia", "vivo", "oppo", "remax",
}
LAYOUT = str.maketrans("qwertyuiopasdfghjklzxcvbnm", "йцукенгшщзфывапролдячсмить")
REVERSE_LAYOUT = {value: key for key, value in LAYOUT.items()}
MODEL_SUFFIXES = {
    "promax": ("pro", "max"), "промакс": ("про", "макс"),
    **{word: (word,) for word in (*QUALIFIERS, "про", "макс", "мини", "плюс", "лайт")},
}
SUFFIX_PATTERN = "|".join(sorted(MODEL_SUFFIXES, key=len, reverse=True))
NUMBER_SUFFIX = re.compile(r"^([a-zавекмнорстух]{0,2}[0-9]+)(" + SUFFIX_PATTERN + r")$")
GLUED_BRANDS = "|".join(sorted(BRANDS))
# Normalize joined brand/model names stored in the catalog, too.
MODEL_NAME = func.regexp_replace(MobaPrice.name, r"\m(" + GLUED_BRANDS + r")(?=[0-9])", r"\1 ", "gi")
MODEL_NAME = func.regexp_replace(MODEL_NAME, r"\m([a-z]{0,2}[0-9]+)(?=(?:" + SUFFIX_PATTERN + r")\M)", r"\1 ", "gi")
MODEL_NAME = func.regexp_replace(MODEL_NAME, r"\mpromax\M", "pro max", "gi")


def _query_words(word: str) -> list[str]:
    if glued := GLUED.fullmatch(word):
        return [glued[1], *_query_words(glued[2])]
    if suffix := NUMBER_SUFFIX.fullmatch(word):
        return [suffix[1], *MODEL_SUFFIXES[suffix[2]]]
    return list(MODEL_SUFFIXES.get(word, (word,)))


def parse(query: str) -> dict:
    q = (query or "").strip()[:100]
    latin, cyr = [], []
    normalized = re.sub(r"\b([ascmасм])\s+([0-9]{2,})\b", r"\1\2", q.lower().replace("ё", "е"))
    for word in TOKEN_RE.findall(normalized)[:8]:
        for w in _query_words(word):
            if w in STOPWORDS:
                continue
            if re.search(r"\d", w) and re.fullmatch(r"[0-9a-zавекмнорстух]+", w):
                w = w.translate(LOOKALIKE)
            layout = w.translate(LAYOUT if w.isascii() else REVERSE_LAYOUT)
            if w not in BRANDS and w not in SYNONYMS and (
                layout in BRANDS or _stem(layout) in SYNONYMS
            ):
                w = layout
            if w.isascii():
                latin.append(w)
            else:
                cyr.append(w if w in SYNONYMS else _stem(w))
    return {"raw": q, "latin": list(dict.fromkeys(latin)), "cyr": list(dict.fromkeys(cyr)),
            "article": q if ARTICLE_RE.fullmatch(q) else None}


def _edits(word: str, alphabet: str) -> str:
    """A bounded regex for a single insertion, deletion, replacement or transposition."""
    return "|".join(sorted({
        *(word[:i] + alphabet + word[i:] for i in range(len(word) + 1)),
        *(word[:i] + alphabet + "?" + word[i + 1:] for i in range(len(word))),
        *(word[:i] + word[i + 1] + word[i] + word[i + 2:] for i in range(len(word) - 1)),
    }))


def _name_word(word: str):
    return MODEL_NAME.op("~*")(r"\m" + word + r"\M")


def _sku_prefix(article: str):
    return func.upper(MobaPrice.sku).startswith(article.upper(), autoescape=True)


def _variants(stem: str) -> list[str]:
    return SYNONYMS.get(stem) or next((v for k, v in SYNONYMS.items() if stem.startswith(k)), None) or [stem]


# libc's C collation does not case-fold Cyrillic. Use the same expression in
# candidate selection and ranking, including databases initialized with C.
CYRILLIC_UPPER = 'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ'
CYRILLIC_NAME = func.translate(MobaPrice.name, CYRILLIC_UPPER, CYRILLIC_UPPER.lower())


def _cyr_exact(variants: list[str]):
    return or_(*(_name_word(v) if v.isascii() else CYRILLIC_NAME.ilike(f"%{v}%") for v in variants))


def _terms(parsed: dict):
    for word in parsed["latin"]:
        exact = _name_word(word)
        if re.fullmatch(r'[a-z]\d{3}', word):
            exact = or_(exact, _name_word(word + '[a-z]'))
        fuzzy = exact
        if 4 <= len(word) <= 24 and word.isalpha() and word not in BRANDS and word not in QUALIFIERS:
            fuzzy = or_(exact, _name_word("(?:" + _edits(word, "[a-z]") + ")"))
        if word.isdigit() and len(word) >= 4:
            exact = fuzzy = or_(exact, _sku_prefix(word))
        yield exact, fuzzy
    for stem in parsed["cyr"]:
        exact = _cyr_exact(_variants(stem))
        fuzzy = exact
        if 4 <= len(stem) <= 24 and stem.isalpha() and stem not in SYNONYMS:
            pattern = _edits(stem, "[а-яё]")
            aliases = [v for key in SYNONYMS if re.fullmatch(pattern, key) for v in SYNONYMS[key]]
            fuzzy = or_(exact, CYRILLIC_NAME.op("~*")(r"\m(?:" + pattern + r")[а-яё]*\M"),
                        _cyr_exact(aliases) if aliases else false())
        yield exact, fuzzy


def _barcode_match(article):
    from app.models.product import ProductBarcode
    alias = exists().where(ProductBarcode.product_id == Product.id, ProductBarcode.value == article)
    return exists().where(Product.sku == MobaPrice.sku, or_(Product.barcode == article, alias))


def _historical_name_match(parsed):
    # Keep old invoice names searchable without mixing supplier notes or prices
    # into the product name. Standard 1C imports preserve this source-name line.
    legacy = func.regexp_replace(Product.description, r'\n.*', '', 's')
    cyr = func.translate(legacy, CYRILLIC_UPPER, CYRILLIC_UPPER.lower())
    terms = [legacy.op('~*')(r"\m" + re.escape(word) + r"\M") for word in parsed['latin']]
    for stem in parsed['cyr']:
        terms.append(or_(*(legacy.op('~*')(r"\m" + re.escape(v) + r"\M") if v.isascii()
                           else cyr.ilike('%' + v + '%') for v in _variants(stem))))
    if not terms: return false()
    return exists().where(Product.sku == MobaPrice.sku,
                          Product.description.startswith('Исходное наименование:'), *terms)


def conditions(query: str) -> list[ColumnElement]:
    """SKU matches are literal. Device numbers are never spell-corrected."""
    p = parse(query)
    terms = [fuzzy for _, fuzzy in _terms(p)]
    if p["article"]:
        prefix = or_(_sku_prefix(p["article"]), _barcode_match(p["article"]))
        return [or_(prefix, and_(*terms), _historical_name_match(p))] if terms else [prefix]
    return [or_(and_(*terms), _historical_name_match(p))] if terms else ([false()] if p["raw"] else [])


def score(query: str) -> ColumnElement:
    p = parse(query)
    parts = [literal(0)]
    if p["article"]:
        parts.append(case((_barcode_match(p["article"]), 60000), else_=0))
        parts.append(case((func.upper(MobaPrice.sku) == p["article"].upper(), 50000), else_=0))
        parts.append(case((_sku_prefix(p["article"]), 20000), else_=0))
    parts.extend(case((exact, 2000), else_=0) for exact, _ in _terms(p))
    first_type = True
    for stem in p["cyr"]:
        variants = _variants(stem)
        if all(v.isascii() for v in variants):
            continue
        prefix = or_(*(CYRILLIC_NAME.ilike(f"{v}%") for v in variants))
        if 4 <= len(stem) <= 24 and stem.isalpha() and stem not in SYNONYMS:
            prefix = or_(prefix, CYRILLIC_NAME.op("~*")(r"^(?:" + _edits(stem, "[а-яё]") + r")"))
        parts.append(case((prefix, 600 if first_type else 15), else_=0))
        first_type = False
    model = [*p["latin"], *(v for stem in p["cyr"] for v in _variants(stem) if v in QUALIFIERS)]
    # Brand aliases may appear before the number even though parse separates scripts.
    if len(model) == 1:
        model = [*(v for stem in p["cyr"] for v in _variants(stem) if v in BRANDS), *model]
    if len(model) > 1:
        phrase = r"[\s/\-]+".join(model)
        parts.append(case((_name_word(phrase), 240), else_=0))
    for qual in QUALIFIERS:
        if qual not in model:
            parts.append(case((_name_word(qual), -40), else_=0))
    parts.append(availability())
    expr = parts[0]
    for part in parts[1:]:
        expr = expr + part
    return expr


def availability() -> ColumnElement:
    """+300 — есть цена, +200 — есть на складе в любом городе."""
    in_stock = exists().where(Product.sku == MobaPrice.sku, Stock.product_id == Product.id, Stock.quantity > 0)
    return case((or_(MobaPrice.our_base > 0, MobaPrice.sp_retail > 0), 300), else_=0) + case((in_stock, 200), else_=0)


def order_by(query: str) -> list:
    return [score(query).desc(), func.length(MobaPrice.name), MobaPrice.id]
