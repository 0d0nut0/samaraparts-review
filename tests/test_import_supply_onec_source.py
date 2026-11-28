"""A site-side receipt must not bypass the 1C source of truth."""
from unittest.mock import patch

import pytest

from scripts import import_supply


def test_direct_remax_receipt_is_blocked_in_onec_source_only_mode():
    with patch("app.config.settings.ONEC_SOURCE_ONLY", True), patch.object(import_supply, "SessionLocal") as db:
        with pytest.raises(ValueError, match="1C is the inventory source"):
            import_supply.apply([], 1)
        db.assert_not_called()


def test_invoice_source_is_structurally_complete_without_writing_stock():
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "data" / "imports" / "remax_glass_2026-10-05.csv"
    rows = import_supply.read_glass(str(source))
    assert len(rows) == 44
    assert sum(item.qty for item in rows) == 443
    assert sum(item.qty * item.cost for item in rows) == 92975
    assert len({item.sku for item in rows}) == 44
