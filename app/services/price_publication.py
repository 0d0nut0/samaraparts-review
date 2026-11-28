"""Verify selling prices in 1C before committing an explicit site edit."""
import asyncio
try:
    import fcntl
except ImportError:  # Windows development cannot safely coordinate with the Linux worker.
    fcntl = None
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings
from app.services import onec_exchange


@asynccontextmanager
async def verified_publication(db, skus, *, require_purchase=False, purchase_skus=None, expected_costs=None):
    if not settings.ONEC_SOURCE_ONLY:
        yield
        return
    if fcntl is None:
        raise ValueError('Публикация цен в 1С доступна только на сервере с поддержкой блокировок.')
    folder = Path('var/onec-sync')
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'sync.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Сейчас идёт обмен с 1С. Повторите сохранение после его завершения.')
        from app.services.onec_lock import assert_publications_reconciled
        assert_publications_reconciled(folder)
        await db.flush()
        items = [r for r in (await onec_exchange.price_feed(db))['items'] if r['sku'] in set(skus)]
        if len(items) != len(set(skus)) or any(not r.get('id') for r in items):
            raise ValueError('Для записи цен нужны связь товара с 1С и положительные ОПТ и розница.')
        required_purchase = set(skus) if require_purchase else set(purchase_skus or ())
        if not required_purchase <= set(skus):
            raise ValueError('Закупка относится к товару вне подтверждённого списка.')
        if any(not r.get('purchase') or r['purchase'] <= 0 for r in items if r['sku'] in required_purchase):
            raise ValueError('Для каждого товара нужна положительная закупочная цена.')
        if purchase_skus is not None:
            # Empty cells preserve 1C purchase prices; never republish a stale site cost.
            items = [dict(r, purchase=r.get('purchase') if r['sku'] in required_purchase else None)
                     for r in items]

        from run_onec_sync import save_site_backup
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        await save_site_backup(folder, stamp)
        journal = folder / f'publication-manual-{stamp}.json'
        publication = None

        def verify():
            nonlocal publication
            from run_onec_sync import return_prices, save_private
            from app.services.onec_odata import OneCClient, changed_price_rows, TIERS
            client = OneCClient(settings.ONEC_ODATA_URL, settings.ONEC_ODATA_LOGIN, settings.ONEC_ODATA_PASSWORD)
            try:
                def verify_costs():
                    if expected_costs:
                        from app.services.excel_price_publication import read_source, catalogue_export_costs
                        source = read_source(client, settings.ONEC_PRICE_TYPE_PURCHASE)
                        costs, _ = catalogue_export_costs(source)
                        for item in items:
                            if item['sku'] in expected_costs and costs.get(item['id'], {}).get('cost') != expected_costs[item['sku']]:
                                raise ValueError('Проверенная закупка изменилась после предпросмотра')
                verify_costs()
                currencies = client.rows('Catalog_Валюты', {'$select': 'Ref_Key,Code'})
                rubs = [r['Ref_Key'] for r in currencies if str(r.get('Code')) == '643']
                if len(rubs) != 1:
                    raise ValueError('В 1С не найден однозначный рубль')
                purchase = [t for t in client.price_types() if t['Description'] == settings.ONEC_PRICE_TYPE_PURCHASE]
                valid_purchase = (len(purchase) == 1 and purchase[0].get('ВалютаЦены_Key') == rubs[0]
                                  and purchase[0].get('СпособЗаданияЦены') == 'Вручную')
                if required_purchase and not valid_purchase:
                    raise ValueError('В 1С не найден однозначный ручной рублёвый вид закупочной цены.')
                from app.services.excel_price_publication import selling_type_ids
                types = selling_type_ids(client.price_types(), rubs[0])
                if valid_purchase:
                    types['purchase'] = purchase[0]['Ref_Key']
                current = client.current_prices()
                for item in items:
                    if item.get('super_wholesale') is None and current.get((item['id'], types['super_wholesale']), {}).get('Цена') not in (None, 0):
                        raise ValueError('СУПЕРОПТ 1С существует при неизвестной закупке, требуется сверка')
                rows = changed_price_rows(items, types, current, rubs[0])
                save_private(folder / f'before-manual-1c-{stamp}.json', list(current.values()))
                publication = dict(state='prepared', items=items, types=types, rub=rubs[0],
                                   before=list(current.values()), rows=rows)
                save_private(journal, publication)
                documents = return_prices(client, rows, rub=rubs[0], folder=folder, stamp=stamp, price_table='Товары2_5')
                publication['documents'] = documents
                if changed_price_rows(items, types, client.current_prices(), rubs[0]):
                    raise ValueError('Итоговая сверка всех цен 1С не пройдена')
                verify_costs()
                publication['state'] = 'onec_verified'
                save_private(journal, publication)
            finally:
                client.close()

        from run_onec_sync import save_private
        try:
            task = asyncio.create_task(asyncio.to_thread(verify))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            # Keep the process lock through the site's commit or rollback.
            yield
            publication['state'] = 'complete'
            save_private(journal, publication)
        except BaseException:
            if publication is not None:
                publication['state'] = 'review_required'
                save_private(journal, publication)
            raise
