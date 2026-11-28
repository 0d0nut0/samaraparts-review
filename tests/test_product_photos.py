from types import SimpleNamespace

from app.services.product_photos import product_photo


def test_known_sku_has_supplier_photo():
    from app.services.product_photos import reviewed_photos
    assert product_photo(SimpleNamespace(sku='23102', image=None)) == reviewed_photos()['23102']


def test_existing_photo_is_not_replaced():
    assert product_photo(SimpleNamespace(sku='23102', image='/media/existing.jpg')) == '/media/existing.jpg'


def test_unknown_and_unsafe_sku_do_not_get_photo():
    assert product_photo(SimpleNamespace(sku='not-found', image=None)) is None
    assert product_photo(SimpleNamespace(sku='../23102', image=None)) is None


def test_reviewed_photo_is_available_without_changing_database():
    from app.services.product_photos import reviewed_photos
    photos = reviewed_photos()
    assert photos
    for sku, image in photos.items():
        assert product_photo(SimpleNamespace(sku=sku, image=None)) == image
        assert product_photo(SimpleNamespace(sku=sku, image='/media/manager.jpg')) == '/media/manager.jpg'


def test_reviewed_files_match_recorded_hashes():
    import hashlib
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / 'deploy/catalog_photos.json').read_text(encoding='utf-8'))
    for sku, row in manifest.items():
        asset = root / 'app' / row['image'].lstrip('/')
        assert asset.is_file(), sku
        assert hashlib.sha256(asset.read_bytes()).hexdigest() == row['sha256']
        assert row['source'] and row['review']


def test_remax_bindings_require_real_product_photo_provenance():
    import json
    from pathlib import Path
    from urllib.parse import urlsplit
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / 'deploy/catalog_photos.json').read_text(encoding='utf-8'))
    remax = [row for row in manifest.values() if 'remax' in row['name'].lower()]
    assert remax
    for row in remax:
        assert row['kind'] in {'manufacturer-product-photo', 'verified-product-photo', 'retouched-product-photo', 'restored-product-photo'}
        if row['kind'] == 'retouched-product-photo':
            import re
            assert row['edit_tool'] == 'image_gen'
            assert row['phone_model_removed'] is True
            assert row['device'] is None and row['model'] == row['series']
            assert re.fullmatch(r'[a-f0-9]{64}', row['derived_from_sha256'])
            assert row['family'].startswith('remax-')
        if row['kind'] == 'restored-product-photo':
            import re
            assert row['edit_tool'] == 'image_gen'
            assert re.fullmatch(r'[a-f0-9]{64}', row['derived_from_sha256'])
        assert row['series'] in row['name']
        if row.get('device'):
            assert row['device'] in row['name']
        else:
            assert row['model'] == row['series']
        assert row['variant']
        assert urlsplit(row['source']).scheme == 'https'
        assert urlsplit(row['source_image']).scheme == 'https'
        assert urlsplit(row['source']).hostname
        assert urlsplit(row['source_image']).hostname


def test_remax_model_neutral_photos_cover_each_reviewed_series_separately():
    import json
    from pathlib import Path
    from collections import defaultdict
    from PIL import Image
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / 'deploy/catalog_photos.json').read_text(encoding='utf-8'))
    families = defaultdict(list)
    for sku, row in manifest.items():
        if row.get('kind') == 'retouched-product-photo':
            families[row['family']].append((sku, row))
    expected = {
        'remax-gl27-clear': 39, 'remax-gl27-privacy': 19,
        'remax-gl83': 15, 'remax-gl86': 10, 'remax-gl35': 2,
        'remax-yt01': 5, 'remax-wl03': 1,
    }
    assert {family: len(rows) for family, rows in families.items()} == expected
    family_images = []
    for family, rows in families.items():
        urls = {row['image'] for _, row in rows}
        assert len(urls) == 1, family
        image = urls.pop()
        family_images.append(image)
        with Image.open(root / 'app' / image.lstrip('/')) as photo:
            assert min(photo.size) >= 1024
        for sku, row in rows:
            assert 'remax' in row['name'].lower() and 'стекло' in row['name'].lower()
            assert product_photo(SimpleNamespace(sku=sku, image=None)) == image
            if row['series'] == 'GL-27':
                assert ('антишпион' in row['name'].lower()) == (family == 'remax-gl27-privacy')
    assert len(set(family_images)) == 7  # Clear, Privacy, AR and other series cannot share a wrong package.
