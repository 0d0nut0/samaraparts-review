"""Only explicitly reviewed nomenclature names may be changed in 1C."""
import httpx
import pytest
from app.services.onec_odata import OneCClient
from app.services.onec_catalog_editor import read_item, update_name
from app.templating import templates

GUID = 'f16b3b1e-27c1-47a8-95ef-6cf1cf6c1ae4'


def fake_client(*, first_name='Батарея Honor 20', first_version='v1'):
    state = {'Description': first_name, 'DataVersion': first_version}
    calls = []

    def handle(request):
        calls.append((request.method, str(request.url), request.headers.get('if-match')))
        assert request.url.host == '1c.example'
        assert "Catalog_Номенклатура(guid'" in request.url.path
        if request.method == 'GET':
            return httpx.Response(200, json={
                'Ref_Key': GUID, 'Description': state['Description'],
                'Артикул': '12345', 'DataVersion': state['DataVersion'],
                'IsFolder': False, 'DeletionMark': False
            })
        if request.method == 'PATCH':
            if request.headers.get('if-match') != state['DataVersion']:
                return httpx.Response(412, json={'error': 'conflict'})
            body = __import__('json').loads(request.content)
            assert set(body) == {'Description'}
            state['Description'] = body['Description']
            state['DataVersion'] = 'v2'
            return httpx.Response(204)
        raise AssertionError('Unexpected method')
    client = OneCClient('https://1c.example/odata', 'api', 'secret',
                        transport=httpx.MockTransport(handle))
    return client, state, calls


def test_1c_name_patch_has_if_match_and_readback():
    client, state, calls = fake_client()
    try:
        before = read_item(client, GUID)
        result = update_name(client, GUID, 'Аккумулятор Honor 20',
                             expected_version=before['DataVersion'])
    finally:
        client.close()
    assert state['Description'] == 'Аккумулятор Honor 20'
    assert result['DataVersion'] == 'v2'
    assert [method for method, _, _ in calls] == ['GET', 'GET', 'PATCH', 'GET']
    assert calls[2][2] == 'v1'


def test_conflicting_1c_edit_is_rejected_without_patch():
    client, state, calls = fake_client(first_version='changed')
    try:
        with pytest.raises(ValueError, match='после предпросмотра'):
            update_name(client, GUID, 'Новое имя', expected_version='v1')
    finally:
        client.close()
    assert all(method != 'PATCH' for method, _, _ in calls)
    assert state['Description'] == 'Батарея Honor 20'


@pytest.mark.parametrize('name', ['', 'X' * 101, 'Название\nопасное'])
def test_invalid_names_are_rejected_before_network(name):
    client, _, calls = fake_client()
    try:
        with pytest.raises(ValueError, match='100 символов'):
            update_name(client, GUID, name, expected_version='v1')
    finally:
        client.close()
    assert not calls


def test_arbitrary_object_id_is_rejected():
    client, _, calls = fake_client()
    try:
        with pytest.raises(ValueError, match='GUID'):
            update_name(client, '../../Document_ЗаказКлиента', 'Название', expected_version='v1')
    finally:
        client.close()
    assert not calls


def test_admin_template_parses():
    assert templates.env.get_template('admin_onec_product.html')
