"""Real Jinja/CSS/JS layout, measured by CI's preinstalled, isolated Chrome.

Manual/live browser verification uses CUA. This project regression runs only on
CI; it has no shop server, user profile, 1C connection or production data.
"""
import json
import mimetypes
import os
from pathlib import Path
import shutil
import subprocess
import threading
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bs4 import BeautifulSoup
import pytest
from test_admin_ui_smoke import shop  # existing expendable SQLite fixture
from app.models import MobaPrice, Product, Stock

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def detail_pages(shop):
    client, _, db, _ = shop
    product=db.query(Product).one()
    listing=db.query(MobaPrice).one()
    stock=db.query(Stock).one()
    related=Product(sku='00124',name='Аккумулятор для проверки соседней карточки',slug='related-layout',category_id=product.category_id)
    db.add(related);db.flush()
    db.add(MobaPrice(sku=related.sku,name=related.name,price=100,our_base=120,our_opt=100))
    db.add(Stock(product_id=related.id,city_id=stock.city_id,quantity=2));db.commit()
    pages={}
    for name in ('absent','one','several','long-preorder','unavailable','damaged'):
        listing.image=None if name in ('absent','long-preorder') else '/media/fixture.jpg'
        if name=='unavailable': listing.image='/media/not-found.jpg'
        if name=='damaged': listing.image='/media/damaged.jpg'
        product.photo_sets={'legacy':'/media/fixture.jpg','manual':['fixture-2.jpg']} if name=='several' else None
        product.name=listing.name=('Аккумулятор для Apple iPhone 14 Pro — ПРЕМ, с привязкой iOS 26, '
                                  'совместимость и подробное длинное наименование без обрезания' if name=='long-preorder' else 'Запчасть для проверки вёрстки')
        stock.quantity=0 if name=='long-preorder' else 5
        listing.sp_delivery='3–4 дня' if name=='long-preorder' else None
        db.commit()
        # Related-model ranking uses PostgreSQL regex syntax; it is unrelated to geometry.
        with patch('app.routers.catalog._related_order',return_value=[MobaPrice.id]):
            response=client.get('/catalog/'+product.sku)
        assert response.status_code==200
        soup=BeautifulSoup(response.text,'html.parser')
        # Do not let the isolated regression contact analytics or other sites.
        for tag in soup.select('script[src^="http"], link[href^="http"]'):tag.decompose()
        pages[name]=str(soup)
    legacy=BeautifulSoup(pages['absent'],'html.parser')
    heading=legacy.select_one('.product-heading')
    identity=str(heading.select_one('.product-identity'))
    # Recreate the reported defect; the geometry test must catch this example.
    heading.replace_with(BeautifulSoup('<div class="flex items-start gap-4"><span class="product-placeholder shrink-0">Фото отсутствует</span>'+identity+'</div>','html.parser').div)
    pages['legacy']=str(legacy)
    return pages


def test_photo_states_keep_identical_product_columns(detail_pages):
    shapes=[]
    for name,html in detail_pages.items():
        if name=='legacy':continue
        soup=BeautifulSoup(html,'html.parser')
        layout=soup.select_one('.product-layout')
        shapes.append([tag.name for tag in layout.find_all(recursive=False)])
        assert soup.select_one('.product-heading [data-photo-fallback]') is None
        assert soup.select_one('.product-heading .product-placeholder') is None
        assert soup.select_one('.product-main>[data-product-gallery]') is not None
        assert soup.select_one('[data-photo-fallback]').get_text(strip=True)=='Фото отсутствует'
        assert soup.select_one('.product-buy .purchase-panel') is not None
    assert all(shape==['div','aside'] for shape in shapes)


def test_real_browser_detects_collapsed_columns_and_overlap(detail_pages,tmp_path):
    if not os.environ.get('CI'):
        pytest.skip('Browser regression runs on CI; live/local UI verification uses CUA')
    chrome=shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
    assert chrome, 'CI must provide Chrome for the product layout regression'
    photograph=next((ROOT/'app/static/images').rglob('*.jpg')).read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            path=self.path.split('?')[0]
            if path=='/suite':body=(ROOT/'tests/browser/product-detail-regression.html').read_bytes();kind='text/html'
            elif path.startswith('/case/') and path[6:] in detail_pages:body=detail_pages[path[6:]].encode();kind='text/html'
            elif path in ('/media/fixture.jpg','/media/product-images/fixture-2.jpg'):body=photograph;kind='image/jpeg'
            elif path=='/media/damaged.jpg':body=b'not an image';kind='image/jpeg'
            elif path.startswith('/static/'):
                file=(ROOT/'app'/path.lstrip('/')).resolve()
                if not file.is_relative_to(ROOT/'app/static') or not file.is_file():self.send_error(404);return
                body=file.read_bytes();kind=mimetypes.guess_type(str(file))[0] or 'application/octet-stream'
            else:self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        run=subprocess.run([chrome,'--headless','--disable-background-networking','--no-first-run',
            '--no-default-browser-check','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
            '--user-data-dir='+str(tmp_path/'chrome-profile'),'--dump-dom','--virtual-time-budget=15000',
            'http://127.0.0.1:'+str(server.server_port)+'/suite'],capture_output=True,text=True,timeout=60)
        assert run.returncode==0,run.stderr[-2000:]
        output=BeautifulSoup(run.stdout,'html.parser').select_one('#result')
        assert output and output.get_text()!='RUNNING','Browser did not finish: '+run.stderr[-1000:]
        report=json.loads(output.get_text())
        assert report['checks']==96,report
        assert report['legacyDetected'], 'Regression did not recognize the original width:0 defect'
        assert not report['errors'],report
    finally:
        server.shutdown();server.server_close();worker.join(timeout=3)
