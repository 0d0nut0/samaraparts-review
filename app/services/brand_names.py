"""Название бренда в витрине; артикулы и идентификаторы не меняются."""
import re

def public_name(name: str) -> str:
    name = re.sub(r"(?<![\w])sota(?![\w])", "Партс", name or "", flags=re.IGNORECASE)
    # Only the refurbishment label: keep ordinary touchscreen/glass names intact.
    label = r"замен(?:или|ены|ены|ено|ен|ена|ён|ёна|ёно|ёны)\s+тач(?:скрин)?\s*(?:и|\+|/)\s*ст[её]кл[оа]"
    name = re.sub(r"(?:\bOR\s*)?[\(\[]?\s*" + label + r"\s*[\)\]]?", "OR", name, flags=re.IGNORECASE)
    name = re.sub(r"\bOR(?:\s+OR)+\b", "OR", name, flags=re.IGNORECASE)
    return re.sub(r"[ \t]{2,}", " ", name).strip()
