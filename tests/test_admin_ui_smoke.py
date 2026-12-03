"""Real template/SQL smoke checks against an expendable in-memory database.
No connection to production, 1C or Telegram; write scenarios below are local only.
"""
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import Category, City, User, Product, MobaPrice, Stock, Order, OrderItem
from app.models.user import UserRole
from app.routers import admin, cart, catalog, checkout
from app.services import accounts, catalog_tree


class Adapter:
    def __init__(self, db): self.db = db
    @property
    def no_autoflush(self): return self.db.no_autoflush
    async def execute(self, *a, **kw): return self.db.execute(*a, **kw)
    async def get(self, *a, **kw): return self.db.get(*a, **kw)
    async def commit(self): self.db.commit()
    async def rollback(self): self.db.rollback()
    async def flush(self): self.db.flush()
    async def refresh(self, obj): self.db.refresh(obj)
    def add(self, obj): self.db.add(obj)


@pytest.fixture
def shop():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    user = User(username='ui-admin', password_hash='test-only', role=UserRole.ADMIN, is_admin=True)
    cat = Category(name='Детали', slug='parts')
    city = City(name='Самара', slug='samara', is_active=True)
    db.add_all([user,cat,city]); db.flush()
    product = Product(sku='00123', name='Remax стекло', slug='remax', category_id=cat.id)
    db.add(product); db.flush()
    db.add_all([MobaPrice(sku=product.sku,name=product.name,price=100,our_base=120,our_opt=100,image='/media/test.jpg'),
                Stock(product_id=product.id,city_id=city.id,quantity=5)])
    order = Order(user_id=user.id,city_id=city.id,customer_name='Проверка <script>',customer_phone='+70000000000',
                  total_amount=200,created_at=datetime.now())
    order.items.append(OrderItem(product_id=product.id,quantity=2,price_at_time=100))
    db.add(order);db.commit()
    app = FastAPI()
    identity = {'user': user}
    @app.middleware('http')
    async def context(request: Request, call_next):
        current = identity['user']
        if current:
            sessions = identity.setdefault('sessions', {})
            request.scope['session'] = sessions.setdefault(current.id, {
                'user_id': current.id, 'pwv': accounts.session_fingerprint(current)})
        else:
            request.scope['session'] = {}
        request.state.user = current
        request.state.city = city
        request.state.cities = [city]
        return await call_next(request)
    async def database(): yield Adapter(db)
    app.dependency_overrides[get_db] = database
    app.include_router(admin.router);app.include_router(catalog.router);app.include_router(cart.router)
    app.include_router(checkout.router)
    catalog_tree.invalidate()
    with TestClient(app) as client:
        yield client, identity, db, order
    catalog_tree.invalidate();db.close();engine.dispose()


def test_customers_see_availability_but_staff_keep_exact_stock(shop):
    client, identity, db, _ = shop
    stock = db.query(Stock).one()
    stock.quantity = 253
    db.commit()
    identity['user'] = None
    for url in ['/catalog', '/catalog/00123']:
        # Production uses PostgreSQL; SQLite has no ~* regex ordering.
        with patch('app.routers.catalog._related_order', return_value=[MobaPrice.id]):
            response = client.get(url)
        assert response.status_code == 200
        assert 'В наличии' in response.text
        assert '253 шт.' not in response.text
        assert '>253<' not in response.text
    with patch('app.routers.catalog.search.conditions', return_value=[MobaPrice.sku == '00123']), \
         patch('app.routers.catalog.search.order_by', return_value=[MobaPrice.id]):
        suggestion = client.get('/catalog/suggest?q=Remax').json()['items']
    assert suggestion and suggestion[0]['available'] is True
    assert 'quantity' not in suggestion[0] and 'stock' not in suggestion[0]
    identity['user'] = db.query(User).filter_by(username='ui-admin').one()
    response = client.get('/admin/products')
    assert response.status_code == 200
    assert '253' in response.text
    assert db.get(Stock, stock.id).quantity == 253


def test_public_feed_reports_minimum_quantity_without_real_stock(shop):
    from app.routers import feed
    from xml.etree import ElementTree
    client, identity, db, _ = shop
    client.app.include_router(feed.router)
    db.connection().connection.driver_connection.create_function('greatest', 2, max)
    identity['user'] = None
    response = client.get('/feed.xml')
    assert response.status_code == 200
    tree = ElementTree.fromstring(response.content)
    assert tree.findall('.//offer')
    assert tree.findtext('.//quantity') == '1'
    assert tree.find('.//description') is None
    assert tree.find('.//offer').get('available') == 'true'
    assert db.query(Stock).one().quantity == 5


