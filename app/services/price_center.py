"""Saved, explicit source policies. Refresh creates proposals, never applies prices."""
import json
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from app.services import excel_prices as excel


def input_number(value, label, *, optional=False):
    raw = str(value or '').strip().replace(',', '.')
    if not raw and optional:
        return None
    try:
        number = Decimal(raw)
        if not number.is_finite():
            raise InvalidOperation
        return float(number)
    except InvalidOperation:
        raise ValueError(label + ': введите число') from None


def form_row(form, product):
    return dict(sku=product.sku, name=product.name, onec_id=product.onec_id, active=product.is_active,
        barcode=str(form.get('barcode') or '').strip(), cost=float(product.purchase_price) if product.purchase_price is not None else None,
        cost_source=str(form.get('cost_source') or '').strip(), cost_confirmed=form.get('cost_confirmed'),
        mode=form.get('mode'), manual_opt=input_number(form.get('manual_opt'), 'Ручной ОПТ', optional=True) if form.get('mode') == 'Ручная' else None,
        cost_markup=.22 if form.get('mode') == 'По закупке' else None,
        moba_name=form.get('moba_name'), moba_sku=form.get('moba_sku'), moba_url=form.get('moba_url'),
        moba_opt=input_number(form.get('moba_opt'), 'Зелёный ОПТ', optional=True) if form.get('mode') == 'Moba' else None,
        moba_kind='ОПТ', moba_at=form.get('moba_at'), moba_confirmed=form.get('moba_confirmed'),
        reviewer=str(form.get('reviewer') or '').strip(), note=str(form.get('note') or '').strip(), selected='ДА', line=1)


def load_supplier(path, *, now=None, max_age_hours=48):
    now = now or datetime.now(timezone.utc)
    try:
        path = Path(path)
        if path.stat().st_size > 50 * 1024 * 1024:
            raise ValueError('Файл Moba слишком большой')
        snapshot = json.loads(path.read_text(encoding='utf-8'))
        stamp = datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00'))
        if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0) or not timedelta(0) <= now - stamp <= timedelta(hours=max_age_hours):
            raise ValueError('Снимок Moba устарел или дата не в UTC')
        if snapshot.get('complete') is not True or snapshot.get('errors') or not isinstance(snapshot.get('products'), list) or not snapshot['products']:
            raise ValueError('Снимок Moba неполный')
        return snapshot
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        raise ValueError('Нет полного свежего снимка Moba. Обновите источник перед предпросмотром') from None


def card_url(value):
    value = str(value or '')
    if value.startswith('/catalog/'):
        value = 'https://moba.ru' + value
    url = urlsplit(value)
    if url.scheme != 'https' or url.hostname not in ('moba.ru', 'www.moba.ru') or url.username or url.password or not url.path.strip('/'):
        raise ValueError('Карточка Moba не подтверждена')
    return url.path.rstrip('/')  # Ignore only tracking query and canonical host alias.


def article_index(snapshot):
    by_article = defaultdict(list)
    for record in (snapshot or {}).get('products', []):
        if isinstance(record, dict) and isinstance(record.get('article'), str):
            by_article[record['article']].append(record)
    return by_article


def exact_supplier_price(row, by_article):
    hits = by_article.get(row.get('moba_sku'), [])
    if len(hits) != 1:
        raise ValueError('Точный артикул Moba отсутствует или неоднозначен; нужно ручное сопоставление')
    hit = hits[0]
    if hit.get('name') != row.get('moba_name') or card_url(hit.get('link')) != card_url(row.get('moba_url')):
        raise ValueError('Имя или карточка Moba отличаются от снимка; проверьте соответствие')
    return excel.money(hit.get('discountPrice'), 'Зелёный ОПТ Moba')


def prefer_moba_for_manual(row, policy, snapshot):
    """An owner edit saves a fallback while a proven fresh supplier price wins."""
    if excel.mode(row) != 'Ручная' or not policy or not policy.get('moba_sku') or snapshot is None:
        return row
    from app.services.price_policy import supplier_record
    hit, _ = supplier_record(policy, article_index(snapshot))
    if hit is None:
        return row
    return {**row, 'mode':'Moba', 'fallback':dict(opt=str(row['manual_opt']), source='manual'),
            'moba_sku':policy['moba_sku'], 'moba_name':policy['moba_name'], 'moba_url':policy['moba_url'],
            'moba_opt':hit['discountPrice'], 'moba_at':snapshot['fetched_at'], 'moba_kind':'ОПТ', 'moba_confirmed':'ДА'}


