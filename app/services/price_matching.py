"""Сопоставление референсных цен и оценка наценки по подтверждённым закупкам.

Из названий не удаляются модели, цвета, ёмкости, комплектация и качество.
Нечёткие совпадения не назначают цену автоматически.
"""
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from app.services.pricing import round_money


def normalize_name(name: str) -> str:
    text = unicodedata.normalize('NFKC', name or '').casefold().replace('ё', 'е')
    text = re.sub(r'\bapple\s+(?=iphone|ipad|ipod|airpods|watch)', '', text)
    text = re.sub(r'\bsamsung\s+galaxy\b', 'samsung', text)
    text = re.sub(r'\bor\s*100\s*%?', 'or100', text)
    # A plus sign is part of the model (S10+ and S10 are different parts).
    text = text.replace('+', ' plus ')
    text = re.sub(r'(?<=\d)plus\b', ' plus', text)
    aliases = {'акб': 'аккумулятор', 'premium': 'премиум', 'прем': 'премиум',
               'ориг': 'or', 'оригинал': 'or', 'orig': 'or', 'original': 'or',
               'черн': 'черный', 'бел': 'белый'}
    tokens = re.findall(r'[a-zа-я0-9]+', text)
    return ' '.join(aliases.get(token, token) for token in tokens if token != 'для')


def identity_tokens(name: str) -> tuple:
    # Word order is immaterial only when every token (including repetitions)
    # matches. In particular, "без рамки" never becomes "с рамкой".
    return tuple(sorted(normalize_name(name).split()))


def strict_identity_tokens(name: str) -> tuple:
    """Equivalent spelling only. Keep model codes, quality, colour and bundles."""
    text = unicodedata.normalize('NFKC', name or '').casefold().replace('ё', 'е')
    text = re.sub(r'\bin[- ]?cell\b', 'incell', text)
    text = re.sub(r'\b(?:модуль с рамкой|в рамке)\b', 'с рамкой', text)
    text = re.sub(r'\bв сборе с тачскрином\b|\+\s*тач(?:скрин)?\b', 'с тачскрином', text)
    text = re.sub(r'\b(?:сервис пак|service pack)\b', 'sp', text)
    text = re.sub(r'\b((?:full\s+)?(?:hd|fhd|qhd))\+', r'\1', text)
    return identity_tokens(text)


def identity_conflicts(own_name: str, supplier_name: str) -> tuple[str, ...]:
    """Reject explicit incompatible variants even in an old supplied alias."""
    own = set(strict_identity_tokens(own_name))
    supplier = set(strict_identity_tokens(supplier_name))
    conflicts = []
    for label, variants in (
        ('panel', {'oled', 'amoled', 'incell', 'tft', 'soft', 'hard'}),
        ('quality', {'or', 'or100', 'fog', 'премиум', 'oem', 'sp'}),
        ('platform', {'4g', '5g'}),
        ('model_variant', {'pro', 'max', 'plus', 'ultra', 'mini', 'lite'}),
        ('colour', {'черный', 'белый', 'синий', 'красный', 'зеленый', 'серый', 'золотой', 'розовый', 'фиолетовый'}),
    ):
        a, b = own & variants, supplier & variants
        if a != b and ((a and b) or label in ('panel', 'model_variant')):
            conflicts.append(label)
    codes = lambda tokens: {t for t in tokens if re.fullmatch(r'(?:[a-z]{1,5}\d+[a-z0-9]*|\d{4,}[a-z][a-z0-9]*)', t)
                            and t not in {'or100'} and not t.startswith('ios') and not t.endswith(('mah', 'hz'))}
    a, b = codes(own), codes(supplier)
    if a and b and not a <= b:
        conflicts.append('model_code')
    def frame(name):
        text = name.casefold()
        if re.search(r'без\s+рамк', text):
            return 'without'
        if re.search(r'(?:с|в)\s+рамк', text):
            return 'with'
        if re.search(r'\bмодуль\b', text) and not text.startswith('дисплейный модуль'):
            return 'with'
        if re.search(r'в сборе с тачскрином|\+\s*тач', text):
            return 'without'
        return None
    a, b = frame(own_name), frame(supplier_name)
    if a and b and a != b:
        conflicts.append('frame')
    part_codes = battery_codes(own_name)
    if part_codes and part_codes <= battery_codes(supplier_name) and battery_quality(own_name) == battery_quality(supplier_name):
        conflicts = [value for value in conflicts if value not in ('model_code', 'platform', 'model_variant')]
    return tuple(conflicts)