def test_original_collection_has_nine_categories_and_exact_membership(shop):
    client, identity, db, _ = shop
    cat = db.query(Category).first()
    for sku, name in [('sp-display', 'Дисплей Samsung A51 - OR (SP)'),
                      ('sp-battery', 'Аккумулятор Samsung A51 - OR (SP)'),
                      ('ordinary-or', 'Дисплей Samsung A51 - OR'),
                      ('hidden-sp', 'Дисплей Samsung A51 - OR (SP)')]:
        db.add(Product(sku=sku, name=name, slug=sku, category_id=cat.id, is_active=0 if sku == 'hidden-sp' else 1))
        db.add(MobaPrice(sku=sku, name=name, price=100, our_base=120))
    db.commit()
    catalog_tree.invalidate()
    identity['user'] = None
    root = client.get('/catalog?cat=service-original')
    assert root.status_code == 200
    assert all('service-original-' + key in root.text for key in [
        'displays', 'batteries', 'display-frames', 'middle-frames', 'back-covers',
        'charging-boards', 'flex-cables', 'speakers', 'connectors'])
    assert '/catalog/sp-display' in root.text and '/catalog/sp-battery' in root.text
    assert '/catalog/ordinary-or' not in root.text and '/catalog/hidden-sp' not in root.text
    for query in ['cat=service-original-displays', 'group=service-original-displays']:
        response = client.get('/catalog?' + query)
        assert response.status_code == 200
        assert '/catalog/sp-display' in response.text
        assert '/catalog/sp-battery' not in response.text
    empty = client.get('/catalog?cat=service-original-connectors')
    assert empty.status_code == 200 and 'пока нет товаров' in empty.text


def test_checkout_confirmation_requires_an_existing_owned_order(shop):
    client, identity, db, order = shop
    assert client.get(f'/checkout/success?order={order.id}').status_code == 200
    assert client.get('/checkout/success?order=999999999').status_code == 404
    assert client.get('/checkout/success', follow_redirects=False).headers['location'] == '/auth/account'
    other = User(username='other-confirmation-buyer', password_hash='test-only', role=UserRole.RETAIL)
    db.add(other); db.commit()
    identity['user'] = other
    assert client.get(f'/checkout/success?order={order.id}').status_code == 404
    identity['user'] = None
    response = client.get(f'/checkout/success?order={order.id}', follow_redirects=False)
    assert response.status_code == 303
    assert response.headers['location'] == '/auth/login'


@pytest.mark.parametrize('path', [
    '/admin/dashboard', '/admin/orders', '/admin/orders/1', '/admin/orders/new',
    '/admin/products','/admin/products/1','/admin/products/new','/admin/products/receive',
    '/admin/products/writeoff','/admin/inventory','/admin/alerts','/admin/forecast',
    '/admin/suppliers','/admin/users','/admin/wholesale','/admin/chats',
    '/admin/analytics','/admin/finance','/admin/settings','/admin/mailing',
    '/admin/export','/admin/export/stock.csv','/admin/guide','/admin/prices',
    '/admin/manual-bulk-prices','/admin/bulk-prices-template.csv','/admin/invoice-preview',
    '/admin/scan','/admin/product-photos','/admin/products/1/photos',
])
def test_admin_pages_render(shop, path):
    client, _, _, _ = shop
    response = client.get(path, follow_redirects=False)
    assert response.status_code in (200,303), (path,response.text[:300])


def test_universal_print_preserves_order_and_escapes_contact(shop):
    client, _, db, order = shop
    for address in [None,'Казань, тестовый адрес']:
        order.address=address; db.commit()
        for suffix in ['invoice','delivery-note']:
            response=client.get('/admin/orders/1/' + suffix)
            assert response.status_code == 200
            assert 'Заказ клиента № 1' in response.text
            assert 'data-order-code="00000001"' in response.text
            assert '<th colspan="2">Количество</th>' in response.text
            assert '&lt;script&gt;' in response.text
            if address:
                assert address in response.text
            else:
                assert '<dt>Адрес:</dt>' not in response.text
            for extra in ['Поставщик', 'ИНН', 'ОГРНИП', 'Основание', 'Скидка', 'Отпустил', 'Получил', 'цены зафиксированы', 'Для самовывоза и отправки']:
                assert extra not in response.text
            assert '<th>Артикул</th>' in response.text
            assert 'Накладная на доставку' not in response.text
    assert order.total_amount == 200
    assert db.get(Stock,1).quantity == 5


