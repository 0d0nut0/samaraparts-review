"""Explicit XLSX evidence. Never match product names or trust formula caches."""
import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from uuid import UUID

from app.services.pricing import round_up_10

MAX_ROWS = 50000
MAX_BYTES = 15 * 1024 * 1024
HEADERS = [
    'SKU', 'Номенклатура', 'Свой штрихкод', 'GUID 1С', 'Активен',
    'Закупка, ₽', 'Источник закупки', 'Закупка подтверждена',
    'Moba наименование', 'Moba артикул', 'Moba URL', 'Moba зелёный ОПТ, ₽',
    'Moba вид цены', 'Moba проверено UTC', 'Moba подтверждено',
    'Минимум +10%, ₽', 'Наш ОПТ, ₽', 'Наш СУПЕРОПТ, ₽', 'Розница, ₽',
    'К публикации', 'Проверил', 'Комментарий', 'Проверка Excel',
]
LEGACY_HEADERS = list(HEADERS)
HEADERS += ['Режим цены', 'Ручной ОПТ, ₽', 'Наценка к закупке', 'СУПЕРОПТ / ОПТ', 'Розница / ОПТ']
KEYS = [
    'sku', 'name', 'barcode', 'onec_id', 'active', 'cost', 'cost_source', 'cost_confirmed',
    'moba_name', 'moba_sku', 'moba_url', 'moba_opt', 'moba_kind', 'moba_at',
    'moba_confirmed', 'floor', 'opt', 'super_opt', 'retail', 'selected', 'reviewer',
    'note', 'excel_status',
    'mode', 'manual_opt', 'cost_markup', 'super_factor', 'retail_factor',
]
MODE_HEADERS = list(HEADERS)
HEADERS += ['ID товара', 'Защита ручной цены', 'Источник цены', 'Обновлено UTC']
KEYS += ['product_id', 'price_locked', 'price_source', 'updated_at']
INFORMATIONAL = {'price_locked', 'price_source', 'updated_at'}
CALCULATED = {'floor', 'opt', 'super_opt', 'retail', 'excel_status'}
YES = 'ДА'
POLICY = {'super_factor': '0.90', 'retail_factor': '1.20'}
MODES = {'Moba': 'moba', 'Ручная': 'manual', 'По закупке': 'purchase'}
MODE_LABELS = {v: k for k, v in MODES.items()}


def guid(value):
    if not isinstance(value, str) or value != value.strip():
        raise ValueError('GUID 1С должен быть текстом без пробелов')
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        raise ValueError('Неверный GUID 1С') from None
    if not parsed.int or str(parsed) != value.lower():
        raise ValueError('Нужен полный ненулевой GUID 1С')
    return str(parsed)


def barcode(value):
    # Internal numeric barcodes are supported, GS1 lengths also require checksum.
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4,32}', value):
        raise ValueError('Свой штрихкод: текст из 4–32 цифр, с ведущими нулями')
    if len(value) in (8, 12, 13, 14):
        body = value[:-1]
        total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
        if (10 - total % 10) % 10 != int(value[-1]):
            raise ValueError('Неверная контрольная цифра штрихкода')
    return value


