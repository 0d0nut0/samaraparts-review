"""Catalogue identities are independent of stock, accounting cost and price locks."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from decimal import Decimal, ROUND_FLOOR
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from app.services.competitive_pricing import Offers, candidates, locked, source_for, same_conditions, comparable, reviewed_market_ceiling, target_price, display_terms, owner_price_hold
from app.services.price_matching import identity_conflicts, battery_codes, normalize_name
from app.services.service_original import part_key
from app.services.sp_offers import norm, FEED


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


@lru_cache(maxsize=1)
def legacy_names():
    path = Path(__file__).resolve().parents[2] / 'deploy/catalog_aliases.json'
    return {r['sku']: r for r in json.loads(path.read_text())} if path.exists() else {}


def label_key(value, product_name):
    # Both private-series label equivalences were confirmed by the owner.
    value = value or ''
    if re.search(r'^дисплей', product_name, re.I):
        value = re.sub(r'(?:качество\s+)?\b(?:партс|sota)\b', 'sota', value, flags=re.I)
    if re.search(r'^аккумулятор\b.*\biphone\b', product_name, re.I):
        value = re.sub(r'\b(?:ориг|премиум|прем)\b', 'премиум', value, flags=re.I)
    return normalize_name(re.sub(r'^ДМ\s+', 'Дисплей ', value, flags=re.I))


def verified_legacy_name(p, name, printed, policy):
    row = legacy_names().get(p.sku, {})
    if (policy.get('onec_id') != p.onec_id or not p.onec_id
            or printed.get('Description') not in (name, p.name)
            or not row.get('print_name') or not printed.get('НаименованиеПолное')
            or label_key(row['print_name'], p.name) != label_key(printed['НаименованиеПолное'], p.name)
            or not same_conditions(name, row.get('name', ''))):
        return {}
    return row


def reviewed_housing_alias(legacy):
    """The owner's worksheet labels these OEM housings 'premium full'.

    Called only after current 1C GUID/print-name verification. A supplied alias
    must still agree on model, colour and condition; OEM is not changed globally.
    """
    name, alias = legacy.get('name', ''), legacy.get('moba_name', '')
    if (legacy.get('quality', '').casefold().strip() == 'premium full'
            and name.casefold().startswith('корпус ')
            and alias.casefold().startswith('корпус ')
            and re.search(r'\boem\b', name, re.I)
            and re.search(r'\bпремиум\b', alias, re.I)
            and comparable(re.sub(r'\boem\b', 'Премиум', name, flags=re.I), alias)):
        return alias
    return None


def display_hardware_codes(name, *, first_only=False):
    codes = []
    for group in re.findall(r'\(([^)]+)\)', name):
        parts = group.split('/')[:1] if first_only else group.split('/')
        for part in parts:
            code = part.strip()
            if re.fullmatch(r'(?=[A-Za-z0-9-]*\d)[A-Za-z][A-Za-z0-9-]{2,20}', code):
                codes.append(code)
    return codes


def reviewed_display_alias(legacy):
    """Preserve the owner's explicit OLED brand/series from the worksheet."""
    name, quality = legacy.get('name', ''), legacy.get('quality', '')
    alias = legacy.get('moba_name', '')
    if (quality.casefold() in ('original', 'original with frame')
            and name.casefold().startswith(('дисплей ', 'дисплейный модуль '))
            and alias.casefold().startswith('дисплей ')
            and re.search(r'\bOR\b', name, re.I)
            and re.search(r'\bOR\b', alias, re.I)
            and display_terms(alias) - {'безрамки'} <= display_terms(name)
            and comparable(name, alias)):
        # This is a current-GUID/print-name verified owner mapping. Keep the
        # supplied model list, original grade and frame configuration intact.
        # Retain explicit hardware codes from 1C even if an old supplier alias
        # omitted them. A BG7n module must not become KJ5 merely through grammar.
        for code in display_hardware_codes(name, first_only=True)[:1]:
            if code.casefold() not in alias.casefold():
                alias += ' (' + code + ')'
        return alias
    if not name.casefold().startswith('дисплей ') or not re.search(r'\b(?:soft|hard)\s*oled\b', quality, re.I):
        return None
    marks = re.findall(r'\b(?:kelai|ruiju|dd|gx)\b|1:1', quality, re.I)
    if len(marks) != 1:
        return None
    alias = re.sub(r'\((?:1:1\s+)?качество\s+(?:партс|sota)\)', '', name, flags=re.I)
    mark = marks[0]
    if mark.casefold() not in alias.casefold():
        alias += ' ' + mark
    return alias


