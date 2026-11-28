"""Display families and the quality labels shown to buyers."""
import json
import re
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from app.models import MobaPrice

DISPLAY = r"^дисплей(?:ный модуль)?\s"
SEPARATOR = r"\s+[–—-]\s+"
QUALITY = r"(?:or100|or|ор|gx|dd|ku|rj|jk|tft|lcd|oled|amoled|ips|soft oled|hard oled|in[- ]?cell|оригинал|копия|премиум|стандарт|fog|oem)"
# A different mounting, colour or model remains a different family.
ASSEMBLY = r"(?:\b[вс]\s+рамк|без\s+рамк|модуль\s+с|для\s|цвет\s|черны|белы|сини)"
BASE_RE = re.compile(DISPLAY, re.IGNORECASE)
SPLIT_RE = re.compile(SEPARATOR)
QUALITY_RE = re.compile(r"^\(?" + QUALITY + r"(?:\W|$)", re.IGNORECASE)
ASSEMBLY_RE = re.compile(ASSEMBLY, re.IGNORECASE)
ALIAS_PATH = Path(__file__).resolve().parents[2] / "deploy/catalog_aliases.json"
VERIFIED_PANEL_PATH = Path(__file__).resolve().parents[2] / "deploy/verified_display_quality_aliases_20261112.json"
VERIFIED_1C_NAMES_PATH = Path(__file__).resolve().parents[2] / "deploy/verified_1c_display_names_20261112.json"
OTHER = "Другие варианты"
GRADE_ORDER = ("100% OR", "OR", "Soft OLED", "Hard OLED", "OLED", "InCell", "Премиум", "ПАРТС", OTHER)
TECHNOLOGIES = (
    (r"\bsoft\s+oled\b", "Soft OLED"), (r"\bhard\s+oled\b", "Hard OLED"),
    (r"\bin[- ]?cell\b", "InCell"), (r"\b(?:amoled|oled)\b", "OLED"),
)


def split_title(name: str) -> tuple[str, str] | None:
    if not BASE_RE.match(name):
        return None
    base, *suffix = SPLIT_RE.split(name, maxsplit=1)
    if not suffix:
        return name, ""
    grade = suffix[0].strip()
    if QUALITY_RE.match(grade) and not ASSEMBLY_RE.search(grade):
        return base, grade
    # A pulled original is not a new OR part. Keep it in the family as an
    # explicitly used option rather than hiding it from the quality selector.
    if re.fullmatch(r"со\s+шлейфом\s+снятый\s+OR100\s*%", grade, re.I):
        return base, grade
    return None


@lru_cache(maxsize=1)
def _verified_1c_names() -> dict[str, dict]:
    """Read-only snapshot matched to active site SKUs by real 1C GUID."""
    if not VERIFIED_1C_NAMES_PATH.is_file():
        return {}
    doc = json.loads(VERIFIED_1C_NAMES_PATH.read_text(encoding="utf-8"))
    return doc.get("rows", {}) if doc.get("version") == 1 else {}


def display_title(sku: str, name: str) -> tuple[str, str] | None:
    """Use the complete verified 1C grade when the website title is abridged.

    Never infer a Soft/Hard OLED product or family member from another SKU.
    """
    row = _verified_1c_names().get(sku)
    if row and row.get("grade") == "100% OR":
        base = row.get("base", "")
        if base and _name_key(name).startswith(_name_key(base)):
            # 1C specifically confirms this is a removed original panel.
            # Only the public grade is stored in the deployed manifest; the
            # internal original nomenclature and refurbishment details are not.
            return base, "снятый OR100%"
    return split_title(name)


def family_key(sku: str, name: str) -> tuple[str, str]:
    if title := display_title(sku, name):
        return "display", title[0].casefold()
    return "sku", sku


@lru_cache(maxsize=1)
def _display_aliases() -> dict:
    if not ALIAS_PATH.is_file():
        return {}
    rows = json.loads(ALIAS_PATH.read_text(encoding="utf-8"))
    return {row["sku"]: row for row in rows if row.get("sku") and BASE_RE.match(row.get("name") or "")}


def _name_key(value: str) -> str:
    return " ".join((value or "").casefold().replace("ё", "е").split())


@lru_cache(maxsize=1)
def _verified_legacy_panel_hints() -> dict[str, dict]:
    """1C SKU-linked, exact-name unique, technology-only old catalogue hints.

    Raw name-based guesses are prohibited: identical display names can refer to
    different merchandise. Hints are generated with uniqueness checks against
    the complete current 1C and legacy catalogues.
    """
    if not VERIFIED_PANEL_PATH.is_file():
        return {}
    source = json.loads(VERIFIED_PANEL_PATH.read_text(encoding="utf-8"))
    if source.get("version") != 1:
        return {}
    return {x["sku"]: x for x in source.get("hints", [])
            if x.get("technology") in ("Soft OLED", "Hard OLED", "InCell")
            and x.get("sku") and x.get("name")}


def _quality_evidence(product: MobaPrice, title: tuple[str, str]) -> str:
    base, suffix = title
    evidence = suffix
    if row := _display_aliases().get(product.sku):
        old_title = split_title(row["name"])
        if old_title and old_title[0].casefold() == base.casefold():
            evidence = " ".join((suffix, row.get("quality") or "", old_title[1]))
    return evidence


