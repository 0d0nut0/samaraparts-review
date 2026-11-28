"""Protect administrator-locked purchase costs during the 1C OData synchronization.

This function changes only ORM objects passed by the caller. It neither commits nor
contacts 1C. The surrounding transaction decides whether to persist changes.
"""


def sync_purchase_costs(linked, catalog, costs):
    """Apply purchase costs to *unlocked* linked products only.

    Missing cost entries preserve the site's current cost: absence in a 1C
    snapshot does not establish that an invoice-derived cost is invalid.
    A locked product keeps its manually validated purchase price.
    """
    report = dict(costs_applied=0, locked_costs_preserved=0,
                  purchase_costs_changed=0, purchase_costs_cleared=0,
                  purchase_costs_missing=0)
    for row in catalog:
        key = row['Ref_Key']
        product = linked.get(key)
        if product is None:
            continue
        if getattr(product, 'prices_locked', False):
            report['locked_costs_preserved'] += 1
            continue
        if key not in costs or costs[key].get('cost') is None:
            report['purchase_costs_missing'] += 1
            continue
        incoming = costs[key]['cost']
        report['costs_applied'] += 1
        if product.purchase_price != incoming:
            if incoming is None:
                report['purchase_costs_cleared'] += 1
            product.purchase_price = incoming
            report['purchase_costs_changed'] += 1
    return report
