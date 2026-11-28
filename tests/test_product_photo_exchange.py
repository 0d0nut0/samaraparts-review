import io
import re
from contextlib import nullcontext
from uuid import uuid4

from PIL import Image

from app.config import settings
from app.models import MobaPrice, Product
from app.routers import onec
from app.services import onec_sessions, photo_import
from test_admin_ui_smoke import shop
from test_onec_sessions import FakeRedis


def photo(color):
    file = io.BytesIO()
    Image.new('RGB', (24, 32), color).save(file, 'PNG')
    return file.getvalue()


def test_real_commerceml_route_stages_exact_guid_and_retains_manual_photos(shop, monkeypatch, tmp_path):
    client, identity, db, _ = shop
    client.app.include_router(onec.router)
    monkeypatch.setattr(onec_sessions, 'redis_client', FakeRedis())
    monkeypatch.setattr(onec, 'sync_lock', lambda: nullcontext(tmp_path))
    monkeypatch.setattr(settings, 'ONEC_EXCHANGE_ENABLED', True)
    monkeypatch.setattr(settings, 'ONEC_STAGE_PRODUCT_PHOTOS', True)
    monkeypatch.setattr(settings, 'ONEC_UPLOAD_DIR', str(tmp_path / 'exchange'))
    monkeypatch.setattr(photo_import, 'MEDIA_ROOT', tmp_path / 'media')
    token = 'a' * 32
    onec_sessions.open_session(token)
    client.cookies.set(onec.COOKIE_NAME, token)
    item = db.get(Product, 1)
    item.onec_id = str(uuid4())
    db.commit()

    def upload(path, content):
        response = client.post('/1c_exchange', params={'type':'catalog', 'mode':'file','filename':path},
                               content=content)
        assert response.text == 'success'

    def load_xml(paths):
        assert client.get('/1c_exchange?type=catalog&mode=init').is_success
        xml = f'<КоммерческаяИнформация><Каталог><Товары><Товар><Ид>{item.onec_id}</Ид><Наименование>{item.name}</Наименование><Артикул>00123</Артикул>'
        for path, data in paths:
            xml += f'<Картинка>{path}</Картинка>'
            if data is not None:
                upload(path, data)
        xml += '</Товар></Товары></Каталог></КоммерческаяИнформация>'
        upload('import.xml', xml.encode())
        return client.get('/1c_exchange?type=catalog&mode=import&filename=import.xml')

    files = [('import_files/a.png', photo('red')), ('import_files/b.png', photo('blue')),
             ('import_files/c.png', photo('red'))]
    assert 'фото к проверке 1' in load_xml(files).text
    db.refresh(item)
    first, second = item.photo_sets['pending']
    assert not photo_import.MEDIA_ROOT.exists()
    admin_url = '/admin/products/1/photos'
    page = client.get(admin_url)
    csrf = re.search('name="csrf" value="([^"]+)"', page.text)[1]
    assert client.get(f'{admin_url}/{first}').content.startswith(b'\xff\xd8')
    assert client.post(admin_url, data={'csrf':'bad','action':'publish'}).status_code == 403
    assert client.post(admin_url, data={'csrf':csrf,'action':'publish','version':'old'}).status_code == 422

    response = client.post(admin_url, data={'csrf':csrf,'action':'manual','main':'1'},
                           files={'photo':('manual.png', photo('green'), 'image/png')}, follow_redirects=False)
    assert response.status_code == 303
    response = client.post(admin_url, data={'csrf':csrf,'action':'publish','version':','.join((first, second))},
                           follow_redirects=False)
    assert response.status_code == 303
    db.refresh(item)
    assert item.photo_sets['onec'] == [first, second]
    manual = item.photo_sets['manual'][0]
    assert item.image_url.endswith(manual)
    assert db.query(MobaPrice).filter_by(sku='00123').one().image == item.image_url
    assert len(list(photo_import.MEDIA_ROOT.glob('*.jpg'))) == 3
    assert photo_import.gallery_urls(item) == [
        f'/media/product-images/{manual}', '/media/test.jpg',
        f'/media/product-images/{first}', f'/media/product-images/{second}']
    assert 'фото к проверке' not in load_xml(files).text
    assert 'ошибок фото 1' in load_xml([('import_files/missing.png', None)]).text
    db.refresh(item)
    assert 'pending' not in item.photo_sets
    assert item.photo_sets['onec'] == [first, second]
    assert item.image_url.endswith(manual)
    identity['user'] = None
    assert client.get(admin_url, follow_redirects=False).status_code == 303