def money(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(label + ': нужно число, а не текст/формула')
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 < number <= 99999999 or number != number.quantize(Decimal('.01')):
            raise ValueError(label + ': положительное число до 99 999 999 с точностью до копеек')
    except InvalidOperation:
        raise ValueError(label + ': неверное число') from None
    return number


def ratios(super_factor, retail_factor):
    try:
        values = Decimal(str(super_factor)), Decimal(str(retail_factor))
    except InvalidOperation:
        raise ValueError('Коэффициенты должны быть числами') from None
    if any(not value.is_finite() for value in values) or values != (Decimal('.90'), Decimal('1.20')):
        raise ValueError('Обновите шаблон: коэффициенты СУПЕРОПТ и розницы зафиксированы')
    return values


def calculate(cost, moba_opt, super_factor='0.90', retail_factor='1.20', *, exact=False):
    cost = money(cost, 'Закупка') if cost is not None else None
    moba_opt = money(moba_opt, 'Исходный ОПТ')
    ratios(super_factor, retail_factor)
    floor = (cost * Decimal('1.10')).to_integral_value(rounding=ROUND_CEILING) if cost else None
    opt = moba_opt.to_integral_value(rounding=ROUND_CEILING)
    if moba_opt != opt:
        raise ValueError('Утверждённый ОПТ должен быть целым числом')
    prices = dict(floor=floor, opt=opt,
                  super_opt=round_up_10(max(opt * Decimal('.90'), cost * Decimal('1.15'))) if cost else None,
                  retail=round_up_10(opt * Decimal('1.20')))
    if max(v for v in prices.values() if v is not None) > 99999999:
        raise ValueError('Рассчитанный тариф превышает 99 999 999 ₽')
    return prices


def mode(row):
    return row.get('mode', 'Moba')


def calculate_row(row, params):
    selected_mode = mode(row)
    if selected_mode == 'Moba':
        anchor = money(row.get('moba_opt'), 'Moba ОПТ')
    elif selected_mode == 'Ручная':
        anchor = money(row.get('manual_opt'), 'Ручной ОПТ')
    elif selected_mode == 'По закупке':
        markup = row.get('cost_markup')
        if markup not in (None, '') and (not isinstance(markup, (int, float, Decimal)) or str(markup) not in ('0.22', '0.220')):
            raise ValueError('По закупке применяется только согласованная наценка 22%')
        anchor = round_up_10(money(row.get('cost'), 'Закупка') * Decimal('1.22'))
    else:
        raise ValueError('Выберите режим цены: Moba, Ручная или По закупке')
    prices = calculate(row.get('cost'), anchor, **row_params(row, params), exact=selected_mode == 'Ручная')
    # This value is filled from the product by validate(), never from the upload.
    # Keep it in the approved row so publication recomputes the same JSON batch.
    if row.get('preserved_super_opt') is not None:
        prices['super_opt'] = money(Decimal(str(row['preserved_super_opt'])), 'СуперОПТ')
    return prices


def row_params(row, defaults):
    values = {key: row.get(key) if row.get(key) not in (None, '') else defaults[key] for key in POLICY}
    ratios(**values)
    return POLICY.copy()


def read_xlsx(raw):
    """Bound compressed and expanded input; formulas allowed only in derived cells."""
    import openpyxl
    if len(raw) > MAX_BYTES:
        raise ValueError('XLSX больше 15 МБ')
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if len(infos) > 2000 or sum(i.file_size for i in infos) > 100 * 1024 * 1024:
                raise ValueError('Слишком большой распакованный XLSX')
            if any('vbaProject' in i.filename or i.filename.startswith('xl/externalLinks/') for i in infos):
                raise ValueError('Макросы и внешние связи запрещены')
            # Bound logical row/column indices as well as ZIP bytes. Some valid
            # exporters omit <dimension>; a crafted far-away cell must not make
            # read_only iteration generate billions of empty rows.
            from defusedxml.ElementTree import iterparse
            for info in infos:
                if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', info.filename):
                    with archive.open(info) as stream:
                        for _, element in iterparse(stream, events=('end',)):
                            if element.tag.endswith('}row') and int(element.get('r', '0')) > MAX_ROWS + 1:
                                raise ValueError('Слишком большой номер строки XLSX')
                            if element.tag.endswith('}c'):
                                ref = element.get('r', '')
                                match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]*)', ref)
                                from openpyxl.utils.cell import column_index_from_string
                                if not match or int(match[2]) > MAX_ROWS + 1 or column_index_from_string(match[1]) > len(HEADERS):
                                    raise ValueError('Ячейка за пределами шаблона XLSX')
                            element.clear()
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            if 'Каталог' not in wb.sheetnames or 'Параметры' not in wb.sheetnames:
                raise ValueError('Нужны листы Каталог и Параметры из шаблона')
            sheet = wb['Каталог']
            if sheet.max_row is None or sheet.max_column is None:
                sheet.calculate_dimension(force=True)
            if sheet.max_row > MAX_ROWS + 1 or sheet.max_column not in (len(HEADERS), len(MODE_HEADERS), len(LEGACY_HEADERS)):
                raise ValueError('Не более 50 000 строк; сохраните все столбцы шаблона')
            header = [c.value for c in next(sheet.iter_rows(max_row=1))]
            if header not in (HEADERS, MODE_HEADERS, LEGACY_HEADERS):
                raise ValueError('Заголовки изменены: используйте шаблон')
            params = wb['Параметры']
            if params['A2'].value != 'СУПЕРОПТ / ОПТ' or params['A3'].value != 'Розница / ОПТ':
                raise ValueError('Лист Параметры изменён')
            s, r = ratios(params['B2'].value, params['B3'].value)
            entries = []
            for line, cells in enumerate(sheet.iter_rows(min_row=2), 2):
                row = {k: c.value for k, c in zip(KEYS, cells)}
                row = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in row.items()}
                # Formula-only reserved rows are blank records, not products.
                if not any(row.get(k) not in (None, '') for k in KEYS if k not in CALCULATED):
                    continue
                if any(c.data_type == 'f' for k, c in zip(KEYS, cells) if k not in CALCULATED):
                    raise ValueError(f'Строка {line}: формула в исходных данных запрещена')
                for k in CALCULATED:
                    row.pop(k, None)
                if header == LEGACY_HEADERS:
                    row['mode'] = 'Moba'
                row['line'] = line
                entries.append(row)
            if not entries:
                raise ValueError('Каталог пуст')
            return entries, dict(super_factor=str(s), retail_factor=str(r))
        finally:
            wb.close()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('Невозможно прочитать XLSX из шаблона') from exc