def test_photo_editor_shows_existing_catalog_images_without_changing_data(shop):
    from app.services.product_photos import reviewed_photos
    client, _, db, _ = shop
    product, listing = db.get(Product, 1), db.get(MobaPrice, 1)
    response = client.get('/admin/products/1/photos')
    assert 'src="/media/test.jpg"' in response.text
    assert 'Фото пока нет.' not in response.text
    product.image_url = '/media/manager.jpg'
    db.commit()
    assert 'src="/media/manager.jpg"' in client.get('/admin/products/1/photos').text
    sku, image = next(iter(reviewed_photos().items()))
    product.sku, listing.sku, product.image_url, listing.image = sku, sku, None, None
    db.commit()
    assert f'src="{image}"' in client.get('/admin/products/1/photos').text
    assert product.image_url is None
    assert listing.image is None
    assert listing.our_opt == 100
    assert db.get(Stock, 1).quantity == 5


def test_guest_chat_merge_preserves_unread_replies_and_open_question(shop):
    import asyncio
    from types import SimpleNamespace
    from app.models.chat import ChatThread, ChatMessage, ChatStatus
    from app.services import chat
    _, identity, db, _ = shop
    own = ChatThread(user_id=identity['user'].id, status=ChatStatus.CLOSED,
                     unread_client=2, unread_staff=1, last_message_at=datetime(2026, 1, 1))
    guest = ChatThread(guest_token='merge-test', name='Гость', phone='+70000000000',
                       status=ChatStatus.OPEN, unread_client=3, unread_staff=4,
                       last_message_at=datetime(2026, 2, 1))
    db.add_all([own, guest]); db.flush()
    guest_id = guest.id
    db.add_all([ChatMessage(thread_id=guest.id, sender='staff', text='Ответ до входа'),
                ChatMessage(thread_id=own.id, sender='client', text='Прежний вопрос')])
    db.commit()
    request = SimpleNamespace(session={'user_id': identity['user'].id, 'chat_token': 'merge-test'})
    merged = asyncio.run(chat.find_thread(request, Adapter(db)))
    assert merged.id == own.id
    assert (merged.unread_client, merged.unread_staff) == (5, 5)
    assert merged.status == ChatStatus.OPEN
    assert merged.last_message_at == datetime(2026, 2, 1)
    assert (merged.name, merged.phone) == ('Гость', '+70000000000')
    assert db.get(ChatThread, guest_id) is None
    assert {row.thread_id for row in db.query(ChatMessage)} == {own.id}
    assert 'chat_token' not in request.session
    again = asyncio.run(chat.find_thread(request, Adapter(db)))
    assert (again.unread_client, again.unread_staff) == (5, 5)


def test_admin_denies_guest_and_customer(shop):
    client, identity, db, _ = shop
    identity['user'] = None
    assert client.get('/admin/guide',follow_redirects=False).status_code == 303
    customer = User(username='customer', password_hash='test', role=UserRole.WHOLESALE)
    db.add(customer);db.commit();identity['user']=customer
    assert client.get('/admin/guide',follow_redirects=False).status_code == 403


def test_scanner_lookup_is_exact_read_only_and_admin_only(shop):
    from app.models import InventoryTransaction
    client, identity, db, _ = shop
    for page in ('/admin/products/receive', '/admin/products/writeoff'):
        html = client.get(page).text
        assert 'data-scan-code' in html
        assert 'data-scanner-form' in html
        assert 'admin_scanner.js' in html

    product = db.get(Product, 1)
    product.barcode, product.purchase_price, product.price_super_opt = '2000000000022', 70, 90
    db.commit()
    before_qty = db.get(Stock, 1).quantity
    before_movements = db.query(InventoryTransaction).count()
    found = client.get('/admin/api/scan?code=00123&city_id=1')
    assert found.status_code == 200
    assert found.json()['sku'] == '00123'
    assert found.json()['stock'] == before_qty
    assert found.json()['name'] == 'Remax стекло'
    by_barcode = client.get('/admin/api/scan?code=2000000000022')
    assert by_barcode.json()['sku'] == '00123'
    assert by_barcode.json()['purchase'] == '70.00'
    assert by_barcode.json()['super_opt'] == '90.00'
    conflict = Product(sku='2000000000022', name='Конфликт', slug='conflict', category_id=product.category_id)
    db.add(conflict); db.commit()
    assert client.get('/admin/api/scan?code=2000000000022').status_code == 409

    for path, expected in (
        ('/admin/api/scan?code=123&city_id=1', 404),
        ('/admin/api/scan?code=unknown&city_id=1', 404),
        ('/admin/api/scan?code=%0A&city_id=1', 400),
        ('/admin/api/scan?code=' + 'x' * 101, 400),
    ):
        assert client.get(path).status_code == expected
    assert db.get(Stock, 1).quantity == before_qty
    assert db.query(InventoryTransaction).count() == before_movements

    identity['user'] = None
    assert client.get('/admin/api/scan?code=00123', follow_redirects=False).status_code == 303
    ordinary = User(username='ordinary', password_hash='test-only', role=UserRole.RETAIL)
    db.add(ordinary)
    db.commit()
    identity['user'] = ordinary
    assert client.get('/admin/api/scan?code=00123').status_code == 403


