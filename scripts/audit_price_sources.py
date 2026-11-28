"""Read-only catalogue audit. Emits evidence, source decisions and review files.

Run from the checkout with --help for the required source files. No live client
or database session is created. Fuzzy candidates are copied to review only.
"""
import argparse
import csv
import gzip
import hashlib
import json
import random
import re
import shutil
from collections import Counter, defaultdict
from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import openpyxl

from app.services.catalog_aliases import catalog_aliases
from app.services.brand_names import public_name
from app.services.price_center import article_index
from app.services.price_matching import PriceMatcher, identity_conflicts
from app.services.price_policy import source_decision, validate_snapshot
from app.services.pricing import _positive


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream, delimiter=';'))


def write_csv(path, rows, fields=None):
    fields = fields or (list(rows[0]) if rows else ['status'])
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, delimiter=';', extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def excel_fallbacks(path, catalogue):
    book = openpyxl.load_workbook(path, read_only=True, data_only=False)
    result = {}
    source_names = json.loads(Path('deploy/catalog_source_names.json').read_text(encoding='utf-8'))
    try:
        for row in list(book.active.values)[1:]:
            sku, name = str(row[0] or '').strip(), str(row[1] or '').strip()
            # Formula caches in G contain markup ratios, not approved prices.
            value = row[6] if type(row[6]) in (int, float) else row[5]
            if type(value) not in (int, float):
                continue
            value = _positive(value)
            if value is None or value != value.to_integral_value():
                raise ValueError('Некорректный утверждённый ОПТ Excel: ' + sku)
            item = catalogue.get(sku, {})
            names = source_names.get(item.get('GUID 1С'), {})
            valid_names = {item.get('Номенклатура')}
            if item.get('Номенклатура') == names.get('display'):
                valid_names.add(names.get('original'))
            if sku in result or sku not in catalogue or (name not in valid_names and public_name(name) not in valid_names):
                raise ValueError('Неоднозначный SKU/наименование Excel: ' + sku)
            result[sku] = dict(opt=str(value), source='excel', file_sha256=hash_file(path),
                               cell='G' if type(row[6]) in (int, float) else 'F')
    finally:
        book.close()
    return result


def hash_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def historical_links(paths):
    """Only product-price COPY data. Customer tables are never collected."""
    result = []
    for path in paths:
        columns = None
        with gzip.open(path, 'rt') as stream:
            for line in stream:
                if line.startswith('COPY '):
                    match = re.match(r'COPY public\.moba_prices \((.*?)\) FROM stdin;', line)
                    columns = match[1].split(', ') if match else None
                elif line == '\\.\n':
                    columns = None
                elif columns:
                    row = dict(zip(columns, line.rstrip('\n').split('\t')))
                    link = row.get('link') or row.get('url')
                    if link and link != '\\N':
                        result.append(dict(sku=row['sku'], historical_url=link,
                                           historical_source=row.get('price_source'), file=path.name))
    return result


