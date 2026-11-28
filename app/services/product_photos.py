"""Photo fallbacks for items matched by supplier article."""
from pathlib import Path
from functools import lru_cache
from hashlib import sha256
import json
import re
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
BREAKING_PHOTOS = ROOT / 'app' / 'static' / 'images' / 'breaking'
QUALITY_MANIFEST = ROOT / 'deploy' / 'catalog_photo_quality.json'
STUDIO_MANIFEST = ROOT / 'deploy' / 'service_original_photos.json'
STUDIO_PREFIX = '/static/images/service-original/studio-20261126/'


def _verified_originals(root, rows):
    """Only substitute byte-verified originals of the exact current photograph."""
    result = {}
    for row in rows:
        source = row.get('source_url', '')
        name = row.get('original_name', '')
        if not re.fullmatch(r'/media/products/[a-f0-9]{16}\.jpg', source):
            continue
        if (not name or any(char in name for char in ('/', '\\', ':'))
                or Path(name).suffix.lower() not in ('.jpg', '.jpeg', '.png', '.webp')):
            continue
        current = root / source.lstrip('/')
        original = root / 'media' / 'products' / name
        try:
            if (sha256(current.read_bytes()).hexdigest() == row.get('previous_sha256')
                    and sha256(original.read_bytes()).hexdigest() == row.get('sha256')):
                result[source] = '/media/products/' + quote(name, safe='')
        except OSError:
            continue
    return result


@lru_cache(maxsize=1)
def quality_rows():
    return json.loads(QUALITY_MANIFEST.read_text(encoding='utf-8')) if QUALITY_MANIFEST.is_file() else []


@lru_cache(maxsize=1)
def quality_originals():
    """Load proven high-resolution sources once; never overwrite manual images."""
    return _verified_originals(ROOT, quality_rows())


def quality_photo_url(image):
    return quality_originals().get(image, image) if image else image


@lru_cache(maxsize=2048)
def photo_srcset(image):
    """Use the existing 900px file in small cards and the original for large views."""
    verified = quality_originals()
    for row in quality_rows():
        source = row['source_url']
        original = verified.get(source)
        if original and image in (source, original):
            return f"{source} 900w, {original} {row['width']}w"
    return ''


@lru_cache(maxsize=1)
def reviewed_photos():
    """Only explicitly reviewed SKU bindings, with existing local image files.

    This independent display layer never writes prices, inventory or 1C data.
    Keep review provenance in the manifest; do not infer images from similar names.
    """
    path = Path(__file__).resolve().parents[2] / 'deploy' / 'catalog_photos.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    root = Path(__file__).resolve().parents[1] / 'static' / 'images' / 'catalog'
    result = {}
    for sku, row in data.items():
        url = row.get('image', '')
        if re.fullmatch(r'/static/images/catalog/(?:[a-f0-9]{24}|[0-9]{13})\.(jpg|jpeg|png|webp)', url) and (root / url.rsplit('/', 1)[-1]).is_file():
            result[sku] = url
    return result


@lru_cache(maxsize=1)
def studio_photos():
    """Reviewed SP retouches bound to an exact SKU and its previous supplier image."""
    rows = json.loads(STUDIO_MANIFEST.read_text(encoding='utf-8')) if STUDIO_MANIFEST.is_file() else {}
    result = {}
    for sku, row in rows.items():
        image = row.get('image', '')
        source = row.get('source_image', '')
        if (re.fullmatch(re.escape(STUDIO_PREFIX) + r'[0-9]{13}\.webp', image)
                and source == '/static/images/service-original/' + image.rsplit('/', 1)[-1]
                and (ROOT / 'app' / image.lstrip('/')).is_file()):
            result[sku] = row
    return result


def product_photo(product):
    """Use a reviewed SP retouch, retaining any later manager replacement."""
    image = getattr(product, 'image', None)
    sku = str(getattr(product, 'sku', '') or '')
    studio = studio_photos().get(sku)
    if (studio and getattr(product, 'sp_image', None) == studio['source_image']
            and (not image or image == studio.get('previous_image'))):
        return studio['image']
    if image:
        return quality_photo_url(image)
    if sku in reviewed_photos():
        return reviewed_photos()[sku]
    if sku.isascii() and sku.isdigit() and (BREAKING_PHOTOS / f'{sku}.jpg').is_file():
        return f'/static/images/breaking/{sku}.jpg'
    return getattr(product, "sp_image", None)