def reviewed_cover_alias(legacy):
    name, alias = legacy.get('name', ''), legacy.get('moba_name', '')
    # Worksheet row 3699 omitted Max in its supplier name. The own SKU and
    # current 1C print name both identify 13 Pro Max; preserve its explicit
    # narrow camera opening and Premium grade, not the wide monolithic cover.
    if (legacy.get('sku') == '2000000018294'
            and name == 'Задняя крышка для iPhone 13 Pro Max (Черный) - Премиум'
            and legacy.get('print_name') == 'Задняя крышка iPhone 13 Pro Max (Черный) - Прем'
            and legacy.get('quality') == 'orig'
            and alias == 'Задняя крышка для iPhone 13 Pro Серый (стекло, узкий вырез под камеру, логотип) - Премиум'):
        return alias.replace('iPhone 13 Pro Серый', 'iPhone 13 Pro Max Серый')
    if (legacy.get('quality', '').casefold().strip() == 'orig full'
            and name.casefold().startswith('задняя крышка ')
            and alias.casefold().startswith('задняя крышка ')
            and re.search(r'премиум\s+в\s+сборе', name, re.I)
            and re.search(r'в\s+сборе\s+со\s+стеклом\s+камеры', alias, re.I)
            and comparable(name, alias)):
        return alias
    return None


def ml_series(name):
    return set(m.casefold() for m in re.findall(r'\b(?:kelai|ruiju|rj|ku|dd|gx)\b|1:1', name, re.I))