def build(args):
    built_at = datetime.now(timezone.utc).isoformat()
    args.output.mkdir(parents=True, exist_ok=True)
    current = read_csv(args.catalogue)
    catalogue = {row['SKU']: row for row in current}
    if len(catalogue) != len(current) or len({r['GUID 1С'] for r in current}) != len(current):
        raise ValueError('Коллизия SKU/GUID текущего каталога')
    snapshot = validate_snapshot(json.loads(args.moba.read_text(encoding='utf-8')))
    index = article_index(snapshot)
    matcher = PriceMatcher(snapshot['products'])
    products = [SimpleNamespace(sku=r['SKU'], onec_id=r['GUID 1С'], name=r['Номенклатура'],
                                barcode=r['Свой штрихкод'] or None) for r in current]
    source_names = json.loads(Path('deploy/catalog_source_names.json').read_text(encoding='utf-8'))
    originals = {p.sku: source_names.get(p.onec_id, {}).get('original', p.name)
                 if source_names.get(p.onec_id, {}).get('display') == p.name else p.name for p in products}
    aliases = catalog_aliases([SimpleNamespace(sku=p.sku, name=originals[p.sku]) for p in products], path=args.aliases)
    approved = read_csv(args.verified)
    accepted, review, approved_identity_review = {}, [], []
    owners = {}
    for row in approved:
        sku, article = row['SKU PARTS'], row['Артикул Moba']
        own = catalogue.get(sku)
        records = index.get(article, [])
        if (not own or own['GUID 1С'] != row['GUID 1C'] or own['Номенклатура'] != row['Название PARTS']
                or len(records) != 1 or records[0]['name'] != row['Название Moba']):
            raise ValueError('Не подтверждается предоставленная связка: ' + sku)
        if sku in accepted or article in owners:
            raise ValueError('Коллизия предоставленных связок')
        accepted[sku] = (records[0], 'owner_verified')
        owners[article] = sku
        conflicts = identity_conflicts(own['Номенклатура'], records[0]['name'])
        if conflicts:
            approved_identity_review.append(dict(sku=sku, name=own['Номенклатура'], moba_sku=article,
                                                 moba_name=records[0]['name'], reason=','.join(conflicts)))
    repaired = set()
    for row in approved_identity_review:
        sku = row['sku']
        hit = matcher.component_match(catalogue[sku]['Номенклатура'])
        if hit.product and owners.get(hit.product['article'], sku) == sku:
            old_article = accepted[sku][0]['article']
            owners.pop(old_article)
            owners[hit.product['article']] = sku
            accepted[sku] = (hit.product, hit.reason)
            repaired.add(sku)
            row.update(resolution='EXACT_COMPONENT_VERIFIED', correct_moba_sku=hit.product['article'],
                       correct_moba_name=hit.product['name'])
        else:
            row.update(resolution='MANUAL_REVIEW', correct_moba_sku='', correct_moba_name='')
    provisional = {}
    for p in products:
        if p.sku in accepted:
            continue
        # Complete token identity is sufficient on both current names and the
        # owner's explicit old Moba-name mapping. Never use fuzzy scores here.
        hit = matcher.strict_match(originals[p.sku])
        if not hit.product:
            hit = matcher.component_match(p.name)
        if not hit.product:
            hit = matcher.match({**aliases.get(p.sku, {}), 'name': originals[p.sku]})
        if hit.product:
            article = hit.product['article']
            conflicts = identity_conflicts(p.name, hit.product['name'])
            if hit.reason == 'exact_battery_code_and_quality':
                conflicts = ()
            if conflicts:
                review.append(dict(sku=p.sku, name=p.name, moba_sku=article, moba_name=hit.product['name'],
                                   reason='identity_conflict_' + ','.join(conflicts)))
            elif article in owners:
                review.append(dict(sku=p.sku, name=p.name, moba_sku=article, moba_name=hit.product['name'],
                                   reason='already_owned_by_' + owners[article]))
            else:
                provisional[p.sku] = (hit.product, hit.reason)
        elif hit.candidates:
            review.append(dict(sku=p.sku, name=p.name, moba_sku=','.join(hit.candidates), moba_name='', reason=hit.reason))
    counts = Counter(hit[0]['article'] for hit in provisional.values())
    for sku, (record, reason) in provisional.items():
        if counts[record['article']] != 1:
            review.append(dict(sku=sku, name=catalogue[sku]['Номенклатура'], moba_sku=record['article'],
                               moba_name=record['name'], reason='multiple_parts_skus'))
        else:
            accepted[sku] = (record, reason)
    manual = excel_fallbacks(args.excel, catalogue)
    reserve_rows = read_csv(args.reserve)
    reserves = defaultdict(list)
    for row in reserve_rows:
        reserves[row['Артикул / штрихкод']].append(row)
    cost_rows = read_csv(args.costs)
    costs = {}
    for row in cost_rows:
        key = row['GUID 1С']
        if key in costs or _positive(row['Закупка']) is None:
            raise ValueError('Коллизия/неверная проверенная закупка')
        costs[key] = dict(cost=_positive(row['Закупка']), document=row['Документ'], date=row['Дата'])
    policies, decisions, imports = [], [], []
    identity_reviews = {r['sku']:r['reason'] for r in approved_identity_review if r['sku'] not in repaired}
    matching_reviews = {r['sku']:r['reason'] for r in review}
    for p in products:
        row = catalogue[p.sku]
        policy = dict(sku=p.sku, onec_id=p.onec_id, name=p.name, barcode=p.barcode)
        if p.sku in matching_reviews:
            policy['matching_review'] = matching_reviews[p.sku]
        if p.sku in accepted:
            src, reason = accepted[p.sku]
            policy.update(moba_sku=src['article'], moba_name=src['name'],
                          moba_url='https://moba.ru' + src['link'], match_reason=reason,
                          binding_source_sha256=hash_file(args.verified) if reason == 'owner_verified' else hash_file(args.aliases),
                          moba_at=snapshot['fetched_at'], binding_verified_at=built_at)
            if p.sku in identity_reviews:
                policy['identity_review'] = identity_reviews[p.sku]
        fallback = manual.get(p.sku)
        candidates = reserves.get(p.sku, [])
        if not fallback and len(candidates) == 1 and candidates[0]['Ид 1С'] == p.onec_id and candidates[0]['Номенклатура'] == p.name:
            opt = _positive(candidates[0]['ОПТ'])
            if opt:
                fallback = dict(opt=str(opt), source='reserve', file_sha256=hash_file(args.reserve))
        if fallback:
            policy['fallback'] = fallback
        policies.append(policy)
        cost = costs.get(p.onec_id, {}).get('cost')
        decision = source_decision(p, None, policy, index, cost=cost)
        values = decision['values']
        old = _positive(row['Наш ОПТ, ₽'])
        report = dict(sku=p.sku, name=p.name, onec_id=p.onec_id,
                      old_opt=str(old) if old else '', target_opt=str(values['opt']) if values['opt'] else '',
                      source=decision['status'], moba_sku=policy.get('moba_sku', ''),
                      moba_name=policy.get('moba_name', ''), moba_url=policy.get('moba_url', ''),
                      match_reason=policy.get('match_reason', ''), cost=str(cost) if cost else '',
                      cost_document=costs.get(p.onec_id, {}).get('document', ''),
                      retail=str(values['base']) if values['base'] else '',
                      superopt=str(values['super_opt']) if values['super_opt'] else '',
                      old_lock=row['Защита ручной цены'], target_lock=decision['locked'],
                      opt_differs=bool(values['opt'] and old != values['opt']),
                      warnings=','.join(decision['warnings']), publication='DRY_RUN')
        decisions.append(report)
        if decision['status'] == 'moba':
            imports.append({'Артикул':p.sku, 'Утверждённый ОПТ':str(values['opt']), 'Закупка, ₽':'',
                            'Режим цены':'moba', 'Moba артикул':policy['moba_sku'], 'Moba наименование':policy['moba_name'],
                            'Moba URL':policy['moba_url'], 'Moba проверено UTC':snapshot['fetched_at']})
    paths = [args.catalogue, args.moba, args.verified, args.excel, args.reserve, args.costs, args.aliases,
             Path('deploy/catalog_source_names.json'), *args.history]
    provenance = {p.name:dict(sha256=hash_file(p), bytes=p.stat().st_size) for p in paths}
    manifest = dict(version=1, built_at=built_at, source_snapshot_at=snapshot['fetched_at'], sources=provenance, products=policies)
    (args.output/'price_policies.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
    write_csv(args.output/'full_dry_run.csv', decisions)
    write_csv(args.output/'moba_mode_import.csv', imports)
    write_csv(args.output/'binding_review.csv', review, ['sku','name','moba_sku','moba_name','reason'])
    write_csv(args.output/'approved_identity_review.csv', approved_identity_review)
    unresolved = [r for r in decisions if r['source'] != 'moba']
    write_csv(args.output/'unmatched.csv', unresolved)
    fuzzy = read_csv(args.fuzzy)
    review_skus = {r['sku'] for r in unresolved} | {r['sku'] for r in review}
    fuzzy = [{**r, 'status':'REVIEW_ONLY'} for r in fuzzy if r['sku'] in review_skus]
    write_csv(args.output/'fuzzy_review.csv', fuzzy)
    history = historical_links(args.history)
    write_csv(args.output/'historical_urls_review.csv', history, ['sku','historical_url','historical_source','file'])
    (args.output/'source_hashes.json').write_text(json.dumps(provenance, ensure_ascii=False, indent=2)+'\n')
    # An exported source copy is evidence of its export time, not a fresh live backup.
    shutil.copyfile(args.catalogue, args.output/'catalogue_export_before.csv')
    rng = random.Random(20261111)
    summary = dict(catalogue=len(current), moba_cards=len(snapshot['products']), snapshot_at=snapshot['fetched_at'],
                   owner_verified=len(approved), bindings=len(accepted), additional_bindings=len(accepted)-len(approved),
                   usable_moba_bindings=sum(r['source']=='moba' for r in decisions),
                   sources=dict(Counter(r['source'] for r in decisions)), excel_fallbacks=len(manual),
                   binding_review_rows=len(review), historical_urls=len(history),
                   approved_identity_review=len(identity_reviews), corrected_component_bindings=len(repaired),
                   unmatched=len(unresolved), known_purchase=sum(bool(r['cost']) for r in decisions),
                   unknown_purchase=sum(not r['cost'] for r in decisions),
                   moba_missing_purchase=sum(r['source']=='moba' and not r['cost'] for r in decisions),
                   moba_margin_conflicts=sum(r['source']=='moba' and 'opt_below_purchase_plus_10' in r['warnings'] for r in decisions),
                   opt_differences=sum(r['opt_differs'] for r in decisions),
                   existing_price_differences=sum(r['opt_differs'] and bool(r['old_opt']) for r in decisions),
                   newly_priceable=sum(r['opt_differs'] and not r['old_opt'] for r in decisions),
                   unresolved_with_current_price=sum(r['source']=='unresolved' and bool(r['old_opt']) for r in decisions),
                   unresolved_without_price=sum(r['source']=='unresolved' and not r['old_opt'] for r in decisions),
                   moba_opt_differences=sum(r['source']=='moba' and r['opt_differs'] for r in decisions),
                   published=0, live_verified=0,
                   random_catalogue_sample=rng.sample(decisions, min(5,len(decisions))),
                   random_moba_sample=rng.sample([r for r in decisions if r['source']=='moba'],5))
    (args.output/'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({k:v for k,v in summary.items() if not k.startswith('random_')}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('catalogue','moba','verified','excel','reserve','costs','fuzzy','output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--aliases',type=Path,default=Path('deploy/catalog_aliases.json'))
    parser.add_argument('--history',type=Path,nargs='*',default=[])
    build(parser.parse_args())


if __name__ == '__main__':
    main()
