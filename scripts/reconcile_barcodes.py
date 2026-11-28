"""Compare all linked site items with a complete read-only 1C register snapshot."""
import argparse
import asyncio
import csv
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from sqlalchemy import select
from app.models.product import Product, ProductBarcode
from app.config import settings
from app.database import AsyncSessionLocal
from app.services.barcode_sync import reconcile
from app.services.onec_odata import OneCClient, ZERO


async def run(output: Path, confirm=None):
    client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
    try:
        goods = client.rows('Catalog_Номенклатура', {'$filter':'IsFolder eq false', '$select':'Ref_Key,Description,DeletionMark', '$orderby':'Ref_Key'})
        rows = client.rows('InformationRegister_ШтрихкодыНоменклатуры')
    finally:
        client.close()
    if not goods or not rows:
        raise ValueError('Пустая выгрузка 1С. Для массовой очистки требуется проверка источника')
    codes = defaultdict(list)
    for r in rows:
        if all(r.get(k) in ('', None, ZERO) for k in ('Характеристика_Key','Серия_Key','Упаковка_Key')):
            codes[r['Номенклатура_Key']].append(r['Штрихкод'])
    if not any(codes.values()):
        raise ValueError('Регистр не содержит штрихкодов базовой номенклатуры')
    incoming = [(r['Ref_Key'], codes[r['Ref_Key']]) for r in goods if not r['DeletionMark']]
    async with AsyncSessionLocal() as db:
        report = await reconcile(db, incoming, apply=bool(confirm))
        seen = {r['guid'] for r in report}
        for r in goods:
            if not r['DeletionMark'] and r['Ref_Key'] not in seen:
                report.append(dict(name=r['Description'],sku='',guid=r['Ref_Key'],before=[],after=codes[r['Ref_Key']],
                                   status='нет связи с сайтом',comment=''))
        current_guids = {r['Ref_Key'] for r in goods if not r['DeletionMark']}
        active_codes = defaultdict(set)
        for pid, value in await db.execute(select(ProductBarcode.product_id, ProductBarcode.value)):
            active_codes[pid].add(value)
        for prod in (await db.execute(select(Product).order_by(Product.id))).scalars():
            if prod.onec_id in current_guids:
                continue
            before = active_codes[prod.id]
            if prod.barcode:
                before.add(prod.barcode)
            report.append(dict(name=prod.name, sku=prod.sku, guid=prod.onec_id or '',
                               before=sorted(before), after=[], status='нет действующей связи с 1С',
                               comment='Прежние коды сохранены'))
        digest = sha256(json.dumps(report, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if confirm and confirm != digest:
            raise ValueError('Сверка изменилась. Повторите предварительный просмотр')
        with output.open('w',encoding='utf-8-sig',newline='') as f:
            w = csv.writer(f,delimiter=';')
            w.writerow(['Товар','Артикул сайта','GUID 1С','До','Актуальные коды 1С','Результат','Комментарий'])
            for r in report:
                w.writerow([r['name'],r['sku'],r['guid'],', '.join(r['before']),', '.join(r['after']),r['status'],r['comment']])
        if confirm:
            await db.commit()
        else:
            await db.rollback()
        print(f'{len(report)} строк. Хеш сверки {digest}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--confirm',help='Хеш предыдущего предварительного просмотра')
    args = parser.parse_args()
    asyncio.run(run(args.output,args.confirm))
