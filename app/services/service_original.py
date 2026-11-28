"""Read-only storefront collection, independent of the 1C category hierarchy."""
import re

ROOT_SLUG = "service-original"
TITLE = "Оригинальные сервисные запчасти (SP)"
PARTS = (
    ("displays", "Дисплеи"),
    ("batteries", "Аккумуляторы"),
    ("display-frames", "Рамки дисплея"),
    ("middle-frames", "Рамки средней части"),
    ("back-covers", "Крышки задние (АКБ)"),
    ("charging-boards", "Платы системного разъёма"),
    ("flex-cables", "Шлейфы"),
    ("speakers", "Динамики / звонки"),
    ("assembly", "Проклейки"),
    ("glass", "Стёкла"),
    ("connectors", "Разъёмы / коннекторы"),
)
SERVICE = re.compile(r"\bservice[\s-]*(?:pack|original)\b|\bсервисн\w*\s+оригинал\w*|\(\s*sp\s*\)|\bor100%\s+sp\b", re.I)
EXCLUDED = re.compile(r"\b(?:копия|аналог|oem|foxconn)\b|снят\w*|\bсн(?:\.\s*ор)?\b|перекле\w*|уцен\w*|дефект\w*|восстанов\w*|in[ -]?cell|(?:hard|soft)\s+oled|new\s+glass", re.I)


def part_key(name: str, *, complete_name: str | None = None) -> str | None:
    """Require an explicit service mark; plain OR/OR100/Premium are insufficient."""
    if len(name) == 100 and complete_name:
        normalized = ' '.join(name.casefold().split())
        if ' '.join(complete_name.casefold().split()).startswith(normalized):
            name = complete_name
    if not SERVICE.search(name) or EXCLUDED.search(name):
        return None
    text = name.casefold().replace("ё", "е").strip()
    if text.startswith(("дисплей", "дисплейный модуль")):
        return "displays"
    if text.startswith(("аккумулятор", "акб", "батарея")):
        return "batteries"
    if text.startswith(("рамка", "средняя часть")):
        if "диспле" in text:
            return "display-frames"
        if "средн" in text or "корпус" in text:
            return "middle-frames"
    if text.startswith(("крышка", "задняя крышка")) and ("задн" in text or "акб" in text):
        return "back-covers"
    if text.startswith(("плата", "нижняя плата")) and any(x in text for x in ("разъем", "заряд", "системн")):
        return "charging-boards"
    if text.startswith("шлейф"):
        return "flex-cables"
    if text.startswith(("динамик", "звонок", "бузер")):
        return "speakers"
    if text.startswith(("скотч", "проклейка")):
        return "assembly"
    if text.startswith("стекло"):
        return "glass"
    if text.startswith(("разъем", "коннектор", "соединитель")):
        return "connectors"
    return None