def protected_manual(product, policy):
    if not product.prices_locked:
        return False
    if policy is not None and policy.pricing_mode == 'moba' and policy.moba_sku:
        return False
    if policy is None or policy.pricing_mode == 'manual':
        return True
    approved = policy.evidence.get('prices') or {}
    return any(value is None or approved.get(tier) is None
               or Decimal(str(value)) != Decimal(approved[tier])
               for tier, value in (('opt', product.price_opt), ('super_opt', product.price_super_opt),
                                   ('retail', product.price_base)))


def refresh_rows(policies, products, source, supplier=None):
    """Only saved Moba/cost policies. Missing/changed evidence remains a visible error."""
    from app.services.excel_price_publication import catalogue_export_costs, source_verifier
    relevant = {products[e.sku].onec_id for e in policies if e.pricing_mode in ('moba','purchase') and e.sku in products}
    scoped = {**source, 'purchase_prices':[r for r in source['purchase_prices'] if r.get('Номенклатура_Key') in relevant],
              'receipts':[{**d, 'Товары':[r for r in d.get('Товары',[]) if r.get('Номенклатура_Key') in relevant]} for d in source['receipts']]}
    costs, _ = catalogue_export_costs(scoped)
    check = source_verifier(source, costs)
    by_article = article_index(supplier)
    rows, manual_skipped = [], 0
    for policy in policies:
        if policy.pricing_mode == 'manual':
            manual_skipped += 1
            continue
        p = products.get(policy.sku)
        if p is None or not p.is_active:
            continue
        if protected_manual(p, policy):
            manual_skipped += 1
            continue
        saved = dict(policy.evidence)
        saved.update(sku=p.sku, name=p.name, onec_id=p.onec_id, active=p.is_active,
                     barcode=policy.barcode, mode=excel.MODE_LABELS[policy.pricing_mode], selected='ДА', line=len(rows)+1)
        cost = costs.get(p.onec_id)
        saved['cost'] = float(cost['cost']) if cost else None
        saved['cost_source'] = f"1С {cost['document']} {cost['date']}" if cost else ''
        saved['cost_confirmed'] = 'ДА' if cost else 'НЕТ'
        saved['refresh_errors'] = []
        saved.update(super_factor=None, retail_factor=None,
                     cost_markup=.22 if policy.pricing_mode == 'purchase' else None)
        if policy.pricing_mode == 'moba':
            try:
                value = exact_supplier_price(saved, by_article)
                saved.update(moba_opt=float(value), moba_at=supplier['fetched_at'], moba_confirmed='ДА', moba_kind='ОПТ')
            except (ValueError, TypeError, KeyError) as exc:
                saved.update(moba_opt=None, moba_confirmed='НЕТ')
                fallback = saved.get('fallback') or {}
                if fallback.get('opt'):
                    saved.update(mode='Ручная', manual_opt=float(fallback['opt']))
                else:
                    saved['refresh_errors'].append(str(exc))
        try:
            check(saved)
        except (ValueError, TypeError) as exc:
            saved['refresh_errors'].append(str(exc))
        rows.append(saved)
    return rows, manual_skipped


def live_product_fields(product, source):
    from app.services.excel_price_publication import checked_costs
    from app.services.onec_odata import ZERO
    costs = checked_costs(source, {product.onec_id})
    cost = costs.get(product.onec_id)
    owners = defaultdict(set)
    for row in source['barcodes']:
        if all(row.get(k) in (None, '', ZERO) for k in ('Характеристика_Key','Серия_Key','Упаковка_Key')):
            owners[str(row.get('Штрихкод'))].add(row.get('Номенклатура_Key'))
    codes = [code for code, keys in owners.items() if keys == {product.onec_id}]
    return dict(cost=float(cost['cost']) if cost else None,
                cost_source=f"1С {cost['document']} {cost['date']}" if cost else '',
                barcode=codes[0] if len(codes) == 1 else '')