def read_csv(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError('CSV больше 15 МБ')
    try:
        reader = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), delimiter=';', strict=True)
        if next(reader, None) != HEADERS:
            raise ValueError('Заголовки изменены: используйте CSV из центра цен')
        entries = []
        for line, values in enumerate(reader, 2):
            if line > MAX_ROWS + 1 or len(values) != len(KEYS):
                raise ValueError(f'Строка {line}: неверное число столбцов или превышен лимит строк')
            row = {'line': line}
            for key, value in zip(KEYS, values):
                if not value or key in CALCULATED or key in INFORMATIONAL:
                    continue
                if key in ('active', 'product_id'):
                    row[key] = int(value)
                elif key in ('cost', 'moba_opt', 'manual_opt', 'cost_markup', 'super_factor', 'retail_factor'):
                    row[key] = float(value.replace(',', '.'))
                else:
                    row[key] = value[1:] if value.startswith("'") and value[1:].lstrip().startswith(("'", '=', '+', '-', '@')) else value
            if len(row) > 1:
                entries.append(row)
        if not entries:
            raise ValueError('Каталог пуст')
        return entries, POLICY.copy()
    except (UnicodeError, csv.Error) as exc:
        raise ValueError('Нужен CSV в UTF-8 с разделителем ;') from exc


def csv_bytes(records):
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=';')
    writer.writerow(HEADERS)
    for record in records:
        values = []
        for key in KEYS:
            value = record.get(key)
            if isinstance(value, str) and (value.startswith(('\t', '\n', '\r')) or value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith("'")):
                value = "'" + value
            values.append(value)
        writer.writerow(values)
    return output.getvalue().encode('utf-8-sig')


def _text(value, label, max_length=500):
    if not isinstance(value, str) or not value.strip() or len(value) > max_length or value != value.strip():
        raise ValueError(label + ': нужен непустой текст без крайних пробелов')
    if any(ord(c) < 32 for c in value):
        raise ValueError(label + ': недопустимые управляющие символы')
    return value


