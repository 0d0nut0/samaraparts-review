"""Offline Moba comparison is advisory and cannot publish a price."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal

import pytest

from scripts.audit_moba_opt import audit_prices


def snapshot(products=None, *, complete=True, age_hours=0):
    return {
        "complete": complete,
        "errors": [],
        "fetched_at": (datetime.now(timezone.utc)-timedelta(hours=age_hours)).isoformat(),
        "products": products if products is not None else [
            {"article":"MOB001","name":"Аккумулятор iPhone 11 OR100",
             "price":1200,"discountPrice":1000},
            {"article":"MOB002","name":"Дисплей Samsung S10+","price":2000,"discountPrice":1600},
        ],
    }


def test_exact_name_uses_green_wholesale_not_retail():
    rows=[{"sku":"1","name":"Аккумулятор iPhone 11 OR100","old_opt":Decimal(1000)}]
    result=audit_prices(rows,snapshot(),{})
    assert result[0]["Статус"]=="СОВПАДАЕТ"
    assert result[0]["ОПТ Moba discountPrice"]=="1000"
    assert result[0]["Розница Moba price"]=="1200"


def test_manual_override_preserves_lock_and_shows_difference():
    rows=[{"sku":"0001","name":"Аккумулятор iPhone 11 OR100","old_opt":Decimal(850)}]
    result=audit_prices(rows,snapshot(),{"0001":Decimal(1100)})
    assert result[0]["ОПТ к сверке"]=="1100"
    assert result[0]["Разница с Moba"]=="100"
    assert result[0]["Ручная цена защищена"]=="ДА"
    assert result[0]["Статус"].startswith("РУЧНАЯ / ЗАМОК")


def test_non_matching_model_never_proposes_false_automatic_price():
    rows=[{"sku":"1","name":"Дисплей Samsung S10","old_opt":Decimal(1000)}]
    result=audit_prices(rows,snapshot(),{})
    assert result[0]["Кандидат Moba артикул"]==""
    assert "НЕ МЕНЯТЬ" in result[0]["Статус"].upper() or "не менять" in result[0]["Статус"]


@pytest.mark.parametrize("changed",[
    {"complete":False},
    {"errors":["missing category"]},
    {"fetched_at":(datetime.now(timezone.utc)-timedelta(hours=49)).isoformat()},
])
def test_reject_partial_broken_and_stale_supplier(changed):
    data=snapshot();data.update(changed)
    with pytest.raises(ValueError):
        audit_prices([{"sku":"1","name":"Аккумулятор iPhone 11 OR100","old_opt":Decimal(1000)}],
                     data,{})


def test_missing_manually_protected_sku_blocks_report():
    with pytest.raises(ValueError, match="ручных SKU"):
        audit_prices([{"sku":"1","name":"Аккумулятор iPhone 11 OR100","old_opt":None}],
                     snapshot(),{"missing":Decimal(1100)})