def test_catalog_filters_and_pagination_links(shop):
    client, _, _, _ = shop
    response = client.get('/catalog?brand=Remax&min_price=90&max_price=110&with_photo=1&in_stock=1&sort=price_asc')
    assert response.status_code == 200
    assert 'Remax стекло' in response.text
    assert 'Сбросить фильтры' in response.text
    assert client.get('/catalog?min_price=-1').status_code == 422
    assert client.get('/catalog?min_price=NaN').status_code == 422
    assert client.get('/catalog?min_price=110&max_price=90').status_code == 200
    assert client.get('/catalog?sort=unknown').status_code == 200


def test_cart_quantity_buttons_replace_only_cart_contents(shop):
    client, _, _, _ = shop
    assert client.post('/cart/add', data={'sku': '00123'}).json()['count'] == 1
    response = client.post('/cart/set', data={'sku': '00123', 'qty': 1, 'target_qty': 2},
                           headers={'HX-Request': 'true'}, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers['HX-Trigger'] == 'cartUpdated'
    assert '<html' not in response.text and 'id="cart-content"' in response.text
    assert client.get('/cart/count').json()['count'] == 2
    response = client.post('/cart/set', data={'sku': '00123', 'qty': 2, 'target_qty': 1},
                           follow_redirects=False)
    assert response.status_code == 303
    assert client.get('/cart/count').json()['count'] == 1


def test_catalog_groups_display_quality_and_keeps_model_and_assembly_separate(shop):
    client, _, db, _ = shop
    base = 'Дисплей в сборе для iPhone 12 (Черный)'
    db.add_all([
        MobaPrice(sku='DISPLAY-1', name=f'{base} - Hard OLED', price=0, our_base=1200),
        MobaPrice(sku='DISPLAY-2', name=f'{base} - Soft OLED', price=0, our_base=1600),
        MobaPrice(sku='DISPLAY-3', name=f'{base} - в рамке OR', price=0),
        MobaPrice(sku='DISPLAY-4', name='Дисплей в сборе для iPhone 12 mini (Черный) - Soft OLED', price=0),
    ])
    city, category = db.query(City).first(), db.query(Category).first()
    for sku, count in [('DISPLAY-1', 2), ('DISPLAY-2', 3), ('DISPLAY-3', 0)]:
        product = Product(sku=sku, name=base, slug=sku, category_id=category.id)
        db.add(product)
        db.flush()
        db.add(Stock(product_id=product.id, city_id=city.id, quantity=count))
    db.commit()
    html = client.get('/catalog').text
    assert html.count('data-quality-variants') == 1
    # Separately framed parts stay searchable; only the quality selector is filtered.
    # SQLite in the test environment lacks PostgreSQL's regex operator.
    from unittest.mock import patch
    from app.routers import catalog as catalog_router
    with patch.object(catalog_router, '_related_order', lambda _name: [MobaPrice.id]):
        detail = client.get('/catalog/DISPLAY-1').text
    assert 'aria-current="true"' in detail
    assert '/catalog/DISPLAY-2' in detail
    from bs4 import BeautifulSoup
    picker = BeautifulSoup(detail, 'html.parser').select_one('[aria-label="Варианты дисплея"]')
    assert picker is not None
    assert '/catalog/DISPLAY-3' not in str(picker)
    assert '/catalog/DISPLAY-4' not in str(picker)


def test_notes_visibility_and_failed_forms_do_not_change_stock_or_price(shop):
    client, _, db, order = shop
    assert client.post('/admin/orders/1/note', data={'note':'Позвонить клиенту'}, follow_redirects=False).status_code == 303
    assert db.get(Order, 1).manager_note == 'Позвонить клиенту'
    assert client.post('/admin/products/1/toggle', follow_redirects=False).status_code == 303
    assert db.get(Product, 1).is_active == 0
    assert client.get('/catalog/00123').status_code == 404
    client.post('/admin/products/1/toggle', follow_redirects=False)
    assert db.get(Product, 1).is_active == 1
    client.post('/admin/orders/1/status', data={'status':'bad'}, follow_redirects=False)
    assert db.get(Stock, 1).quantity == 5
    assert db.get(MobaPrice, 1).our_opt == 100
    assert order.total_amount == 200


def test_chat_validation_and_assignment(shop):
    from app.models.chat import ChatThread, ChatMessage
    client, _, db, _ = shop
    thread = ChatThread(name='Гость', phone='+70000000000')
    db.add(thread);db.commit()
    path = f'/admin/api/chats/{thread.id}/send'
    assert client.post(path,json=[]).status_code == 400
    assert client.post(path,json={'text':' '}).status_code == 400
    assert client.post(path,content='{',headers={'content-type':'application/json'}).status_code == 400
    def discard(coroutine): coroutine.close()
    with patch('app.services.telegram.fire', side_effect=discard):
        response=client.post(path,json={'text':'Здравствуйте! Уточните модель.'})
    assert response.json()['ok'] is True
    assert thread.assigned_to == 1
    assert db.query(ChatMessage).count() == 1
    assert client.get(f'/admin/chats/{thread.id}').status_code == 200
    assert client.get(f'/admin/api/chats/{thread.id}/messages').status_code == 200


def test_blank_price_fields_and_unknown_price_cards(shop):
    client, _, db, _ = shop
    p=Product(sku='no-price',name='Стекло без цены',slug='no-price',category_id=1)
    db.add(p);db.flush()
    db.add(MobaPrice(sku=p.sku,name=p.name,price=0,our_base=None,our_opt=None));db.commit()
    for query in ['min_price=&max_price=&sort=relevance',
                  'min_price=&max_price=&sort=price_asc',
                  'min_price=&max_price=&sort=price_desc',
                  'price_state=request&min_price=100&max_price=200',
                  'price_state=request&min_price=&max_price=']:
        response=client.get('/catalog?'+query)
        assert response.status_code==200, response.text
        assert 'Стекло без цены' in response.text
        assert 'Цена по запросу' in response.text
    response=client.get('/catalog?price_state=priced&min_price=&max_price=')
    assert response.status_code==200
    assert 'Стекло без цены' in response.text
    assert 'name="price_state"' not in response.text
    with patch('app.routers.catalog._related_order',return_value=[MobaPrice.id]):
        response=client.get('/catalog/no-price')
    assert response.status_code==200
    assert 'Узнать цену в чате' in response.text


def test_product_groups_use_category_tree_not_supplier_brand(shop):
    client, _, db, _ = shop
    protection=Category(name='Защита',slug='razdel-zashchita-i-pamyat', icon='glass')
    accessories=Category(name='Аксессуары',slug='razdel-aksessuary', icon='cable')
    db.add_all([protection,accessories]);db.flush()
    glass=Category(name='Стёкла',slug='glass',parent_id=protection.id)
    db.add(glass);db.flush()
    for sku,name,category in [('glass','Стекло без марки',glass),('cable','Кабель без марки',accessories)]:
        db.add(Product(sku=sku,name=name,slug=sku,category_id=category.id))
        db.add(MobaPrice(sku=sku,name=name,price=0))
    db.commit();catalog_tree.invalidate()
    response=client.get('/catalog?group=protection&min_price=&max_price=')
    assert response.status_code==200
    assert 'Стекло без марки' in response.text
    assert 'Кабель без марки' not in response.text
    assert 'Бренд в названии' not in response.text
    response=client.get('/catalog?group=accessories&cat=glass')
    assert response.status_code==200
    assert 'Кабель без марки' in response.text
    assert 'Стекло без марки' not in response.text
    response=client.get('/catalog?group=&min_price=&max_price=')
    assert 'Кабель без марки' in response.text and 'Стекло без марки' in response.text


def test_price_range_keeps_request_only_goods_and_old_price_switch_is_ignored(shop):
    client, _, db, _ = shop
    p=Product(sku='request-price',name='Товар с уточнением цены',slug='request-price',category_id=1)
    db.add(p);db.add(MobaPrice(sku=p.sku,name=p.name,price=0));db.commit()
    for suffix in ['','&price_state=priced','&price_state=request']:
        response=client.get('/catalog?min_price=500&max_price=900'+suffix)
        assert response.status_code==200
        assert p.name in response.text
        assert 'Цена по запросу' in response.text
        assert 'Remax стекло' not in response.text


def test_category_display_aliases_keep_ids_counts_and_old_links(shop):
    import asyncio
    client, _, db, _ = shop
    root=Category(name='Запчасти',slug='phone-parts',icon='parts')
    db.add(root);db.flush()
    cats=[Category(name=name,slug=slug,parent_id=root.id) for name,slug in [
        ('Винт','screw'),('Винты','screws'),('Беспроводное','wireless'),('Беспроводные','wireless-plural')]]
    db.add_all(cats);db.flush()
    for i,cat in enumerate(cats):
        sku='category-'+str(i)
        db.add(Product(sku=sku,name='Деталь '+str(i),slug=sku,category_id=cat.id))
        db.add(MobaPrice(sku=sku,name='Деталь '+str(i),price=0))
    db.commit();catalog_tree.invalidate()
    tree=asyncio.run(catalog_tree.get_tree(Adapter(db)))
    screws=tree.by_slug['screws']
    assert tree.by_slug['screw'] is screws
    assert tree.by_id[cats[0].id] is screws
    assert screws.count==2
    assert set(tree.descendant_ids(screws))=={cats[0].id,cats[1].id}
    assert tree.by_id[root.id].count==4
    assert [n.name for n in tree.by_id[root.id].children].count('Винты')==1
    assert tree.by_slug['wireless'].name=='Беспроводные зарядные устройства'
    assert tree.by_slug['wireless-plural'].name=='Беспроводные наушники'
    for slug in ['screw','screws']:
        response=client.get('/catalog?cat='+slug)
        assert response.status_code==200
        assert 'Деталь 0' in response.text and 'Деталь 1' in response.text
        assert 'Деталь 2' not in response.text
    assert db.get(Category,cats[0].id).name=='Винт'


def test_users_sort_by_columns_without_changing_roles(shop, monkeypatch):
    from bs4 import BeautifulSoup
    from app.config import settings
    client, _, db, _ = shop
    db.add_all([User(username='zz-user',password_hash='test-only',full_name='Анна',phone='222',role=UserRole.RETAIL),
                User(username='aa-user',password_hash='test-only',full_name='Яна',phone='111',role=UserRole.WHOLESALE,
                     price_type='super_wholesale')]);db.commit()
    def ids(query):
        response=client.get('/admin/users?'+query)
        assert response.status_code==200
        soup=BeautifulSoup(response.text,'html.parser')
        return [int(row.select_one('td').get_text(strip=True).lstrip('#')) for row in soup.select('tbody tr')]
    assert ids('sort=id&direction=desc')==[3,2,1]
    assert ids('sort=phone&direction=asc')==[3,2,1]
    assert ids('sort=name&direction=asc&q=user')==[2,3]
    assert ids('sort=name&direction=desc&q=user')==[3,2]
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', 3)
    assert ids('sort=tariff&direction=desc')==[3,1,2]
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', None)
    assert ids('sort=tariff&direction=desc')==[1,2,3]
    assert ids('sort=role&direction=asc')[0]==1
    assert ids('sort=bad&direction=bad')==[1,2,3]
    assert db.get(User,2).role==UserRole.RETAIL
    assert db.get(User,3).role==UserRole.WHOLESALE


def test_payment_invoice_requires_verified_bank_settings(shop, monkeypatch):
    from app.config import settings

    client, _, _, _ = shop
    path = '/admin/orders/1/payment-invoice'
    assert client.get(path).status_code == 409
    values = dict(INVOICE_BANK_NAME='Тестовый банк', INVOICE_BANK_BIK='012345678',
                  INVOICE_BANK_ACCOUNT='1' * 20, INVOICE_BANK_CORR_ACCOUNT='2' * 20,
                  INVOICE_TAX_LABEL='Налоговый режим теста')
    for key, value in values.items():
        monkeypatch.setattr(settings, key, value)
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert 'Счёт на оплату' in response.text
    assert all(value in response.text for value in values.values())
    assert 'Remax стекло' in response.text


def test_manager_superopt_order_checks_quote_and_is_idempotent(shop, monkeypatch):
    import re
    from decimal import Decimal
    from app.models import Order
    from app.config import settings

    client, _, db, _ = shop
    buyer = User(username='managed-super', password_hash='test-only', role=UserRole.WHOLESALE,
                 price_type='super_wholesale')
    db.add(buyer)
    db.query(MobaPrice).filter_by(sku='00123').one().our_super_opt = Decimal('90')
    db.query(MobaPrice).filter_by(sku='00123').one().price_source = 'manual'
    db.commit()
    monkeypatch.setattr(settings, 'SUPER_OPT_OWNER_USER_ID', buyer.id)
    page = client.get(f'/admin/orders/new?user={buyer.id}')
    assert page.status_code == 200 and 'СУПЕРОПТ' in page.text
    token = re.search('name="checkout_token" value="([^"]+)"', page.text)[1]
    before = db.get(Stock, 1).quantity
    data = dict(user_id=str(buyer.id), customer_name='Тестовый покупатель', customer_phone='89990000000',
                city_id='1', sku='00123', qty='2', checkout_token=token, quoted_price='100')
    stale = client.post('/admin/orders/new', data=data, follow_redirects=False)
    assert stale.status_code == 303 and 'error=' in stale.headers['location']
    data['quoted_price'] = '90'
    first = client.post('/admin/orders/new', data=data, follow_redirects=False)
    retry = client.post('/admin/orders/new', data=data, follow_redirects=False)
    assert first.headers['location'].split('?')[0] == retry.headers['location'].split('?')[0]
    order = db.query(Order).filter_by(checkout_token=token).one()
    assert order.user_id == buyer.id and order.total_amount == 180
    assert db.get(Stock, 1).quantity == before - 2


def test_employee_guide_starts_with_onec_and_explains_recovery(shop):
    client, _, _, _ = shop
    response = client.get('/admin/guide')
    assert response.status_code == 200
    body = response.text
    assert body.index('id="onec"') < body.index('id="help"') < body.index('id="tools"')
    for step in ('Приобретение товаров и услуг', 'REMAX', 'Установка цен номенклатуры',
                 'Реализацию товаров и услуг', 'Требуется сверка', 'перед повторной отправкой'):
        assert step in body


def test_display_quality_uses_verified_shop_label_and_orders_tiers(monkeypatch):
    from app.services import catalog_variants

    base = 'Дисплей в сборе с тачскрином для iPhone 12/12 Pro (Черный)'
    monkeypatch.setattr(catalog_variants, '_display_aliases', lambda: {
        'incell': {'sku': 'incell', 'name': base, 'quality': 'in-cell HD'},
        'original': {'sku': 'original', 'name': base + ' - OR', 'quality': 'only change glass'},
        'changed': {'sku': 'changed', 'name': base.replace('12/12 Pro', '12 Mini'), 'quality': 'Soft OLED'},
    })
    names = {
        'incell': base,
        'hard': base + ' - Hard Oled (GX)',
        'soft': base + ' - Soft OLED',
        'parts': base + ' - Hard OLED (качество Партс)',
        'premium': base + ' - in-cell FHD (Премиум)',
        'original': base + ' - OR',
        'changed': base,
    }
    rows = catalog_variants.variants([MobaPrice(sku=sku, name=name) for sku, name in names.items()])
    # InCell is a panel technology, not a Premium tier. PARTS is a
    # commercial qualifier of Hard OLED rather than a superior panel type.
    assert [row['grade'] for row in rows] == [
        'OR', 'Soft OLED', 'Hard OLED', 'Hard OLED',
        'InCell', 'InCell', 'Другие варианты'
    ]
    assert rows[0]['detail'] == 'Стекло заменено'
    assert rows[2]['label'] == 'GX Hard OLED'
    assert rows[3]['label'] == 'ПАРТС Hard OLED'
    assert rows[3]['grade'] == 'Hard OLED'
    assert rows[-1]['label'] == 'Тип дисплея уточняется'


def test_display_variant_picker_is_flat_descriptive_and_price_specific(shop):
    """MLService-style chooser: no tier accordions or article-only variant titles."""
    from bs4 import BeautifulSoup
    client, _, db, _ = shop
    base = 'Дисплей в сборе с тачскрином для iPhone 12/12 Pro (Черный)'
    variants = [
        ('or-screen', base + ' - OR (заменили Стекло)', 4800, 0),
        ('or-screen-2', base + ' - OR (заменили Тач + Стекло)', 5200, 1),
        ('or-screen-3', base + ' - OR (заменили Стекло)', 5500, 2),
        ('gx-hard', base + ' - Hard OLED (GX)', 3200, 3),
        ('zy-incell', base + ' - in-cell FHD (ZY)', 1400, 7),
        ('prem-incell', base + ' - in-cell FHD (Премиум)', 1600, 5),
    ]
    city, cat = db.query(City).first(), db.query(Category).first()
    for sku, name, price, count in variants:
        product = Product(sku=sku, name=name, slug=sku, category_id=cat.id)
        db.add(product)
        db.flush()
        db.add(MobaPrice(sku=sku, name=name, price=price,
                         our_base=price, our_opt=price))
        db.add(Stock(product_id=product.id, city_id=city.id, quantity=count))
    db.commit()

    # The generic product details view uses PostgreSQL regex for related
    # ordering. Mock only related suggestions, not the variant logic.
    from app.routers import catalog as catalog_router
    from unittest.mock import patch
    with patch.object(catalog_router, '_related_order', lambda _name: [MobaPrice.id]):
        response = client.get('/catalog/zy-incell')
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, 'html.parser')
    picker = soup.select_one('[aria-label="Варианты дисплея"]')
    assert picker is not None
    chips = picker.select('a[href^="/catalog/"]')
    # Only the two stocked OR parts remain; no ghost third option.
    assert len(chips) == 5
    group = picker.select_one('details')
    assert group is not None
    assert [link.get('href') for link in group.select('a[href^="/catalog/"]')] == [
        '/catalog/or-screen-2', '/catalog/or-screen-3'
    ]
    links = [a.get('href') for a in chips]
    assert '/catalog/or-screen' not in links
    labels = [a.select_one('span.font-semibold').get_text(' ', strip=True) for a in chips]
    assert labels == ['Вариант 1', 'Вариант 2', 'GX Hard OLED', 'InCell FHD', 'ZY InCell FHD']
    assert len(soup.select('[aria-label="Варианты дисплея"]')) == 1
    assert 'Премиум' not in picker.get_text(' ', strip=True)
    assert picker.select_one('a[aria-current="true"]').get('href') == '/catalog/zy-incell'
    assert '1' in picker.get_text(' ', strip=True)