def validate(entries, products, params, *, now=None, max_age_hours=48, allow_live_cost=False):
    """Validate ALL identifiers, calculate only explicitly selected evidence rows."""
    from urllib.parse import urlsplit
    now = now or datetime.now(timezone.utc)
    duplicates = {}
    for key in ('sku', 'onec_id', 'barcode', 'moba_sku'):
        # GUIDs case-insensitive; SKU and supplier articles are exact identifiers.
        counts = Counter(str(e.get(key)).lower() if key == 'onec_id' else str(e.get(key))
                         for e in entries if e.get(key) not in (None, '') and (key != 'moba_sku' or mode(e) == 'Moba'))
        duplicates[key] = {v for v, n in counts.items() if n > 1}
    result = []
    for row in entries:
        item = dict(row, errors=[], prices=None)
        item.pop('preserved_super_opt', None)
        errors = item['errors']
        errors.extend(row.get('refresh_errors') or [])
        for key in duplicates:
            if key == 'moba_sku' and mode(row) != 'Moba':
                continue
            value = str(row.get(key)).lower() if key == 'onec_id' else str(row.get(key))
            if value in duplicates[key]:
                errors.append('Неоднозначность/дубликат: ' + key)
        try:
            sku = _text(row.get('sku'), 'SKU', 100)
            p = products.get(sku)
            if p is None:
                raise ValueError('SKU отсутствует в каталоге сайта')
            if row.get('product_id') not in (None, '', getattr(p, 'id', None)):
                raise ValueError('ID товара не соответствует SKU')
            if row.get('name') != p.name:
                raise ValueError('Номенклатура не совпадает с SKU; названия не сопоставляются автоматически')
            item['old_opt'] = str(p.price_opt) if p.price_opt is not None else None
            item['old_super_opt'] = str(p.price_super_opt) if p.price_super_opt is not None else None
            item['old_retail'] = str(p.price_base) if p.price_base is not None else None
            item['old_cost'] = str(p.purchase_price) if p.purchase_price is not None else None
            if row.get('selected') not in (None, '', 'НЕТ', YES):
                raise ValueError('К публикации: только ДА или НЕТ')
            if row.get('selected') == YES:
                item['mode'] = mode(row)
                if item['mode'] not in MODES:
                    raise ValueError('Выберите режим цены: Moba, Ручная или По закупке')
                if not p.is_active or row.get('active') != 1:
                    raise ValueError('Неактивный товар нельзя публиковать')
                if guid(row.get('onec_id')) != guid(p.onec_id):
                    raise ValueError('GUID 1С не соответствует SKU')
                item['onec_id'] = guid(row['onec_id'])
                barcode(row.get('barcode'))
                cost = money(row.get('cost'), 'Закупка') if row.get('cost') is not None else None
                if cost is None and item['mode'] == 'По закупке':
                    raise ValueError('Для расчёта по закупке нужна подтверждённая закупка')
                if cost is not None and not allow_live_cost and (p.purchase_price is None or cost != Decimal(str(p.purchase_price))):
                    raise ValueError('Закупка отличается от сайта; сначала проверенный обмен с 1С')
                if cost is not None:
                    _text(row.get('cost_source'), 'Источник закупки')
                if cost is not None and row.get('cost_confirmed') != YES:
                    raise ValueError('Подтвердите достоверную закупку')
                _text(row.get('reviewer'), 'Проверил', 150)
                if item['mode'] == 'Moba':
                    if row.get('moba_confirmed') != YES:
                        raise ValueError('Подтвердите точное соответствие Moba и зелёный ОПТ')
                    _text(row.get('moba_name'), 'Moba наименование')
                    _text(row.get('moba_sku'), 'Moba артикул', 100)
                    url = urlsplit(_text(row.get('moba_url'), 'Moba URL', 1500))
                    if url.scheme != 'https' or url.hostname not in ('moba.ru', 'www.moba.ru') or url.username or url.password or not url.path.strip('/'):
                        raise ValueError('Нужна HTTPS-ссылка на карточку moba.ru')
                    if row.get('moba_kind') != 'ОПТ':
                        raise ValueError('Нужна именно зелёная цена ОПТ, не розница/скидка')
                    stamp = datetime.fromisoformat(str(row.get('moba_at')).replace('Z', '+00:00'))
                    if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
                        raise ValueError('Moba проверено UTC: ISO 8601 с +00:00 или Z')
                    if stamp > now + timedelta(minutes=5) or now - stamp > timedelta(hours=max_age_hours):
                        raise ValueError(f'Цена Moba устарела или дата в будущем; срок {max_age_hours} ч')
                else:
                    # Inactive supplier data cannot affect manual or cost pricing.
                    for key in ('moba_sku','moba_name','moba_url','moba_opt','moba_kind','moba_at','moba_confirmed'):
                        item[key] = None
                item['policy_params'] = row_params(item, params)
                from app.services.pricing import existing_super_opt
                private_super = existing_super_opt(p)
                if private_super is not None:
                    item['preserved_super_opt'] = str(private_super)
                values = calculate_row(item, params)
                item['prices'] = {k: str(v) if v is not None else None for k, v in values.items()}
                item['warnings'] = []
                if cost is None:
                    item['warnings'].append('Нет проверенной закупки, СУПЕРОПТ требует источника закупки')
                elif values['opt'] < cost * Decimal('1.10'):
                    errors.append('Публикация заблокирована: ОПТ ниже проверенной закупки +10%. '
                                  'Пересмотрите закупку или цену, затем повторите предпросмотр')
        except (ValueError, TypeError, AttributeError) as exc:
            errors.append(str(exc))
        result.append(item)
    return result


