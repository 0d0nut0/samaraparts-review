"""Build a selling-price rollback from a publication journal and a fresh 1C read.

Both inputs are JSON. Current prices use the same list format as the private
before-1c-prices backup. This command never writes to 1C or the site.
"""
import argparse
import json
from decimal import Decimal
from pathlib import Path


def rollback_plan(journal, current):
    def index(rows):
        result = {}
        for row in rows:
            key = row['Номенклатура_Key'], row['ВидЦены_Key']
            if key in result:
                raise ValueError('Неоднозначные цены регистра перед откатом')
            result[key] = row
        return result

    before, actual = index(journal['before']), index(current)
    intended = index(journal['rows'])
    allowed = {value for tier, value in journal['types'].items() if tier in ('retail','wholesale','super_wholesale')}
    restore, blocked = [], []
    for key, planned in intended.items():
        old, now = before.get(key), actual.get(key)
        reason = None
        if key[1] not in allowed:
            reason = 'purchase_or_unknown_type_requires_separate_reconciliation'
        elif old is None or Decimal(str(old.get('Цена', 0))) <= 0:
            reason = 'missing_old_price_requires_owned_document_unposting'
        elif old.get('Валюта_Key') != journal['rub']:
            reason = 'old_currency_requires_review'
        elif not Decimal(str(old['Цена'])).is_finite() or Decimal(str(old['Цена'])) != Decimal(str(old['Цена'])).to_integral_value():
            reason = 'old_selling_price_is_not_a_whole_ruble'
        elif now and now.get('Валюта_Key') == old.get('Валюта_Key') and Decimal(str(now['Цена'])) == Decimal(str(old['Цена'])):
            continue
        elif not now or now.get('Валюта_Key') != planned['Валюта_Key'] or Decimal(str(now['Цена'])) != Decimal(str(planned['Цена'])):
            reason = 'concurrent_change_requires_review'
        if reason:
            blocked.append(dict(product=key[0], price_type=key[1], reason=reason))
            continue
        restore.append({**planned, 'Цена':old['Цена'], 'Валюта_Key':old['Валюта_Key']})
    return dict(state='ready_for_review' if not blocked else 'manual_reconciliation_required',
                restore_rows=restore, blocked_rows=blocked, documents=journal.get('documents', []),
                site_restore='selling prices and evidence from full-site-before backup after 1C read-back')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--journal',type=Path,required=True)
    parser.add_argument('--current',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    result = rollback_plan(json.loads(args.journal.read_text()), json.loads(args.current.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    args.output.chmod(0o600)
    print(json.dumps(dict(state=result['state'], restore_rows=len(result['restore_rows']), blocked_rows=len(result['blocked_rows']))))


if __name__ == '__main__':
    main()