def battery_codes(name: str) -> frozenset[str]:
    text = unicodedata.normalize('NFKC', name or '').upper()
    values = re.findall(r'\b(?:EB-[A-Z0-9]+|HB\d+[A-Z0-9]*|BLP\d+|B[NPM]\d+[A-Z0-9]*|B\d{3}[A-Z]{1,3}|L\d{2}[A-Z]\d{2}[A-Z]\d{1,2})\b', text)
    return frozenset(value.replace('-', '') for value in values)


def battery_quality(name: str) -> frozenset[str]:
    return frozenset(strict_identity_tokens(name)) & {'or', 'or100', 'премиум', 'oem', 'sp'}


def display_identity_tokens(name: str, *, omit_added_codes=False) -> tuple | None:
    """Старое название Moba из Excel → обновлённое описание дисплея.

    Только явные синонимы комплектации и отдельные скобки с разрешением,
    яркостью и частотой. OLED/In-Cell, качество, цвет, IC и модели сохраняются.
    Добавленный код модели можно опустить только на стороне Moba, причём
    неоднозначный результат никогда не выбирается автоматически.
    """
    text = (name or '').casefold().replace('ё', 'е')
    if not text.startswith('дисплей '):
        return None

    def bracket(match):
        value = match[1]
        if (omit_added_codes and re.fullmatch(r'[a-z0-9/ .-]+', value)
                and re.search('[a-z]', value)
                and (re.search(r'\d{3}', value)
                     or re.search(r'[a-z]{2,}[-/][a-z0-9]*\d', value))):
            return ''
        technical = r'\s*(?:(?:full\s+)?(?:hd|fhd|qhd|cop|cof)\+?(?:\s+(?:cop|cof))?|\d+[.,]?\d*\s*(?:кд/м[²2]|гц))\s*'
        if all(re.fullmatch(technical, part) for part in value.split(',')):
            return ''
        return match[0]

    text = re.sub(r'\(([^()]*)\)', bracket, text)
    text = re.sub(r'\s*(?:в сборе с тачскрином|\+\s*тач(?:скрин)?)(?=\s|$)', ' безрамки ', text)
    text = re.sub(r'\s*модуль(?:\s+с\s+рамкой)?(?=\s|$)', ' срамкой ', text)
    return identity_tokens(text)


@dataclass(frozen=True)
class PriceMatch:
    product: dict | None
    reason: str
    candidates: tuple[str, ...] = ()