def fingerprint(products, mps, evidence=()):
    from app.services.manual_price_edit import fingerprint as prices_fingerprint
    state = [[p.sku, p.onec_id, p.is_active, prices_fingerprint(p, mps.get(p.sku))]
             for p in sorted(products.values(), key=lambda p: p.sku)]
    mapping_state = [[e.sku, e.barcode, e.moba_sku, getattr(e, 'pricing_mode', 'moba'), e.batch_id, e.evidence]
                     for e in sorted(evidence, key=lambda e: e.sku)]
    return hashlib.sha256(json.dumps([2, state, mapping_state], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def assert_ready(rows):
    if any(row['errors'] for row in rows):
        raise ValueError('Исправьте все ошибки и загрузите новую версию XLSX')
    selected = [r for r in rows if r.get('selected') == YES]
    if not selected or any(not r['prices'] for r in selected):
        raise ValueError('Нет подтверждённых строк к публикации')
    return selected


def workbook_bytes(records):
    """Populate the shipped, Artifact Tool-authored template at application runtime."""
    from pathlib import Path
    import openpyxl
    from copy import copy
    from openpyxl.styles import Alignment
    wb = openpyxl.load_workbook(Path(__file__).resolve().parents[1] / 'assets/price-master.xlsx')
    sheet = wb['Каталог']
    count = max(250, len(records))
    for i in range(2, count + 2):
        record = records[i - 2] if i - 2 < len(records) else {}
        for j, key in enumerate(KEYS, 1):
            if i > 251:
                sheet.cell(i, j)._style = copy(sheet.cell(2, j)._style)
            if key in CALCULATED:
                continue
            cell = sheet.cell(i, j, record.get(key))
            if isinstance(cell.value, str):
                cell.data_type = 's'  # literal text, including a leading '='
        for col, formula in formulas(i).items():
            sheet[f'{col}{i}'] = formula
        if record:
            for col in ('B', 'G', 'I', 'V'):
                sheet[f'{col}{i}'].alignment = Alignment(wrap_text=True, vertical='center')
            lines = max((len(str(record.get(k) or '')) + width - 1) // width
                        for k, width in (('name', 50), ('moba_name', 50), ('cost_source', 44), ('note', 29)))
            sheet.row_dimensions[i].height = max(30, min(190, lines * 15 + 6))
    sheet.auto_filter.ref = f'A1:AF{count + 1}'
    sheet.freeze_panes = 'C2'
    for table in sheet.tables.values():
        table.ref = f'A1:AF{count + 1}'
        if table.autoFilter:
            table.autoFilter.ref = table.ref
    for validation in sheet.data_validations.dataValidation:
        # Extend each validation's original column over the complete catalogue.
        column = str(validation.sqref).split('2:')[0]
        if re.fullmatch('[A-Z]{1,2}', column):
            validation.sqref = f'{column}2:{column}{count + 1}'
    wb['Параметры']['B6'] = 'ВЫГРУЗКА САЙТА'
    wb['Параметры']['C6'] = f'Товаров: {len(records)}. Подтверждения сброшены; источники требуют проверки.'
    wb['Инструкция']['B4'] = f'Выгружено товаров: {len(records)}, включая неактивные и без цен. Неизвестные поля пустые. Старые связи Moba требуют повторной проверки. Никакие цены не подтверждены автоматически.'
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def formulas(row):
    r = row
    return {
        'P': f'=IF(AND(ISNUMBER(F{r}),F{r}>0,H{r}="ДА"),ROUNDUP(F{r}*1.1,0),"")',
        'Q': f'=IF(ISNUMBER(P{r}),IF(X{r}="Ручная",IF(AND(ISNUMBER(Y{r}),Y{r}>=P{r},Y{r}=ROUNDUP(Y{r},0)),Y{r},""),IF(X{r}="По закупке",ROUNDUP(F{r}*1.3,-1),IF(AND(X{r}="Moba",ISNUMBER(L{r}),L{r}>0,O{r}="ДА",M{r}="ОПТ"),MAX(P{r},ROUNDUP(L{r},0)),""))),"")',
        'R': f'=IF(ISNUMBER(Q{r}),ROUNDUP(MAX(Q{r}*0.9,F{r}*1.15),-1),"")',
        'S': f'=IF(ISNUMBER(Q{r}),ROUNDUP(Q{r}*1.2,-1),"")',
        'W': f'=IF(A{r}="","",IF(T{r}<>"ДА","Не выбран",IF(AND(ISNUMBER(S{r}),ISNUMBER(R{r}),C{r}<>"",D{r}<>"",G{r}<>"",U{r}<>"",E{r}=1),"Нужна проверка сайта","Заполните данные")))',
    }
