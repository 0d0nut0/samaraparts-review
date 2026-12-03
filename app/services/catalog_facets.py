"""Read-only catalogue facts and disjunctive facets from recorded product data.

No prices, identities or nomenclature are written here. Unknown facts stay unknown.
"""
import hashlib
import json
import re
from collections import Counter, defaultdict
from functools import lru_cache

LABELS = {'brand':'Производитель', 'quality':'Качество',
          'technology':'Технология дисплея', 'frame':'Рамка',
          'maker':'Производитель запчасти', 'capacity':'Ёмкость',
          'color':'Цвет', 'kit':'Комплектация', 'glass':'Тип стекла', 'series':'Серия'}
BRANDS = ('Apple','Samsung','Xiaomi','Huawei','Honor','Realme','Infinix','Tecno',
          'Alcatel','Asus','Google','OnePlus','Oppo','Vivo','Motorola','Nokia','Sony','Lenovo','Meizu','ZTE',
          'Remax','Hoco','Baseus','Borofone','Ugreen','Jellico','Celebrat')
COLORS = {'черный':'Чёрный','чёрный':'Чёрный','белый':'Белый','синий':'Синий',
          'голубой':'Голубой','зеленый':'Зелёный','зелёный':'Зелёный','розовый':'Розовый',
          'фиолетовый':'Фиолетовый','красный':'Красный','золотой':'Золотой','серый':'Серый','серебристый':'Серебристый'}


def token(pattern, name):
    return re.search(r'(?<![\w])(?:' + pattern + r')(?![\w])', name, re.I)


def commercial_quality(value):
    value = str(value).strip().strip('()').strip()
    if re.fullmatch(r'прем(?:иум)?|premium', value, re.I): return 'ПРЕМ'
    if re.fullmatch(r'or|ор|orig|original|ориг', value, re.I): return 'OR'
    if re.fullmatch(r'or100\s*%?|100\s*%\s*or', value, re.I): return 'OR100%'
    if re.fullmatch(r'sp|service\s*pack', value, re.I): return 'SP'
    return value


