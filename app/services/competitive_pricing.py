"""Selling-price policy. Inventory and historical accounting are never modified."""

import re
import json
from pathlib import Path
from functools import lru_cache
from decimal import Decimal, ROUND_FLOOR
from app.services.price_matching import (
    PriceMatcher,
    identity_conflicts,
    normalize_name,
    display_identity_tokens,
    battery_quality,
)
from app.services.service_original import part_key, EXCLUDED as NON_SERVICE_CONDITION

EXCLUDED = re.compile(
    r"защитн.{0,15}(?:ст[её]кл|линз)|чехол|кабель|зарядное устройство|наушник|держатель|адаптер|переходник|пауэрбанк|power.?bank|колонка|гарнитура|монопод|ремешок|пленка|плёнка|аксессуар|\b(?:сзу|азу)\b|fm[- ]трансмиттер|usb[- ]c[- ]хаб",
    re.I,
)


def locked(product, tier):
    value = getattr(product, tier + "_locked", None)
    return bool(product.prices_locked if value is None else value)


def source_for(name, category="", verified_sp=False, complete_name=None):
    repair_film = bool(re.search(r"\boca\b|поляризацион", name, re.I))
    if EXCLUDED.search(name + " " + category) and not repair_film:
        return "excluded"
    if complete_name and not NON_SERVICE_CONDITION.search(name) and part_key(complete_name):
        verified_sp = True
    if verified_sp or part_key(name):
        return "sota"
    # Owner's P0 instruction dated 28.11 restores ML-MOS for OLED/DD/GX.
    return "ml-mos" if re.search(r'\b(?:soft|hard)\s*oled\b|\b(?:dd|gx)\b', name, re.I) else "regional"


def target_price(current, market, cost, *, direct=False, discount_required=False):
    """Whole ten-ruble selling prices, checked against accounting cost."""
    if market is None or market <= 0:
        return current, "no_market"
    market = Decimal(str(market))
    rounded_market = (market / 10).to_integral_value(rounding=ROUND_FLOOR) * 10
    if rounded_market <= 0:
        return current, "rounding_below_minimum"
    if direct:
        return rounded_market, "sota"
    if cost is None or cost <= 0:
        # Owner permits market parity without a verified cost. Do not invent
        # procurement values or a profit estimate; report the missing cost.
        target = (market * Decimal('.9') / 10).to_integral_value(rounding=ROUND_FLOOR) * 10 if discount_required else rounded_market
        status = "market_unknown_cost"
    else:
        target = (market * Decimal(".9") / 10).to_integral_value(rounding=ROUND_FLOOR) * 10
        if target < cost and not discount_required:
            target = rounded_market
        # A known loss is reported, not used to keep us above a confirmed rival.
        status = "loss" if target < cost else "market"
    if target <= 0:
        return current, 'rounding_below_minimum'
    if current is not None and current <= target:
        return current, "already_lower"
    return target, status


CONDITION_FLAGS = (
        r"привяз|верификац|без ошибки",
        r"снят|\bсн\b",
        r"перекле|восстанов|refurb|\bref\b",
        r"замен.{0,20}стекл|стекл.{0,20}замен",
        r"перенос|площадк|без пайки",
)


def same_conditions(name, candidate):
    return not any(
        bool(re.search(pattern, name, re.I))
        != bool(re.search(pattern, candidate, re.I))
        for pattern in CONDITION_FLAGS
    )


def confirmed_cover_colour(name):
    """Owner confirmed 29.11: Parts black 13 Pro/Pro Max covers are graphite."""
    if re.search(r'^задняя крышка\b.*\biphone\s+13\s+pro\b', name, re.I):
        return re.sub(r'\bграфит(?:овая|овый)?\b', 'Черный', name, flags=re.I)
    return name


