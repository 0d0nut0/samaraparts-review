"""Validate image bytes and stage CommerceML photos before publishing."""
import hashlib
import io
import logging
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps
from sqlalchemy import select

from app.config import settings
from app.models import MobaPrice

LOG = logging.getLogger(__name__)
MAX_BYTES = 8 * 1024 * 1024
MAX_PHOTOS = 12
PHOTO_KEY = re.compile(r'[a-f0-9]{64}\.jpg')
MEDIA_ROOT = Path(__file__).resolve().parents[2] / 'media' / 'product-images'


def pending_root():
    return Path(settings.ONEC_UPLOAD_DIR).resolve() / 'photo-preview'


def image_key(data, folder):
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError('Файл изображения должен быть до 8 МБ')
    try:
        with Image.open(io.BytesIO(data)) as original:
            if original.format not in ('JPEG', 'PNG', 'WEBP') or getattr(original, 'is_animated', False):
                raise ValueError('Поддерживаются статичные JPEG, PNG и WebP')
            if max(original.size) > 6000 or original.width * original.height > 24_000_000:
                raise ValueError('Слишком большое разрешение изображения')
            image = ImageOps.exif_transpose(original).convert('RGBA')
            image.thumbnail((1600, 1600))
            rgb = Image.new('RGB', image.size, 'white')
            rgb.paste(image, mask=image.getchannel('A'))
            encoded = io.BytesIO()
            rgb.save(encoded, 'JPEG', quality=87)
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError('Не удалось прочитать изображение') from exc
    payload = encoded.getvalue()
    key = hashlib.sha256(payload).hexdigest() + '.jpg'
    store(folder, key, payload)
    return key


def store(folder, key, payload):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / key
    if target.is_file():
        return
    path = None
    try:
        with NamedTemporaryFile(dir=folder, delete=False) as tmp:
            path = Path(tmp.name)
            tmp.write(payload)
            tmp.flush()
        # Windows cannot rename a NamedTemporaryFile while its handle is open.
        # Keep the same-directory atomic replace, but close before publishing.
        path.replace(target)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def stage_onec(product, references, upload_dir):
    if len(references) > MAX_PHOTOS:
        raise ValueError('В выгрузке больше 12 фотографий товара')
    keys = []
    for ref in references:
        ref = ref.replace('\\', '/')
        path = (upload_dir / ref).resolve()
        if ':' in ref or ref.startswith('/') or '..' in Path(ref).parts or not path.is_relative_to(upload_dir):
            raise ValueError('Недопустимый путь изображения в выгрузке')
        with path.open('rb') as file:
            key = image_key(file.read(MAX_BYTES + 1), pending_root())
        if key not in keys:
            keys.append(key)
    sets = dict(product.photo_sets or {})
    if keys and keys == sets.get('onec') and sets.get('pending'):
        sets.pop('pending')
        product.photo_sets = sets
        return False
    if keys and keys != sets.get('pending') and keys != sets.get('onec'):
        product.photo_sets = {**sets, 'pending': keys}
        LOG.info('1C photos staged product=%s count=%s', product.id, len(keys))
        return True
    return False


async def publish(db, product, *, expected=None, manual=None, main=False):
    sets = dict(product.photo_sets or {})
    if manual is not None:
        current = sets.get('manual', [])
        if manual not in current and len(current) >= MAX_PHOTOS:
            raise ValueError('У товара уже 12 фотографий с сайта')
        keys = [k for k in current if k != manual]
        sets['manual'] = [manual, *keys] if main else [*keys, manual]
    else:
        pending = sets.get('pending', [])
        if not pending or expected != ','.join(pending):
            raise ValueError('Состав фотографий изменился. Откройте новый предпросмотр')
        for key in pending:
            payload = (pending_root() / key).read_bytes()
            if hashlib.sha256(payload).hexdigest() + '.jpg' != key:
                raise ValueError('Копия фотографии повреждена')
            store(MEDIA_ROOT, key, payload)
        sets['onec'] = sets.pop('pending')

    mp = (await db.execute(select(MobaPrice).where(MobaPrice.sku == product.sku).with_for_update())).scalar_one_or_none()
    old = product.image_url or (mp.image if mp else None)
    if old and not old.startswith('/media/product-images/'):
        sets.setdefault('legacy', old)
    product.photo_sets = sets
    gallery = gallery_urls(product)
    if gallery:
        product.image_url = gallery[0]
        if mp:
            mp.image = gallery[0]



def gallery_urls(product):
    sets = getattr(product, 'photo_sets', None) or {}
    manual = [f'/media/product-images/{key}' for key in sets.get('manual', [])]
    imported = [f'/media/product-images/{key}' for key in sets.get('onec', [])]
    legacy = [sets['legacy']] if sets.get('legacy') else []
    return list(dict.fromkeys(manual + legacy + imported))