def match_catalogue(products, categories, quantities, policies, evidence, sp,
                    regional, ml, sota, full_name, previous=None, print_names=None):
    """Assess every product; reuse unchanged identities, never write a selling price."""
    reference = regional.catalogue()
    sota_reference = Offers([dict(article='sota-name:' + digest(name), name=name,
        vendor='Sota', url=FEED, retail=values[0][0][0], wholesale=values[0][0][1],
        meta={'available': values[0][1]}) for name, values in sota.items() if len(values) == 1])
    ml_reference = ml.catalogue()
    revision = digest([reference.products, ml_reference.products, sota])
    cached = {r['sku']: r for r in (previous or {}).get('items', [])}
    counts = Counter()
    rows = []
    for p in products:
        name = full_name(p)
        printed = (print_names or {}).get(p.onec_id, {})
        verified_print = printed.get('НаименованиеПолное') if printed.get('Description') in (name, p.name) else None
        legacy = verified_legacy_name(p, name, printed, policies.get(p.sku, {}))
        complete = verified_print if part_key(verified_print or '') else legacy.get('name')
        source = source_for(name, categories.get(p.category_id, ''), p.onec_id in sp, complete_name=complete)
        meta = dict(sku=p.sku, id=p.onec_id, name=p.name, full_name=name,
                    source=source, quantity=str(quantities.get(p.id, 0)),
                    active=bool(getattr(p, 'is_active', 1)),
                    owner_manual_pending=owner_price_hold(p),
                    wholesale_locked=locked(p, 'wholesale'), retail_locked=locked(p, 'retail'))
        if source == 'excluded':
            counts['excluded'] += 1
            continue
        counts['assessed'] += 1
        in_stock = quantities.get(p.id, 0) > 0
        protected = locked(p, 'wholesale') and locked(p, 'retail')
        counts['in_stock' if in_stock else 'without_stock'] += 1
        if protected:
            counts['locked_assessed'] += 1
        ev = evidence.get(p.sku)
        saved = {**policies.get(p.sku, {}), **(dict(ev.evidence or {}) if ev else {})}
        if legacy.get('moba_name'):
            saved['moba_name'] = legacy['moba_name']
        binding = sp.get(p.onec_id)
        aliases = [name]
        if legacy.get('name'):
            aliases.append(legacy['name'])
        housing_alias = reviewed_housing_alias(legacy)
        if housing_alias:
            aliases.append(housing_alias)
        cover_alias = reviewed_cover_alias(legacy)
        if cover_alias:
            aliases.append(cover_alias)
        if verified_print and same_conditions(name, verified_print):
            alias = re.sub(r'^ДМ\s+', 'Дисплей ', verified_print, flags=re.I)
            aliases.append(alias)
            if source == 'sota' and part_key(verified_print) and battery_codes(name):
                # Recover the service mark cut off by 1C's 100-character Description field.
                aliases.append(re.sub(r'\bor\b', 'OR100', name, flags=re.I) + ' OR100% (SP)')
        # Owner confirmed 2026-11-27: our iPhone battery Premium is Sota's private series.
        if re.search(r'^аккумулятор\b.*\biphone\b', p.name, re.I):
            for alias in [x for x in [p.name, *aliases] if same_conditions(name, x)]:
                if re.search(r'\bпремиум\b', alias, re.I):
                    aliases.append(re.sub(r'\bпремиум\b', '(качество Sota)', alias, flags=re.I))
        # Owner also confirmed the Parts display series is the same Sota series.
        if re.search(r'^дисплей', p.name, re.I):
            for alias in aliases[:]:
                if re.search(r'\bпартс\b', alias, re.I):
                    aliases.append(re.sub(r'(?:качество\s+)?\bпартс\b', 'качество Sota', alias, flags=re.I))
        aliases = list(dict.fromkeys(aliases))
        display_alias = reviewed_display_alias(legacy) if source in ('ml-mos', 'regional') else None
        if display_alias:
            aliases = [display_alias] if source == 'ml-mos' else list(dict.fromkeys([*aliases, display_alias]))
        sig = digest([19, p.onec_id, aliases, source, saved.get('moba_name'),
                      saved.get('competitive'), binding, revision])
        prior = cached.get(p.sku, {})
        if prior.get('match_signature') == sig:
            row = {**prior, **meta}
            counts['reused'] += 1
        else:
            row = {**meta, 'match_signature': sig, 'matched': False,
                   'references': [], 'price_ready': False}
            if source == 'sota':
                supplier_name = binding['name'] if binding else name
                quote = sota.get(norm(supplier_name), [])
                if len(quote) == 1:
                    (retail, wholesale), available = quote[0]
                    row.update(matched=True, price_ready=True, references=[dict(
                        vendor='Sota', name=supplier_name, url=binding['url'] if binding else FEED,
                        retail=str(retail), wholesale=str(wholesale), available=available)])
                elif binding and norm(name) == norm(binding['name']):
                    # A reviewed identity remains an identity when today's quote is absent.
                    row.update(matched=True, references=[dict(vendor='Sota', name=binding['name'],
                               url=binding['url'], available=False)])
            if not row['matched']:
                indexes = [ml_reference, reference, sota_reference] if source == 'ml-mos' else [sota_reference, reference] if source == 'sota' else [reference, sota_reference]
                hits = []
                # Exhaust the allowed price source across all verified aliases
                # before accepting an identity-only fallback from another seller.
                for index in indexes:
                    for alias in aliases:
                        product = SimpleNamespace(name=alias, onec_id=p.onec_id, sku=p.sku)
                        hits = candidates(product, index, saved if alias == name or alias == legacy.get('name') else {})
                        if display_alias:
                            hits = [hit for hit in hits if comparable(display_alias, hit['name'])]
                            required_codes = {c.casefold().replace('-', '') for c in display_hardware_codes(display_alias, first_only=True)[:1]}
                            hits = [hit for hit in hits if required_codes <= {c.replace('-', '') for c in re.findall(r'\b[a-z][a-z0-9]*(?:-[a-z0-9]+)*\b', hit['name'].casefold())}]
                        if index is ml_reference:
                            marks = ml_series(alias)
                            hits = [hit for hit in hits if marks and marks == ml_series(hit['name'])]
                        if alias != name:
                            hits = [hit for hit in hits if 'frame' not in identity_conflicts(name, hit['name'])]
                        if hits:
                            row['matched_name'] = alias
                            break
                    if hits:
                        break
                if hits:
                    row['matched'] = True
                    for hit in hits:
                        vendor = hit.get('vendor', 'Moba')
                        available = bool(hit.get('meta', {}).get('available', hit.get('quantity', 0) > 0))
                        if vendor == 'Moba':
                            available = available and not hit.get('meta', {}).get('delivery', False)
                            if 'basket' in hit:
                                available = available and hit['basket'].get('in_stock', 0) > 0
                        policy_source = vendor == 'Sota' if source == 'sota' else vendor == 'ML-MOS' if source == 'ml-mos' else vendor in ('Moba', 'Liberti', 'Профи')
                        catalogue_quote = vendor == 'Moba' and bool(hit.get('meta', {}).get('allow_catalogue_quote'))
                        ready = (available or catalogue_quote) and policy_source and bool(hit.get('wholesale') or hit.get('retail'))
                        row['price_ready'] |= ready
                        row['references'].append(dict(vendor=vendor, article=hit['article'] if vendor != 'Sota' else None,
                            name=hit['name'], url=hit.get('url') or hit.get('link'), available=available,
                            benchmark_without_stock=bool(catalogue_quote and not available),
                            wholesale=str(hit['wholesale']) if policy_source and hit.get('wholesale') else None,
                            retail=str(hit['retail']) if policy_source and hit.get('retail') else None))
            if not row['price_ready']:
                ceiling = reviewed_market_ceiling(SimpleNamespace(name=name, onec_id=p.onec_id, sku=p.sku), ml if source == 'ml-mos' else regional, source)
                if ceiling:
                    row['comparison_kind'] = 'commercial_ceiling'
                    for quote in [ceiling, *ceiling.get('meta', {}).get('additional_quotes', [])]:
                        available = bool(quote.get('meta', {}).get('available', quote.get('quantity', 0) > 0))
                        if 'basket' in quote:
                            available = available and quote['basket'].get('in_stock', 0) > 0
                        catalogue_quote = bool(quote.get('meta', {}).get('allow_catalogue_quote'))
                        row['price_ready'] |= bool((available or catalogue_quote) and (quote.get('wholesale') or quote.get('retail')))
                        row['references'].append(dict(vendor=quote.get('vendor', 'Moba'), article=quote['article'], name=quote['name'],
                            url=quote.get('url') or quote.get('link'), available=available,
                            benchmark_without_stock=bool(catalogue_quote and not available),
                            wholesale=str(quote['wholesale']) if quote.get('wholesale') else None,
                            retail=str(quote['retail']) if quote.get('retail') else None,
                            comparison_note=ceiling['meta']['comparison_note']))
            row['reason'] = 'owner_requested_market_ceiling' if row.get('comparison_kind') == 'commercial_ceiling' else ('matched' if row['price_ready'] else 'identity_without_current_policy_quote') if row['matched'] else 'no_confirmed_equivalent'
        counts['matched' if row['matched'] else 'unmatched'] += 1
        if row['matched'] and protected:
            counts['locked_matched'] += 1
        if row['price_ready']:
            counts['with_policy_quote'] += 1
        if in_stock and not row['matched']:
            counts['in_stock_unmatched'] += 1
        rows.append(row)
    return dict(checked_at=datetime.now(timezone.utc).isoformat(), revision=revision,
                summary=dict(counts), items=rows)


