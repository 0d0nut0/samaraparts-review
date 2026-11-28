import hashlib
import json
from types import SimpleNamespace

from PIL import Image

from app.services import product_photos


def test_studio_image_requires_exact_sku_and_previous_supplier_image(monkeypatch):
    source = '/static/images/service-original/2000000064031.webp'
    photo = product_photos.STUDIO_PREFIX + '2000000064031.webp'
    monkeypatch.setattr(product_photos, 'studio_photos', lambda: {
        '00-00000315': {'source_image': source, 'previous_image': '/media/old.jpg', 'image': photo}
    })
    def item(**changes):
        return SimpleNamespace(**dict(sku='00-00000315', image=None, sp_image=source) | changes)
    assert product_photos.product_photo(item()) == photo
    assert product_photos.product_photo(item(image='/media/old.jpg')) == photo
    assert product_photos.product_photo(item(image='/media/later-manager-upload.jpg')) == '/media/later-manager-upload.jpg'
    assert product_photos.product_photo(item(sku='another-product')) == source
    assert product_photos.product_photo(item(sp_image='/static/images/service-original/other.webp')) == '/static/images/service-original/other.webp'


def test_studio_manifest_rejects_missing_files_and_mismatched_barcodes(tmp_path, monkeypatch):
    image = product_photos.STUDIO_PREFIX + '2000000064031.webp'
    source = '/static/images/service-original/2000000064031.webp'
    asset = tmp_path / 'app' / image.lstrip('/')
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b'photo')
    manifest = tmp_path / 'photos.json'
    manifest.write_text(json.dumps({
        'valid': {'image': image, 'source_image': source},
        'wrong-barcode': {'image': image, 'source_image': '/static/images/service-original/2000000051994.webp'},
        'remote': {'image': 'https://other.example/photo.webp', 'source_image': source},
        'missing': {'image': product_photos.STUDIO_PREFIX + '2000000051994.webp', 'source_image': '/static/images/service-original/2000000051994.webp'},
    }))
    monkeypatch.setattr(product_photos, 'STUDIO_MANIFEST', manifest)
    monkeypatch.setattr(product_photos, 'ROOT', tmp_path)
    product_photos.studio_photos.cache_clear()
    try:
        assert set(product_photos.studio_photos()) == {'valid'}
    finally:
        product_photos.studio_photos.cache_clear()


def test_all_reviewed_sp_photos_are_complete_and_match_their_recorded_hashes():
    rows = json.loads(product_photos.STUDIO_MANIFEST.read_text())
    assert len(rows) == 97
    assert len({row['barcode'] for row in rows.values()}) == len(rows)
    assert len(product_photos.studio_photos()) == len(rows)
    for sku, row in rows.items():
        path = product_photos.ROOT / 'app' / row['image'].lstrip('/')
        assert row['image'].endswith('/' + row['barcode'] + '.webp'), sku
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row['sha256'], sku
        with Image.open(path) as image:
            assert image.size == (1200, 1200), sku
        assert row['edit_tool'] == 'image_gen' and row['source'].startswith('https://sota78.ru/'), sku
