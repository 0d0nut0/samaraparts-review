"""Explicit supplier-name mappings from the owner's original workbook."""
import json
from collections import defaultdict
from pathlib import Path
from app.services.price_matching import normalize_name


def catalog_aliases(products, *, path=Path('deploy/catalog_aliases.json')):
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding='utf-8'))
    by_sku = {row['sku']: row for row in rows if row.get('sku')}
    by_name = defaultdict(dict)
    for i, row in enumerate(rows):
        for field in ('name', 'print_name'):
            name = row.get(field) or ''
            if name:
                by_name[normalize_name(name)][i] = row
                # 1C's old importer used a 100-character name. Only use a
                # truncated mapping if it still identifies exactly one row.
                if field == 'name' and len(name) > 100:
                    by_name[normalize_name(name[:100])][i] = row
    result = {}
    for product in products:
        sku = product.sku
        row = by_sku.get(sku)
        if row is None:
            hits = by_name.get(normalize_name(product.name), {})
            row = next(iter(hits.values())) if len(hits) == 1 else None
        if row is not None:
            result[sku] = row
    return result