def catalogue_cost_check(catalogue, products, costs):
    """Compare confirmed costs for locked goods too; never write their prices."""
    products = {p.sku: p for p in products}
    losses, unknown = [], []
    for row in catalogue['items']:
        if not row['price_ready'] or Decimal(row['quantity']) <= 0 or not row['active']:
            continue
        allowed = ('Sota',) if row['source'] == 'sota' else ('ML-MOS',) if row['source'] == 'ml-mos' else ('Moba', 'Liberti', 'Профи')
        quotes = [Decimal(r['wholesale']) for r in row['references']
                  if r['vendor'] in allowed and r.get('wholesale')
                  and (row['source'] == 'sota' or r['available'] or (r['vendor'] == 'Moba' and r.get('benchmark_without_stock')))]
        if not quotes:
            continue
        cost = costs.get(row['id'])
        if cost is None or cost <= 0:
            unknown.append(row['sku'])
            continue
        market = (min(quotes) / 10).to_integral_value(rounding=ROUND_FLOOR) * 10
        target, _ = target_price(None, min(quotes), cost, direct=row['source'] == 'sota', discount_required=row['source'] == 'ml-mos')
        if target is not None and target < cost:
            p = products[row['sku']]
            losses.append(dict(name=p.name, sku=p.sku, cost=str(cost),
                               current=str(p.price_opt) if p.price_opt is not None else None,
                               market=str(market), target=str(target), loss=str(cost - target)))
    return dict(losses=losses, unknown_cost_products=unknown)
