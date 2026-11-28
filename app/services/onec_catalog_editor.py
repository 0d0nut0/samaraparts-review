"""Restricted 1C nomenclature name editing with optimistic concurrency.

Do not reuse for orders, registers, balances, prices, or arbitrary OData fields.
Only explicit, previewed name changes are allowed; no blind HTTP retries.
"""
from uuid import UUID
from app.services.onec_odata import query_url

RESOURCE = 'Catalog_Номенклатура'


def _path(key: str) -> str:
    try:
        guid = str(UUID(str(key)))
    except (ValueError, TypeError, AttributeError):
        raise ValueError('У товара нет корректного GUID номенклатуры 1С') from None
    return f"{RESOURCE}(guid'{guid}')"


def read_item(client, key):
    path = _path(key)
    row = client.get(path, {'$select': 'Ref_Key,Description,Артикул,DataVersion,IsFolder,DeletionMark'})
    if not isinstance(row, dict) or str(UUID(str(row.get('Ref_Key')))) != str(UUID(str(key))):
        raise ValueError('1С вернула другую карточку товара; изменение отменено')
    if row.get('IsFolder') or row.get('DeletionMark'):
        raise ValueError('Папку или помеченный на удаление товар редактировать нельзя')
    if not row.get('DataVersion'):
        raise ValueError('1С не предоставила DataVersion для защиты от одновременной записи')
    return row


def update_name(client, key: str, new_name: str, *, expected_version: str) -> dict:
    """PATCH only Description with If-Match, then read back the stored value.

    The caller first previews this same DataVersion with the administrator.
    An intervening edit in 1C is rejected instead of silently overwritten.
    """
    name = (new_name or '').strip()
    if not 1 <= len(name) <= 100 or any(ord(ch) < 32 for ch in name):
        raise ValueError('Наименование 1С должно содержать 1–100 символов без управляющих знаков')
    if not expected_version or not isinstance(expected_version, str):
        raise ValueError('Нет проверенной версии карточки 1С; повторите предпросмотр')
    old = read_item(client, key)
    if old['DataVersion'] != expected_version:
        raise ValueError('Карточка была изменена в 1С после предпросмотра. Проверьте заново.')
    if old['Description'] == name:
        return old
    url = query_url(client.base, _path(key))
    # 1C documentation specifies If-Match as the exact DataVersion string.
    response = client.client.patch(url, json={'Description': name},
                                   headers={'If-Match': expected_version})
    if response.status_code == 412:
        raise ValueError('Конфликт версий: карточку изменили в 1С. Повторите предпросмотр.')
    if response.is_error:
        # Error bodies can include protected 1C data; don't expose them to admins or logs.
        raise ValueError(f'1С отклонила изменение номенклатуры (HTTP {response.status_code}). Проверьте права служебного пользователя.')
    stored = read_item(client, key)
    if stored.get('Description') != name:
        raise ValueError('Ответ 1С получен, но новое название не подтверждено чтением')
    return stored