def comparable(name, candidate):
    name, candidate = confirmed_cover_colour(name), confirmed_cover_colour(candidate)
    # Critical production characteristics must survive every synonym expansion.
    if not same_conditions(name, candidate) or bool(re.search(r'\bnote\b', name, re.I)) != bool(re.search(r'\bnote\b', candidate, re.I)):
        return False
    own_hz = re.findall(r"\b(\d+)\s*(?:гц|hz)\b", name, re.I)
    other_hz = re.findall(r"\b(\d+)\s*(?:гц|hz)\b", candidate, re.I)
    if own_hz and set(own_hz) != set(other_hz):
        return False
    conflicts = set(identity_conflicts(name, candidate))
    def model_codes(value):
        return {t for t in normalize_name(value).split()
                if re.fullmatch(r'(?:[a-z]{1,5}\d+[a-z0-9]*|\d{4,}[a-z][a-z0-9]*)', t)
                and t != 'or100' and not t.startswith('ios') and not t.endswith(('mah', 'hz'))}
    own_codes, supplier_codes = model_codes(name), model_codes(candidate)
    if own_codes and own_codes <= supplier_codes:
        # A complete device code may be listed beside additional compatible models.
        conflicts -= {'model_variant', 'platform'}
        own_quality, supplier_quality = battery_quality(name), battery_quality(candidate)
        panel_tokens = {'oled', 'amoled', 'tft', 'incell', 'soft', 'hard'}
        own_panel = set(normalize_name(name).replace('in cell', 'incell').split()) & panel_tokens
        other_panel = set(normalize_name(candidate).replace('in cell', 'incell').split()) & panel_tokens
        if (own_quality == supplier_quality and own_quality & {'or', 'or100', 'sp'}
                and (not own_panel or not other_panel)
                and not (own_panel | other_panel) & {'soft', 'hard'}):
            # Same device code and explicit original grade: added native-panel detail
            # is information, not a different aftermarket OLED quality.
            conflicts.discard('panel')
    return not conflicts


def display_terms(text):
    text = re.sub(r'\bпод\s+привязку(?:\s+orig)?\b|\bс\s+привязкой\b', 'привязка', text, flags=re.I)
    text = re.sub(r"дисплейный модуль", "дисплей", text, flags=re.I)
    text = re.sub(r"\bв рамке\b", "модуль с рамкой", text, flags=re.I)
    if re.search(r"\bмодуль с рамкой\b", text, re.I):
        text = re.sub(r"\bв сборе с тачскрином\b", "", text, flags=re.I)
    return frozenset(display_identity_tokens(text, omit_added_codes=True) or ()) - {
        "в", "сборе", "с", "тачскрином", "для", "apple", "модуль",
    }


def cover_terms(text, supplier=False):
    text = confirmed_cover_colour(text)
    text = re.sub(r"(?<=крышка)\s*\(стекло корпуса\)", "", text, flags=re.I)
    text = re.sub(r"\bбелая\b", "белый", text, flags=re.I)
    text = re.sub(r"\bзолото\b", "золотой", text, flags=re.I)
    if supplier:
        text = re.sub(r"\(\s*A\d{4,}\s*\)", "", text, flags=re.I)
    text = re.sub(r"широк(?:им|ий) вырез(?:ом)?", "широкий вырез", text, flags=re.I)
    text = re.sub(r"узк(?:им|ий) вырез(?:ом)?", "узкий вырез", text, flags=re.I)
    return frozenset(normalize_name(text).split()) - {"с", "в"}


def housing_terms(text, supplier=False):
    if supplier:
        text = re.sub(r'\(\s*A\d{4,}\s*\)', '', text, flags=re.I)
    return frozenset(normalize_name(text).split())