def test_only_one_available_display_hides_picker_and_nonstocked_is_not_for_sale(shop):
    from bs4 import BeautifulSoup
    from unittest.mock import patch
    from app.routers import catalog as catalog_router

    client, _, db, _ = shop
    base = 'Дисплей в сборе с тачскрином для Tecno Pova 7 Neo (Черный)'
    city, category = db.query(City).first(), db.query(Category).first()
    for sku, suffix, qty in [
        ('sold-pova', ' - OR', 2),
        ('old-pova', ' - OR (заменили Стекло)', 0),
    ]:
        product = Product(sku=sku, name=base+suffix, slug=sku,
                          category_id=category.id)
        db.add(product)
        db.flush()
        db.add(MobaPrice(sku=sku, name=base+suffix, price=770,
                         our_base=930, our_opt=770))
        db.add(Stock(product_id=product.id, city_id=city.id, quantity=qty))
    db.commit()

    with patch.object(catalog_router, '_related_order', lambda _name: [MobaPrice.id]):
        available = client.get('/catalog/sold-pova')
        unavailable = client.get('/catalog/old-pova')

    assert available.status_code == unavailable.status_code == 200
    a = BeautifulSoup(available.text, 'html.parser')
    b = BeautifulSoup(unavailable.text, 'html.parser')
    assert a.select_one('[aria-label="Варианты дисплея"]') is None
    assert b.select_one('[aria-label="Варианты дисплея"]') is None
    assert 'Доступные варианты дисплея' not in a.get_text(' ',strip=True)
    assert '/catalog/sold-pova' in [link.get('href') for link in b.select('a[href]')]
    assert 'В наличии другой вариант' in b.get_text(' ',strip=True)
    assert b.select_one('form#buy-form') is None
    assert 'Нет в наличии' in b.get_text(' ',strip=True)
    assert a.select_one('form#buy-form') is not None