def quality_label(product: MobaPrice, title: tuple[str, str]) -> tuple[str, str]:
    base, suffix = title
    evidence = _quality_evidence(product, title)
    raw = evidence.casefold()
    details = []
    tech = next((label for name in (suffix.casefold(), raw)
                 for pattern, label in TECHNOLOGIES if re.search(pattern, name)), "")
    # An unnamed 1C display can use a technology-only historical hint when
    # the *whole name* matches unambiguously; never infer Premium/OR/PARTS.
    if not suffix and not tech:
        hint = _verified_legacy_panel_hints().get(product.sku)
        if hint and _name_key(hint["name"]) == _name_key(product.name):
            tech = hint["technology"]
    # A removed original panel marked OR100% in the current 1C name is
    # shown as the short grade "100% OR", as requested. Otherwise use OR.
    # Rework / used condition is kept in the product's expanded specs,
    # never silently relabel a rebuilt OR panel as an untouched original.
    if re.search(r"\b(?:or100|or|ор|оригинал)\b", suffix, re.I):
        removed = bool(re.search(r"\bснятый\b", suffix, re.I))
        grade = "100% OR" if removed and re.search(r"\bOR100\b", suffix, re.I) else "OR"
        if removed:
            details.append("Снятый с устройства")
    # If current 1C explicitly calls a panel the shop's PARTS tier, use
    # the shop-facing tier as the short display label for an InCell panel.
    # The underlying InCell technology is retained in details/specifications.
    elif re.search(r"\bкачество\s+партс\b", suffix, re.I) and tech == "InCell":
        grade = "ПАРТС"
    # Commercial tiers never imply a different OLED/LCD panel technology.
    elif tech in GRADE_ORDER:
        grade = tech
    elif re.search(r"\b(?:премиум|premium)\b", suffix.casefold() or raw):
        grade = "Премиум"
    elif re.search(r"\bкачество\s+партс\b", suffix, re.I):
        grade = "ПАРТС"
    else:
        grade = OTHER
    if tech and tech != grade:
        details.append(tech)
    if vendor := re.search(r"\b(?:GX|DD|ZY|JCID|Kelai|KU|RJ|JK)\b", evidence, re.I):
        details.append(vendor[0].upper() if vendor[0].casefold() != "kelai" else "Kelai")
    if re.search(r"\b(?:с\s+привязкой|diagnostic|с\s+верификацией)\b", raw):
        details.append("С привязкой")
    if re.search(r"замен\w*\s+тач\s*\+\s*стекл", raw):
        details.append("Тачскрин и стекло заменены")
    elif "only change glass" in raw or re.search(r"замен\w*\s+(?:только\s+)?стекл", raw):
        details.append("Стекло заменено")
    if grade == OTHER and (other := re.search(r"\b(?:fog|oem|ips|tft|lcd)\b", raw)):
        details.append(other[0].upper())
    return grade, " · ".join(details)


def variant_label(product: MobaPrice, title: tuple[str, str], grade: str) -> str:
    """Compact, truthful choice label: model panel/vendor, never a naked SKU.

    The label is merchandising UI only. Supplier SKU, stock and exact 1C
    nomenclature stay attached to each distinct product.
    """
    evidence = _quality_evidence(product, title)
    raw = evidence.casefold()
    vendor_match = re.search(r"\b(?:Kelai|GX|DD|ZY|JCID|KU|RJ|JK)\b", evidence, re.I)
    vendor = vendor_match.group(0) if vendor_match else ""
    vendor = "Kelai" if vendor.casefold() == "kelai" else vendor.upper()

    if grade == OTHER:
        return (vendor + " · тип уточняется") if vendor else "Тип дисплея уточняется"
    if grade in ("OR", "100% OR"):
        return grade

    # PARTS is an explicitly recorded 1C commercial quality line. Avoid
    # exposing the InCell technology in the short selection title, but leave
    # it available in the selected item's technical characteristics.
    parts_line = bool(re.search(r"\bкачество\s+партс\b", title[1], re.I))
    if parts_line and grade == "ПАРТС":
        return "ПАРТС"
    if parts_line and grade in ("Soft OLED", "Hard OLED", "OLED"):
        return "ПАРТС " + grade

    label = (vendor + " " if vendor else "") + grade
    if grade == "InCell":
        if re.search(r"\b(?:fhd|full[- ]?hd)\b", raw):
            label += " FHD"
        elif re.search(r"\bhd\s*\+", raw):
            label += " HD+"
        elif re.search(r"\bhd\b", raw):
            label += " HD"

    # Keep functional qualifiers for non-PARTS tiers.
    if grade in ("Soft OLED", "Hard OLED", "OLED", "InCell"):
        if re.search(r"\bс\s+привязкой\b", evidence, re.I):
            label += " · с привязкой"
    return label


def variants(products: Sequence[MobaPrice]) -> list[dict]:
    options = []
    for product in products:
        if title := display_title(product.sku, product.name):
            grade, detail = quality_label(product, title)
            options.append({
                "product": product, "title": title[0],
                "grade": grade, "detail": detail,
                "label": variant_label(product, title, grade),
            })
    if len(options) < 2:
        return []
    counts = Counter(option["label"] for option in options)
    for option in options:
        # Two honest OR panels may have different refurbishment histories;
        # distinguish identical public labels by article, never invent names.
        option["show_sku"] = counts[option["label"]] > 1
    return sorted(options, key=lambda option: (
        GRADE_ORDER.index(option["grade"]), option["label"].casefold(), option["product"].sku
    ))