def chemical_identity(name):
    """Manufacturer, exact product line and usable volume; not a barcode-only match."""
    volume = re.search(r'(\d+(?:[.,]\d+)?)\s*(мл|л)\b', name, re.I)
    if (re.search(r'\bизопропанол\b', name, re.I) and re.search(r'абсолютирован', name, re.I)
            and re.search(r'99[.,]7\s*%', name) and re.search(r'\bпэт\b', name, re.I) and volume):
        ml = Decimal(volume[1].replace(',', '.')) * (1000 if volume[2].casefold() == 'л' else 1)
        return ('isopropanol-absolute', Decimal('99.7'), ml, 'pet')
    if not re.search(r'\bsolins\b', name, re.I):
        return None
    line = re.search(r'\b(flux[ -]*off|label[ -]*off|cleaner|degreaser|duster|freezer|isoclean)\b', name, re.I)
    volume = re.search(r'(\d+(?:[.,]\d+)?)\s*(мл|л)\b', name, re.I)
    if not line or not volume:
        return None
    ml = Decimal(volume[1].replace(',', '.')) * (1000 if volume[2].casefold() == 'л' else 1)
    return ('solins', re.sub(r'[ -]', '', line[1].casefold()), ml)


def match_offer(product, matcher, evidence):
    # Staff screenshot confirms this black In-Cell assembly despite the old AQM spelling.
    if (
        product.onec_id == "9c28d4c7-d6ea-11f1-a2af-00155d01c829"
        and "30i" in product.name
        and "in-cell" in product.name.casefold()
    ):
        hits = [
            r
            for r in matcher.products
            if r["article"] == "LCD-HUW-Y8P-CP-B-TFT"
            and "In-Cell" in r["name"]
            and "Черный" in r["name"]
        ]
        if len(hits) == 1:
            return hits[0]
    previous = evidence.get("competitive", {})
    if previous.get("name") == product.name and previous.get('comparison_kind') != 'commercial_ceiling':
        article = previous.get("article")
        candidates = [r for r in matcher.products if r["article"] == article]
        if len(candidates) == 1 and candidates[0]["name"] == previous.get(
            "supplier_name"
        ):
            return candidates[0]
    hit = matcher.matcher.match(
        {"name": product.name, "moba_name": evidence.get("moba_name")}
    )
    if not hit.product:
        hit = matcher.matcher.strict_match(product.name)
    if not hit.product and normalize_name(product.name).startswith("аккумулятор "):
        hit = matcher.matcher.component_match(product.name)
    if not hit.product and chemical_identity(product.name):
        found = matcher.chemical_candidates(product.name)
        if len(found) == 1:
            return found[0]
    if not hit.product and product.name.casefold().startswith(("дисплей ", "дисплейный модуль ")):
        # Different grammar and supplier-added device codes do not change an assembly.
        found = [
            row
            for row in matcher.term_candidates(product.name, "display")
            if comparable(product.name, row["name"])
        ]
        if len(found) == 1:
            return found[0]
    if not hit.product and normalize_name(product.name).startswith(
        "задняя крышка iphone "
    ):

        found = [
            row
            for row in matcher.term_candidates(product.name, "cover")
            if battery_quality(product.name) == battery_quality(row["name"])
            and comparable(product.name, row["name"])
        ]
        if len(found) == 1:
            return found[0]
    if hit.product and comparable(product.name, hit.product["name"]):
        return hit.product
    if not hit.product and normalize_name(product.name).startswith('корпус iphone '):
        found = [row for row in matcher.term_candidates(product.name, 'housing')
                 if battery_quality(product.name) == battery_quality(row['name'])
                 and comparable(product.name, row['name'])]
        if len(found) == 1:
            return found[0]
    return None