def test_appearance_setting_is_separate_from_prices_and_inventory(shop):
    from app.models.config import SystemConfig
    from app.services import seasonal
    client, identity, db, _ = shop
    def commercial_snapshot():
        return ([tuple(getattr(p,k) for k in ('sku','name','our_base','our_opt','our_super_opt')) for p in db.query(MobaPrice)],
                [tuple(getattr(p,k) for k in ('sku','name','barcode','onec_id','prices_locked')) for p in db.query(Product)],
                [(s.product_id,s.city_id,s.quantity) for s in db.query(Stock)])
    before=commercial_snapshot()
    client.get('/admin/settings')
    token=identity['sessions'][identity['user'].id]['appearance_csrf']
    assert client.post('/admin/settings/appearance',data={'csrf':'invalid'}).status_code==403
    with patch('app.routers.admin.recalculate_all',side_effect=AssertionError('Appearance must not recalculate prices')):
        response=client.post('/admin/settings/appearance',data={'csrf':token})
        assert response.status_code==200
        assert db.get(SystemConfig,seasonal.KEY).value=='0'
        response=client.post('/admin/settings/appearance',data={'csrf':token,'holiday_enabled':'1'})
        assert response.status_code==200
        assert db.get(SystemConfig,seasonal.KEY).value=='1'
    assert commercial_snapshot()==before
    seasonal.invalidate()
