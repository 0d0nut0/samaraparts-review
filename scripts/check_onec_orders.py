"""Read-only audit of exported site orders in 1C:UT11.

Usage: python -m scripts.check_onec_orders --limit 50
No OData writes, site commits, Telegram messages or changes to reserves.
Output excludes personal customer data and credentials.
"""
import argparse
import asyncio
import json
import sys

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import Order, OrderItem
from app.services.onec_odata import OneCClient
from app.services.onec_reconciliation import audit_orders


async def recent_exported_orders(limit: int):
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Order).where(Order.onec_exported_at.isnot(None))
            .options(selectinload(Order.items).selectinload(OrderItem.product))
            .order_by(Order.onec_exported_at.desc(), Order.id.desc()).limit(limit)
        )
        return list(result.scalars().all())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Read-only 1C order reconciliation')
    parser.add_argument('--limit', type=int, default=50, help='Recent exported orders (1..200)')
    parser.add_argument('--fail-on-attention', action='store_true',
                        help='Return code 2 if a discrepancy needs an operator review')
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 200:
        parser.error('--limit must be between 1 and 200')
    if not all((settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)):
        print('1C OData read-only audit is not configured', file=sys.stderr)
        return 1
    try:
        orders = asyncio.run(recent_exported_orders(args.limit))
        client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN,
                            settings.ONEC_ODATA_PASSWORD)
        try:
            report = audit_orders(client, orders)
        finally:
            client.close()
    except Exception as exc:
        print(f'1C read-only audit failed: {type(exc).__name__}', file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 2 if args.fail_on_attention and report['attention'] else 0


if __name__ == '__main__':
    sys.exit(main())