class Offers:
    def __init__(self, rows, *, catalogue_rows=None):
        self.products = rows
        self.catalogue_rows = catalogue_rows
        self.matcher = PriceMatcher(rows)
        self.vendors = {}
        for vendor in {r.get("vendor") for r in rows}:
            subset = type(self).__new__(type(self))
            subset.products = [r for r in rows if r.get("vendor") == vendor]
            subset.matcher = PriceMatcher(subset.products)
            self.vendors[vendor] = subset

    def catalogue(self):
        if self.catalogue_rows is None:
            return self
        if not hasattr(self, "_catalogue"):
            self._catalogue = Offers(self.catalogue_rows)
        return self._catalogue

    def term_candidates(self, name, kind):
        """Intersect identity terms; do not scan the supplier catalogue per SKU."""
        from collections import defaultdict
        indexes = getattr(self, "_term_indexes", None)
        if indexes is None:
            indexes = self._term_indexes = {}
        terms = {'display': display_terms, 'cover': cover_terms, 'housing': housing_terms}[kind]
        if kind not in indexes:
            index = defaultdict(set)
            for i, row in enumerate(self.products):
                if kind == "display" and not row["name"].casefold().startswith(("дисплей ", "дисплейный модуль ")):
                    continue
                if kind == "cover" and not normalize_name(re.sub(r"(?<=крышка)\s*\(стекло корпуса\)", "", row["name"], flags=re.I)).startswith("задняя крышка iphone "):
                    continue
                if kind == 'housing' and not normalize_name(row['name']).startswith('корпус iphone '):
                    continue
                values = terms(row["name"]) if kind == "display" else terms(row["name"], supplier=True)
                for term in values:
                    index[term].add(i)
            indexes[kind] = index
        query = terms(name)
        if not query:
            return []
        sets = sorted((indexes[kind].get(t, set()) for t in query), key=len)
        found = sets[0].intersection(*sets[1:])
        return [self.products[i] for i in sorted(found)]

    def chemical_candidates(self, name):
        from collections import defaultdict
        if not hasattr(self, '_chemistry'):
            self._chemistry = defaultdict(list)
            for row in self.products:
                key = chemical_identity(row['name'])
                if key:
                    self._chemistry[key].append(row)
        return self._chemistry.get(chemical_identity(name), [])


def candidates(name, index, evidence):
    """Return each independent seller's confirmed match for separate tariff minima."""
    matched = []
    for vendor, subset in index.vendors.items():
        offer = match_offer(name, subset, evidence)
        if offer:
            matched.append(offer)
    return matched


def catalogue_price_candidates(product, audit, index, source):
    """Reuse today's guarded catalogue identity when accounting names differ."""
    if (not audit.get('matched') or not audit.get('price_ready')
            or audit.get('id') != product.onec_id or audit.get('sku') != product.sku
            or audit.get('full_name') != product.name or audit.get('source') != source):
        return []
    allowed = ('ML-MOS',) if source == 'ml-mos' else ('Moba', 'Liberti', 'Профи') if source == 'regional' else ()
    result = []
    for ref in audit.get('references', []):
        if ref.get('vendor') not in allowed or not (ref.get('wholesale') or ref.get('retail')):
            continue
        rows = [r for r in index.products if r.get('vendor') == ref['vendor']
                and r.get('article') == ref.get('article') and r.get('name') == ref.get('name')]
        if len(rows) == 1 and rows[0] not in result:
            result.append(rows[0])
    return result


@lru_cache(maxsize=1)
def approved_standard_batteries():
    path = Path(__file__).resolve().parents[2] / 'deploy/owner_standard_battery_benchmarks.json'
    return {r['sku']: r for r in json.loads(path.read_text())['products']} if path.exists() else {}


