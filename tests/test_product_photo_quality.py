import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from PIL import Image

from app.services import product_photos


def test_verified_original_is_used_only_for_the_identical_current_image(tmp_path, monkeypatch):
    folder = tmp_path / 'media/products'
    folder.mkdir(parents=True)
    current = folder / ('a' * 16 + '.jpg')
    current.write_bytes(b'previous-photo')
    original = folder / 'Фото детали 001.jpg'
    original.write_bytes(b'higher-resolution-original')
    row = {'source_url': '/media/products/' + current.name, 'original_name': original.name,
           'previous_sha256': hashlib.sha256(current.read_bytes()).hexdigest(),
           'sha256': hashlib.sha256(original.read_bytes()).hexdigest()}
    verified = product_photos._verified_originals(tmp_path, [row])
    expected = '/media/products/' + quote(original.name, safe='')
    assert verified == {row['source_url']: expected}
    monkeypatch.setattr(product_photos, 'quality_originals', lambda: verified)
    monkeypatch.setattr(product_photos, 'quality_rows', lambda: [dict(row, width=2400)])
    product_photos.photo_srcset.cache_clear()
    assert product_photos.photo_srcset(expected) == f"{row['source_url']} 900w, {expected} 2400w"
    assert product_photos.photo_srcset('/media/product-images/manual.jpg') == ''
    assert product_photos.product_photo(SimpleNamespace(sku='23102', image=row['source_url'])) == expected
    # A manager's upload is always the chosen photograph, even for a known SKU.
    assert product_photos.product_photo(SimpleNamespace(sku='23102', image='/media/product-images/manual.jpg')) == '/media/product-images/manual.jpg'
    current.write_bytes(b'updated-by-manager')
    assert product_photos._verified_originals(tmp_path, [row]) == {}
    current.write_bytes(b'previous-photo')
    original.unlink()
    assert product_photos._verified_originals(tmp_path, [row]) == {}


def test_invalid_or_remote_original_paths_are_never_substituted(tmp_path):
    for source in ('https://other.example/a.jpg', '/media/product-images/' + 'a'*64 + '.jpg',
                   '/media/products/../secret.jpg', '//other.example/a.jpg'):
        assert product_photos._verified_originals(tmp_path, [{'source_url': source, 'original_name': 'photo.jpg'}]) == {}
    for name in ('../outside.jpg', 'sub/photo.jpg', r'sub\photo.jpg', 'C:photo.jpg', 'private.env', '.', '..', ''):
        assert product_photos._verified_originals(tmp_path, [{'source_url': '/media/products/'+'a'*16+'.jpg',
                                                             'original_name': name}]) == {}


def test_every_quality_binding_has_an_unchanged_higher_resolution_original():
    rows = json.loads(product_photos.QUALITY_MANIFEST.read_text(encoding='utf-8'))
    assert len(rows) == 271
    assert len({row['source_url'] for row in rows}) == len(rows)
    for row in rows:
        path = product_photos.ROOT / 'media/products' / row['original_name']
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row['sha256']
        assert len(row['previous_sha256']) == 64
        with Image.open(path) as im:
            assert im.size == (row['width'], row['height'])
            assert max(im.size) > 900


def test_all_breaking_photos_are_exact_articles_with_real_high_resolution_sources():
    rows = json.loads((product_photos.ROOT / 'deploy/catalog_photos.json').read_text(encoding='utf-8'))
    breaking = {sku: row for sku, row in rows.items() if 'breaking' in row['name'].lower()}
    assert len(breaking) == 71
    for sku, row in breaking.items():
        assert row['manufacturer_article'] == sku
        assert row['kind'] == 'manufacturer-product-photo'
        assert row['source'].startswith('https://breaking-group.ru/catalog/')
        assert row['source_image'].startswith('https://breaking-group.ru/upload/iblock/')
        path = product_photos.ROOT / 'app' / row['image'].lstrip('/')
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row['sha256']
        with Image.open(path) as im:
            assert im.size == (row['width'], row['height'])
            assert min(im.size) >= 1000