@lru_cache(maxsize=18000)
def facts(name, raw_specs='', is_sp=False):
    """Immutable tuple so a request cannot mutate another request's cached facts."""
    name = name or ''
    result = defaultdict(set)
    def add(key, value):
        value = str(value).strip()
        if value and len(value) <= 90 and not re.search(r'https?://|[<>]', value):
            result[key].add(value)
    battery = bool(re.match(r'^(?:аккумулятор|акб|батарея)\s', name, re.I))
    display = bool(re.match(r'^дисплей', name, re.I))
    glass = bool(re.match(r'^защитн\w*\s+(?:стекло|плёнка|пленка)', name, re.I))
    for brand in BRANDS:
        if token(re.escape(brand), name): add('brand', brand)
    if token('iPhone|iPad|MacBook|Apple Watch', name): add('brand', 'Apple')
    if token('Redmi|Poco', name): add('brand', 'Xiaomi')
    if is_sp or token('SP|Service Pack', name): add('quality', 'SP')
    elif token('OR100', name): add('quality', 'OR100%')
    elif token('OR|ОР', name): add('quality', 'OR')
    elif token('ПРЕМ|Премиум|Premium', name): add('quality', 'ПРЕМ')
    elif re.search(r'качество\s+Партс', name, re.I): add('quality', 'ПАРТС')
    elif token('Стандарт|Оптима', name):
        add('quality', token('Стандарт|Оптима', name).group().capitalize())
    if display:
        for pattern, label in [(r'soft\s+oled','Soft OLED'),(r'hard\s+oled','Hard OLED'),
                               (r'in[- ]?cell','InCell'),(r'tft','TFT'),(r'ips','IPS'),(r'lcd','LCD')]:
            if token(pattern, name): add('technology', label)
        if not result.get('technology'):
            if token('AMOLED', name): add('technology','AMOLED')
            elif token('OLED', name): add('technology','OLED')
        if re.search(r'\bбез\s+рамк', name, re.I): add('frame','Без рамки')
        elif re.search(r'\bв\s+рамк', name, re.I): add('frame','В рамке')
    if battery or display:
        for maker in ('Foxconn','Kelai','Ruiju','Deji','Nohon','Vixion','GX','JK','RJ','KU','DD','ZY'):
            if token(re.escape(maker), name): add('maker',maker)
    if battery:
        for amount in re.findall(r'(?<!\d)(\d{3,5})\s*(?:mAh|мАч|мА[·⋅]?ч)(?!\w)', name, re.I):
            add('capacity',amount + ' мА·ч')
        if re.search(r'усиленн', name, re.I): add('kit','Усиленный')
        if re.search(r'с\s+привязк', name, re.I): add('kit','С привязкой')
    for color, label in COLORS.items():
        if token(color, name): add('color',label)
    if glass:
        for maker in ('Remax','Hoco','Breaking','Baseus'):
            if token(maker, name): add('maker',maker)
        for match in re.findall(r'\bGL[- ]?\d+\b', name, re.I): add('series',match.upper().replace(' ','-'))
        if re.search(r'антишпион|privacy', name, re.I): add('glass','Антишпион')
        if re.search(r'матов', name, re.I): add('glass','Матовое')
        if re.search(r'закал', name, re.I): add('glass','Закалённое')
    if re.match(r'^(?:задняя\s+крышка|крышка|корпус)', name, re.I):
        if re.search(r'со?\s+ст[её]клами?\s+камер', name, re.I): add('kit','Со стёклами камер')
        if token('MagSafe', name): add('kit','MagSafe')
        if re.search(r'широк\w*\s+вырез', name, re.I): add('kit','Широкий вырез')
    try:
        specs = json.loads(raw_specs or '{}')
        specs = specs.items() if isinstance(specs,dict) else [(s.get('key') or s.get('label'),s.get('value')) for s in specs if isinstance(s,dict)] if isinstance(specs,list) else []
    except (ValueError,TypeError): specs = []
    for key, value in specs:
        if not key or value is None: continue
        label = ' '.join(str(key).split())
        if re.search(r'цен|закуп|себестоим|поставщик|штрих|артикул|^код|идентификатор|^url|ссылк|наименование|описание',label,re.I): continue
        if not isinstance(value,(str,int,float)): continue
        if re.search(r'качеств',label,re.I):
            # Current confirmed name wins over a historical supplier specification.
            if not result.get('quality'): add('quality',commercial_quality(value))
        else:
            aliases={'технология':'technology','технология дисплея':'technology','цвет':'color','ёмкость':'capacity','емкость':'capacity','комплектация':'kit','производитель аккумулятора':'maker','производитель запчасти':'maker'}
            target=aliases.get(label.casefold()) or 'spec_' + hashlib.sha1(label.casefold().encode()).hexdigest()[:10]
            add(target, str(value))
    return tuple((key,tuple(sorted(values))) for key,values in result.items() if values)


def spec_labels(raw_specs):
    try:
        data=json.loads(raw_specs or '{}')
        keys=data.keys() if isinstance(data,dict) else [s.get('key') or s.get('label') for s in data if isinstance(s,dict)] if isinstance(data,list) else []
    except (ValueError,TypeError): return {}
    return {'spec_'+hashlib.sha1(str(k).casefold().encode()).hexdigest()[:10]:str(k) for k in keys if k}


def evaluate(rows, selected, family_key):
    """OR inside a facet, AND across facets. Counts ignore only their own facet."""
    prepared=[];labels=dict(LABELS)
    for row in rows:
        attributes=dict(facts(row.name,row.specifications or '',bool(row.sp_source)))
        labels.update(spec_labels(row.specifications))
        prepared.append((row,attributes,family_key(row)))
    available={key for _,attrs,_ in prepared for key in attrs}
    selected={k:set(v) for k,v in selected.items() if (k in available or k in LABELS) and v}
    available |= selected.keys()
    matched=[];counts=defaultdict(lambda:defaultdict(set))
    for row,attrs,family in prepared:
        failed={key for key,values in selected.items() if not values.intersection(attrs.get(key,()))}
        if not failed: matched.append(row)
        for key,values in attrs.items():
            if not failed or failed=={key}:
                for value in values: counts[key][value].add(family)
    facets=[]
    for key in sorted(available,key=lambda k:(list(LABELS).index(k) if k in LABELS else 99,labels.get(k,k))):
        options=[{'value':value,'count':len(families),'selected':value in selected.get(key,set())} for value,families in counts[key].items()]
        # Retain selected zero-result values so they can be removed.
        options += [{'value':v,'count':0,'selected':True} for v in selected.get(key,set()) if not any(o['value']==v for o in options)]
        if not options: continue
        facets.append({'key':key,'param':key if key in ('quality','brand') else 'f_'+key,'label':labels.get(key,key),
                       'options':sorted(options,key=lambda o:(not o['selected'],o['value'].casefold()))})
    return matched,facets,selected