def standard_battery_ceiling(product, index):
    bound = approved_standard_batteries().get(product.sku, {})
    # The owner confirmed these exact GUIDs' Orig/Premium names are the same
    # supplied series. Native catalogue imports may publish the Premium name.
    own_name = re.sub(r'\bпремиум\b', 'Ориг', product.name, flags=re.I)
    if (not bound or bound.get('onec_id') != product.onec_id
            or normalize_name(bound.get('name')) != normalize_name(own_name)):
        return None
    device = re.split(r'\biphone\s+', product.name, maxsplit=1, flags=re.I)[1].split(' (', 1)[0].split(' -', 1)[0]
    capacity = re.search(r'\((\d+)\s*mAh\)', product.name, re.I)
    rows = []
    for row in index.products:
        if not row.get('wholesale') or not row.get('retail') or Decimal(str(row['wholesale'])) <= 0 or Decimal(str(row['retail'])) <= 0:
            continue
        moba = re.fullmatch(r'Аккумулятор для iPhone (.+?) - Battery Collection', row['name'], re.I) if row.get('vendor') == 'Moba' else None
        profi = re.fullmatch(r'(?:Аккумулятор|АКБ) для iPhone (.+?) \((\d+)\s*mAh\) New Orig', row['name'], re.I) if row.get('vendor') == 'Профи' else None
        if (moba and normalize_name(moba[1]) == normalize_name(device)
                or profi and capacity and profi[2] == capacity[1]
                and normalize_name(profi[1]) == normalize_name(device)):
            rows.append(row)
    if not rows:
        return None
    rows.sort(key=lambda r: (Decimal(str(r['wholesale'])), Decimal(str(r['retail']))))
    return {**rows[0], 'meta': {**rows[0].get('meta', {}), 'comparison_kind': 'commercial_ceiling',
        'comparison_note': 'По подтверждению владельца: обычный Ориг/Премиум сравнивается с Battery Collection Moba и New Orig Профи; производители не приравниваются',
        'additional_quotes': rows[1:]}}


@lru_cache(maxsize=1)
def approved_kelai_fhd():
    path = Path(__file__).resolve().parents[2] / 'deploy/owner_kelai_fhd_benchmarks.json'
    return {r['sku']: r for r in json.loads(path.read_text())['products']} if path.exists() else {}


def kelai_fhd_ceiling(product, index):
    bound = approved_kelai_fhd().get(product.sku, {})
    if (not bound or bound['onec_id'] != product.onec_id
            or normalize_name(bound['name']) != normalize_name(product.name)):
        return None
    def model(name):
        found = re.search(r'\biphone\s+([^()]+)', name, re.I)
        if not found:
            return None
        text = re.split(r'\s*(?:\sчерн|\sбел|\s-\s)', found[1], maxsplit=1, flags=re.I)[0]
        return normalize_name(text.strip())
    def hz(name):
        return set(re.findall(r'\b(\d+)\s*(?:гц|hz)\b', name, re.I))
    def colours(name):
        return set(normalize_name(name).split()) & {'черный', 'белый', 'синий', 'красный', 'зеленый', 'фиолетовый', 'розовый', 'желтый'}
    own_model, own_hz = model(product.name), hz(product.name)
    own_colours = colours(product.name)
    if not own_model or len(own_colours) != 1:
        return None
    own_frame = bool(re.search(r'с\s+рамкой|в\s+рамке', product.name, re.I))
    rows = []
    for row in index.products:
        name = row.get('name', '')
        if (row.get('vendor') not in ('Moba', 'Профи') or not row.get('wholesale') or not row.get('retail')
                or model(name) != own_model or hz(name) != own_hz
                or not re.search(r'\bin[\s-]*cell\b', name, re.I)
                or not re.search(r'\b(?:fhd|full\s*hd)\b', name, re.I)
                or colours(name) != own_colours
                or bool(re.search(r'с\s+рамкой|в\s+рамке', name, re.I)) != own_frame
                or re.search(r'oled|с\s+привязкой|с\s+верификацией|восстанов|сняты', name, re.I)):
            continue
        if Decimal(str(row['wholesale'])) > 0 and Decimal(str(row['retail'])) > 0:
            rows.append(row)
    if not rows:
        return None
    rows.sort(key=lambda row: (Decimal(str(row['wholesale'])), Decimal(str(row['retail']))))
    return {**rows[0], 'meta': {**rows[0].get('meta', {}), 'comparison_kind': 'commercial_ceiling',
        'comparison_note': 'По подтверждению владельца: Kelai In-cell FHD ограничен ценой той же модели и частоты Moba/Профи; производитель и готовая привязка не приравниваются',
        'additional_quotes': rows[1:]}}


