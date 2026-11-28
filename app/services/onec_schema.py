"""Read published 1C schema without reading business records or changing rights."""
from defusedxml.ElementTree import fromstring


def order_schema(xml):
    root = fromstring(xml)
    result = {}
    for item in root.iter():
        if item.tag.rsplit('}', 1)[-1] != 'EntityType':
            continue
        name = item.get('Name', '')
        if not (name.startswith('Document_ЗаказКлиента')
                or name.startswith('Document_РеализацияТоваровУслуг')
                or name.startswith('AccumulationRegister_')
                and any(word in name for word in ('Заказ', 'Резерв', 'Отгруз', 'Остат', 'ТоварыНаСкладах'))):
            continue
        result[name] = {p.get('Name'): p.get('Type') for p in item
                        if p.tag.rsplit('}', 1)[-1] == 'Property'}
    return result


def read_order_schema(client):
    response = client.client.get(client.base.rstrip('/') + '/$metadata')
    response.raise_for_status()
    return order_schema(response.content)
