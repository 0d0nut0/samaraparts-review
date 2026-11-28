"""Submit active service-part pages after the owner has deployed the key."""
import asyncio
import re
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import MobaPrice, Product


async def run():
    origin = settings.SITE_URL.rstrip('/')
    parsed = urlsplit(origin)
    key = settings.INDEXNOW_KEY
    if parsed.scheme != 'https' or parsed.path or not re.fullmatch(r'[A-Za-z0-9-]{8,128}', key):
        raise ValueError('Укажите HTTPS-адрес магазина и действующий ключ IndexNow')
    location = f'{origin}/{key}.txt'
    async with AsyncSessionLocal() as db:
        skus = (await db.scalars(select(Product.sku).join(MobaPrice, MobaPrice.sku == Product.sku)
                                .where(Product.is_active == 1, MobaPrice.sp_retail > 0)
                                .order_by(Product.sku))).all()
    urls = [origin + '/catalog?cat=service-original', *(origin + '/catalog/' + quote(s, safe='') for s in skus)]
    async with httpx.AsyncClient(timeout=25) as client:
        response = await client.get(location)
        response.raise_for_status()
        if response.text.strip() != key:
            raise ValueError('Домен ещё не отдаёт действующий ключ')
        for start in range(0, len(urls), 10000):
            response = await client.post('https://api.indexnow.org/indexnow', json={
                'host': parsed.hostname, 'key': key, 'keyLocation': location, 'urlList': urls[start:start+10000]})
            response.raise_for_status()
            print(f'IndexNow HTTP {response.status_code}: передано адресов {len(urls[start:start+10000])}')


if __name__ == '__main__':
    asyncio.run(run())
