import unittest
from decimal import Decimal
from types import SimpleNamespace
from app.services.onec_purchase_guard import sync_purchase_costs


def item(cost, locked):
    return SimpleNamespace(purchase_price=cost, prices_locked=locked)


class OneCPurchaseGuardTest(unittest.TestCase):
    def test_breaking_locked_cost_is_preserved(self):
        p = SimpleNamespace(name='АЗУ Breaking A11', purchase_price=Decimal('208'), prices_locked=True)
        report = sync_purchase_costs({'guid': p}, [{'Ref_Key': 'guid'}], {'guid': {'cost': Decimal('174')}})
        self.assertEqual(p.purchase_price, Decimal('208'))
        self.assertEqual(report['locked_costs_preserved'], 1)

    def test_manual_locked_cost_survives_incoming_purchase(self):
        p = item(Decimal('800.50'), True)
        report = sync_purchase_costs({'guid': p}, [{'Ref_Key': 'guid'}],
                                    {'guid': {'cost': Decimal('950.00')}})
        self.assertEqual(p.purchase_price, Decimal('800.50'))
        self.assertEqual(report['locked_costs_preserved'], 1)
        self.assertEqual(report['costs_applied'], 0)

    def test_locked_cost_survives_missing_purchase(self):
        p = item(Decimal('800.50'), True)
        sync_purchase_costs({'guid': p}, [{'Ref_Key': 'guid'}], {})
        self.assertEqual(p.purchase_price, Decimal('800.50'))

    def test_unlocked_cost_updates_from_1c(self):
        p = item(Decimal('500'), False)
        report = sync_purchase_costs({'guid': p}, [{'Ref_Key': 'guid'}],
                                    {'guid': {'cost': Decimal('700')}})
        self.assertEqual(p.purchase_price, Decimal('700'))
        self.assertEqual(report['costs_applied'], 1)
        self.assertEqual(report['purchase_costs_changed'], 1)

    def test_unlocked_missing_cost_preserves_invoice_cost(self):
        p = item(Decimal('800'), False)
        report = sync_purchase_costs({'guid': p}, [{'Ref_Key': 'guid'}], {})
        self.assertEqual(p.purchase_price, Decimal('800'))
        self.assertEqual(report['purchase_costs_missing'], 1)

    def test_unlinked_product_unaffected(self):
        p = item(Decimal('100'), False)
        report = sync_purchase_costs({'other': p}, [{'Ref_Key': 'guid'}],
                                    {'guid': {'cost': Decimal('200')}})
        self.assertEqual(p.purchase_price, Decimal('100'))
        self.assertEqual(report['costs_applied'], 0)

    def test_repeat_sync_is_idempotent(self):
        p = item(Decimal('700'), False)
        report = sync_purchase_costs({'guid': p}, [{'Ref_Key': 'guid'}],
                                    {'guid': {'cost': Decimal('700')}})
        self.assertEqual(report['purchase_costs_changed'], 0)