class PriceMatcher:
    def __init__(self, products: list[dict]):
        self.exact = defaultdict(dict)
        self.tokens = defaultdict(dict)
        self.displays = defaultdict(dict)
        self.displays_added_codes = defaultdict(dict)
        self.strict = defaultdict(dict)
        self.batteries = defaultdict(dict)
        articles = defaultdict(list)
        for product in products:
            articles[product.get('article')].append(product)
        self.invalid_articles = {article for article, rows in articles.items() if len(rows) != 1}
        for product in products:
            article, name = product.get('article'), product.get('name')
            if not article or not name or article in self.invalid_articles:
                continue
            self.strict[strict_identity_tokens(name)][article] = product
            if normalize_name(name).startswith('аккумулятор '):
                for code in battery_codes(name):
                    self.batteries[code][article] = product
            self.exact[normalize_name(name)][article] = product
            self.tokens[identity_tokens(name)][article] = product
            key = display_identity_tokens(name)
            if key:
                self.displays[key][article] = product
                self.displays_added_codes[display_identity_tokens(name, omit_added_codes=True)][article] = product

    def match(self, source: dict) -> PriceMatch:
        # The explicit Moba-name column is a supplied mapping; full working
        # names precede abbreviated printed names for the other rows.
        for field in ('moba_name', 'name', 'print_name'):
            alias = source.get(field)
            if not alias:
                continue
            found = self.exact.get(normalize_name(alias), {})
            if not found:
                found = self.tokens.get(identity_tokens(alias), {})
            if len(found) == 1:
                return PriceMatch(next(iter(found.values())), field)
            if len(found) > 1:
                return PriceMatch(None, 'ambiguous', tuple(sorted(found)))
        # This fallback applies only to the explicitly supplied old Moba name.
        # Never strip a code explicitly provided by our catalogue.
        key = display_identity_tokens(source.get('moba_name', ''))
        found = self.displays.get(key) or self.displays_added_codes.get(key) or {}
        if len(found) == 1:
            return PriceMatch(next(iter(found.values())), 'moba_display_alias')
        if len(found) > 1:
            return PriceMatch(None, 'ambiguous', tuple(sorted(found)))
        return PriceMatch(None, 'not_found')

    def strict_match(self, name: str) -> PriceMatch:
        found = self.strict.get(strict_identity_tokens(name), {})
        if len(found) == 1:
            return PriceMatch(next(iter(found.values())), 'strict_identity')
        return PriceMatch(None, 'ambiguous' if found else 'not_found', tuple(sorted(found)))

    def component_match(self, name: str) -> PriceMatch:
        codes, quality = battery_codes(name), battery_quality(name)
        if not normalize_name(name).startswith('аккумулятор ') or not codes or not quality:
            return PriceMatch(None, 'not_found')
        found = {}
        for code in codes:
            for article, product in self.batteries.get(code, {}).items():
                if codes <= battery_codes(product['name']) and quality == battery_quality(product['name']):
                    found[article] = product
        if len(found) == 1:
            return PriceMatch(next(iter(found.values())), 'exact_battery_code_and_quality')
        return PriceMatch(None, 'ambiguous' if found else 'not_found', tuple(sorted(found)))


def product_group(name: str) -> str:
    text = normalize_name(name)
    for prefix, group in [('аккумулятор', 'battery'), ('ячейка', 'battery_cell'),
                          ('дисплей', 'display'), ('тачскрин', 'touchscreen'),
                          ('задняя крышка', 'back_cover'), ('корпус', 'housing'),
                          ('шлейф', 'flex'), ('звонок', 'buzzer'), ('динамик', 'speaker'),
                          ('камера', 'camera'), ('коннектор', 'connector'),
                          ('разъем', 'port'), ('кабель', 'cable'),
                          ('стереогарнитура', 'headset'), ('гарнитура', 'headset'),
                          ('наушники', 'headset')]:
        if text.startswith(prefix):
            return group
    if 'стекло' in text:
        return 'camera_glass' if 'камер' in text else 'glass'
    if 'зарядное' in text or text.startswith(('сзу', 'азу')):
        return 'charger'
    return 'other'


@dataclass(frozen=True)
class PricingPeer:
    cost: Decimal
    retail: Decimal
    group: str
    quality: str = ''


@dataclass(frozen=True)
class EstimatedPrice:
    retail: Decimal
    multiplier: Decimal
    sample_size: int
    scope: str


def estimate_price(cost: Decimal | None, group: str, quality: str,
                   peers: list[PricingPeer]) -> EstimatedPrice | None:
    """Медиана Moba-цена/наша-себестоимость по реальным совпавшим товарам.

    Приоритет: тот же тип, качество и близкая себестоимость. Оценки не служат
    обучающими примерами для других оценок. Без закупочной стоимости цены нет.
    """
    if cost is None or not cost.is_finite() or cost <= 0:
        return None
    valid = [p for p in peers if p.cost.is_finite() and p.retail.is_finite()
             and p.cost > 0 and p.retail > p.cost]
    close = lambda p: cost / 2 <= p.cost <= cost * 2
    same_group = lambda p: p.group == group and group != 'other'
    same_quality = lambda p: bool(quality) and normalize_name(p.quality) == normalize_name(quality)
    scopes = [
        ('type_quality_cost', [p for p in valid if same_group(p) and same_quality(p) and close(p)], 5),
        ('type_cost', [p for p in valid if same_group(p) and close(p)], 5),
        ('type', [p for p in valid if same_group(p)], 8),
        ('similar_cost', [p for p in valid if close(p)], 12),
        ('catalog', valid, 20),
    ]
    for scope, selected, minimum in scopes:
        if len(selected) >= minimum:
            factor = median(p.retail / p.cost for p in selected)
            return EstimatedPrice(round_money(cost * factor), factor, len(selected), scope)
    return None
