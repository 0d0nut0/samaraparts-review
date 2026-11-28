import pytest

from app.services.service_original import part_key


@pytest.mark.parametrize("name,expected", [
    ("Дисплей для Samsung A51 - в рамке OR (SP)", "displays"),
    ("Аккумулятор для Samsung A51 - OR100% (SP)", "batteries"),
    ("Дисплейный модуль Huawei Honor X8c - OR100% SP", "displays"),
    ("Рамка дисплея для Samsung A51 Service Pack", "display-frames"),
    ("Рамка средней части для Samsung A51 - OR (SP)", "middle-frames"),
    ("Крышка задняя АКБ для Samsung A51 - OR (SP)", "back-covers"),
    ("Плата системного разъёма для Samsung A51 - OR (SP)", "charging-boards"),
    ("Шлейф кнопок для Samsung A51 - OR (SP)", "flex-cables"),
    ("Динамик для Samsung A51 - сервисный оригинал", "speakers"),
    ("Разъём для Samsung A51 - OR (SP)", "connectors"),
    ("Дисплей Samsung A51 - OR", None),
    ("Дисплей Samsung A51 - OR100%", None),
    ("Дисплей Samsung A51 - снятый OR (SP)", None),
    ("Дисплей Realme C51 - в рамке сн OR100% (SP)", None),
    ("Аккумулятор Samsung S22+ - сн.ор OR100% (SP)", None),
    ("Дисплей Samsung A51 - копия Service Pack", None),
    ("Дисплей Samsung A51 - OEM (SP)", None),
    ("Аккумулятор iPhone 11 - Премиум", None),
    ("Аккумулятор iPhone 11 Foxconn", None),
    ("Дисплей для Xperia SP - OR", None),
    ("Крышка камеры Samsung A51 - OR (SP)", None),
])
def test_only_explicit_service_original_quality_enters_collection(name, expected):
    assert part_key(name) == expected


def test_verified_name_completes_only_an_identical_1c_truncation():
    full = ('Дисплей в сборе с тачскрином для Samsung N985F/N986F (Note 20 Ultra) '
            '(Бронзовый) - в рамке OR100% (SP)')
    assert part_key(full[:100]) is None
    assert part_key(full[:100], complete_name=full) == 'displays'
    assert part_key('Дисплей OEM'.ljust(100), complete_name=full) is None