def reviewed_market_ceiling(product, index, source):
    """Specific owner-directed market ceiling, separate from exact part identity.

    29.11: owner identified this Sota enhanced battery and requires Samara
    Moba/Profi pricing. Its photo implies 3680 mAh; the Moba enhanced benchmark
    explicitly says 3510 mAh. Neither capacity nor manufacturer is overwritten.
    Only a fresh quote already admitted by the normal regional loader is used.
    """
    if (source == 'ml-mos' and product.sku == '2000000012834'
            and product.onec_id == '161d5842-d6ea-11f1-a2af-00155d01c829'
            and normalize_name(product.name) == normalize_name('Дисплей в сборе с тачскрином для iPhone 11 Pro (Черный) - Hard OLED')):
        rows = [r for r in index.products if r.get('vendor') == 'ML-MOS'
                and r.get('article') == 'poisk123:1970:11379829'
                and r.get('name') == 'Дисплей в сборе с тачскрином для iPhone 11 Pro (Черный) - KU Hard OLED']
        if len(rows) == 1:
            return {**rows[0], 'meta': {**rows[0].get('meta', {}), 'comparison_kind': 'commercial_ceiling',
                'comparison_note': 'По подтверждению владельца: Kelai Hard OLED не дороже KU Hard OLED ML минус10%; производители не приравниваются'}}
        return None
    if source != 'regional':
        return None
    fhd = kelai_fhd_ceiling(product, index)
    if fhd:
        return fhd
    standard = standard_battery_ceiling(product, index)
    if standard:
        return standard
    if (product.sku == '2000000048161'
            and product.onec_id == 'd48380d0-d6ea-11f1-a2af-00155d01c829'
            and normalize_name(product.name) == normalize_name('Задняя крышка для iPhone 13 (Розовый) - с широким вырезом')):
        expected = 'Задняя крышка для iPhone 13 (A2635) Розовый (стекло, монолит, широкий вырез под камеру, логотип) - Премиум'
        rows = [r for r in index.products if r.get('vendor') == 'Moba'
                and r.get('article') == 'BTC-PMI130-PN-OR' and r.get('name') == expected]
        if len(rows) != 1:
            return None
        row = rows[0]
        return {**row, 'meta': {**row.get('meta', {}), 'comparison_kind': 'commercial_ceiling',
                'comparison_note': 'По подтверждению владельца: обычное стекло не дороже Premium Moba; качество и комплектация не приравниваются'}}
    if (product.sku != '2000000027784'
            or product.onec_id != '5d4d9d92-e704-11f1-a2af-00155d01c829'
            or normalize_name(product.name) != normalize_name('Аккумулятор для Apple Iphone 11 усиленный ориг')):
        return None
    expected = 'Аккумулятор для iPhone 11 - Battery Collection - усиленная 3510 mAh'
    rows = [r for r in index.products if r.get('vendor') == 'Moba'
            and r.get('article') == 'BTT-PMIG110-HC' and r.get('name') == expected]
    if len(rows) != 1:
        return None
    row = rows[0]
    return {**row, 'meta': {**row.get('meta', {}), 'comparison_kind': 'commercial_ceiling',
            'comparison_note': 'Усиленный АКБ iPhone 11: ценовой потолок по распоряжению владельца; ёмкости не приравниваются',
            'identity_source': 'https://sota78.ru/catalog/akkumulyatory/iphone/_apple_iphone_11_sota_2/'}}


def owner_price_hold(product):
    """29.11: the owner will set this half-litre bottle's price manually."""
    return (product.sku == '4607131331803'
            and product.onec_id == '6332832c-dab1-11f1-a2af-00155d01c829')


def enqueue():
    """Wake the existing worker after a committed import."""
    import subprocess
    import sys
    from app.config import settings

    if settings.COMPETITIVE_PRICING_ENABLED:
        try:
            subprocess.Popen(
                [sys.executable, "-m", "scripts.run_competitive_prices", "--apply"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            import logging

            logging.getLogger(__name__).exception(
                "Не удалось запустить цены после импорта"
            )
