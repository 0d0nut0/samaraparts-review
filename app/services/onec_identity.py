"""Read-only planning for bounded identity quarantine in inventory-only jobs."""
from dataclasses import dataclass
from hashlib import sha256
import json
from types import SimpleNamespace


class IdentityConflict(ValueError):
    def __init__(self, product, incoming_onec_id, matched_by):
        super().__init__(f'Товар {product.sku} уже связан с другим Ид 1С')
        self.product = product
        self.incoming_onec_id = incoming_onec_id
        self.matched_by = matched_by


def identity_indexes(products):
    by_guid, by_sku = {}, {}
    for product in products:
        if product.onec_id:
            if product.onec_id in by_guid and by_guid[product.onec_id] is not product:
                raise ValueError('Неоднозначная связь GUID 1С с товарами сайта')
            by_guid[product.onec_id] = product
        if product.sku in by_sku and by_sku[product.sku] is not product:
            raise ValueError('Неоднозначный SKU товара сайта')
        by_sku[product.sku] = product
    return by_guid, by_sku


def resolve_identity(by_guid, by_sku, onec_id, sku, barcode=''):
    """The primary GUID wins; fallback identifiers may never rebind another GUID."""
    product, matched_by = by_guid.get(onec_id), 'onec_id'
    if product is None and sku:
        product, matched_by = by_sku.get(sku), 'sku'
    if product is None and barcode:
        product, matched_by = by_sku.get(barcode), 'barcode'
    if product is not None and product.onec_id and product.onec_id != onec_id:
        raise IdentityConflict(product, onec_id, matched_by)
    return product


@dataclass(frozen=True)
class CatalogPlan:
    source_sha256: str
    conflicts: tuple[dict, ...]
    excluded_onec_ids: frozenset[str]
    excluded_product_ids: frozenset[int]
    excluded_skus: frozenset[str]

    def report(self):
        items = sorted(self.conflicts, key=lambda r: (r['incoming_onec_id'], r['existing_onec_id'], r['matched_by']))
        fingerprint = sha256(json.dumps(items, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        return dict(count=len(items), protected_products=len(self.excluded_product_ids),
                    excluded_onec_ids=sorted(self.excluded_onec_ids),
                    fingerprint=fingerprint, items=items)


async def plan_catalog(db, xml_bytes, *, products=None):
    from sqlalchemy import select
    from app.models import Product
    from app.services.onec_exchange import _strip_ns, safe_fromstring, _catalog_maps, _catalog_identity
    if products is None:
        products = list((await db.execute(select(Product))).scalars())
    products = list(products)
    by_guid, by_sku = identity_indexes(products)
    originals = dict(by_guid)
    name_to_sku, approved_names = _catalog_maps()
    root = _strip_ns(safe_fromstring(xml_bytes))
    nodes = [_catalog_identity(item, name_to_sku, approved_names) for item in root.iter('Товар')]
    valid = [n for n in nodes if n['onec_id'] and n['name'] and '#' not in n['onec_id']]
    from collections import Counter
    if any(count > 1 for count in Counter(n['onec_id'] for n in valid).values()):
        raise ValueError('Снимок каталога содержит повторяющийся GUID 1С')
    conflicts, excluded = [], set()
    for node in valid:
        via_mapping = False
        try:
            product = resolve_identity(by_guid, by_sku, node['onec_id'], node['sku'],
                                       '' if node['deleted'] else node['barcode'])
            if product is None and node['mapped_sku'] and not node['deleted']:
                via_mapping = True
                product = resolve_identity(by_guid, by_sku, node['onec_id'], node['mapped_sku'])
        except IdentityConflict as error:
            existing = error.product
            excluded.update((node['onec_id'], existing.onec_id))
            conflicts.append(dict(kind='linked_to_other_guid' if existing.onec_id in originals else 'new_batch_sku_collision',
                incoming_onec_id=node['onec_id'], existing_onec_id=existing.onec_id,
                sku=existing.sku, incoming_sku=node['sku'], incoming_name=node['name'],
                existing_name=existing.name, matched_by='mapped_sku' if via_mapping else error.matched_by,
                deleted_node=node['deleted']))
            continue
        if product is None and not node['deleted']:
            # Model creation before any flush, so duplicate new SKUs quarantine
            # both incoming GUIDs, independent of their order in the source.
            product = SimpleNamespace(id=None, sku=node['sku'], onec_id=node['onec_id'], name=node['name'])
            by_guid[node['onec_id']] = product
            by_sku[product.sku] = product
        elif product is not None and not product.onec_id and not node['deleted']:
            # Do not mutate the ORM object while planning a first binding.
            planned = SimpleNamespace(id=product.id, sku=product.sku,
                                      onec_id=node['onec_id'], name=product.name)
            by_guid[node['onec_id']] = planned
            by_sku[product.sku] = planned
    # Include unbound products whose simulated first binding became ambiguous.
    protected = [p for p in products if p.onec_id in excluded or
                 (p.sku in by_sku and by_sku[p.sku].onec_id in excluded)]
    return CatalogPlan(sha256(xml_bytes).hexdigest(), tuple(conflicts), frozenset(excluded),
                       frozenset(p.id for p in protected), frozenset(p.sku for p in protected))
