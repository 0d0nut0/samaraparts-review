"""Quality names preserve the current 1C grade and disclose rebuilt/used panels."""
from types import SimpleNamespace

from app.models import MobaPrice
from app.services.catalog_variants import split_title, quality_label, variants


BASE = "Дисплей в сборе с тачскрином для iPhone 12/12 Pro (Черный)"


def option(sku, name):
    title = split_title(name)
    assert title is not None
    return quality_label(SimpleNamespace(sku=sku, name=name), title)


def test_explicit_1c_parts_grade_overrides_panel_technology():
    assert option("00-00001553", BASE + " - Hard OLED (качество Партс)") == ("Hard OLED", "")
    assert option("00-00001562", BASE + " - Soft OLED (качество Партс)") == ("Soft OLED", "")
    assert option("00-00001557", BASE + " - in-cell FHD (качество Партс)") == ("ПАРТС", "InCell")


def test_missing_grade_may_use_only_exact_legacy_panel_technology():
    assert option("2000000013299", BASE) == ("InCell", "")
    assert option("OTHER-SKU", "Дисплей в сборе с тачскрином для Not-A-Real-Model (Черный)") == (
        "Другие варианты", ""
    )


def test_rebuilt_and_used_1c_part_disclosures():
    assert option("00-00001559", BASE + " - OR (New Glass) (заменили Стекло)") == (
        "OR", "Стекло заменено"
    )
    assert option("00-00001560", BASE + " - OR (заменили Тач + Стекло)") == (
        "OR", "Тачскрин и стекло заменены"
    )
    assert option("00-00001563", BASE + " - со шлейфом снятый OR100%") == (
        "100% OR", "Снятый с устройства"
    )


def test_all_variant_options_ordered_quality_first_used_last():
    source = [
        MobaPrice(sku="3", name=BASE + " - in-cell FHD", price=0),
        MobaPrice(sku="4", name=BASE + " - со шлейфом снятый OR100%", price=0),
        MobaPrice(sku="1", name=BASE + " - OR (заменили Тач + Стекло)", price=0),
        MobaPrice(sku="2", name=BASE + " - Hard OLED (качество Партс)", price=0),
    ]
    menu = variants(source)
    assert [x["grade"] for x in menu] == ["100% OR", "OR", "Hard OLED", "InCell"]


def test_parts_options_soft_then_hard_then_incell():
    source = [
        MobaPrice(sku="inc", name=BASE + " - in-cell FHD (качество Партс)", price=0),
        MobaPrice(sku="hard", name=BASE + " - Hard OLED (качество Партс)", price=0),
        MobaPrice(sku="soft", name=BASE + " - Soft OLED (качество Партс)", price=0),
    ]
    menu = variants(source)
    assert [x["product"].sku for x in menu] == ["soft", "hard", "inc"]


def test_or100_uses_concise_grade_but_keeps_product_condition():
    assert option("used", BASE + " - OR100 (Снятый, без ремонта)") == (
        "100% OR", "Снятый с устройства"
    )
    assert option("rebuilt", BASE + " - OR100 (заменили Стекло)") == (
        "OR", "Стекло заменено"
    )



def test_premium_incell_is_never_presented_as_better_than_oled():
    items = variants([
        MobaPrice(sku="2000000022826", name=BASE + " - in-cell FHD (Премиум)", price=1430),
        MobaPrice(sku="00-00001552", name=BASE + " - Hard Oled (GX)", price=3000),
    ])
    assert [item["grade"] for item in items] == ["Hard OLED", "InCell"]
    assert items[0]["label"] == "GX Hard OLED"
    assert items[1]["label"] == "Kelai InCell FHD"
    assert not any(item["grade"] == "Премиум" for item in items)


def test_all_selector_labels_are_descriptive_and_never_bare_skus():
    items = variants([
        MobaPrice(sku="00-00001556", name=BASE + " - in-cell FHD (ZY)", price=0),
        MobaPrice(sku="00-00001535", name=BASE + " - OLED (DD)", price=0),
        MobaPrice(sku="2000000013299", name=BASE, price=0),
        MobaPrice(sku="2000000049069", name=BASE + " - Hard OLED (с привязкой)", price=0),
    ])
    assert len(items) == 4
    labels = {item["product"].sku: item["label"] for item in items}
    assert labels["00-00001556"] == "ZY InCell FHD"
    assert labels["00-00001535"] == "DD OLED"
    assert labels["2000000013299"] == "InCell HD"
    assert labels["2000000049069"] == "DD Hard OLED · с привязкой"
    assert all(label not in labels.values() for label in labels.keys())


def test_unknown_type_clearly_marked_instead_of_naked_article():
    items = variants([
        MobaPrice(sku="A", name=BASE, price=0),
        MobaPrice(sku="B", name=BASE + " - in-cell FHD", price=0),
    ])
    assert items[-1]["label"] == "Тип дисплея уточняется"



def test_parts_brand_is_main_customer_label_for_verified_1c_incell():
    items = variants([
        MobaPrice(sku="A", name=BASE + " - in-cell FHD (качество Партс)", price=1270),
        MobaPrice(sku="B", name=BASE + " - in-cell FHD (Премиум)", price=1430),
        MobaPrice(sku="C", name=BASE + " - Soft OLED (качество Партс)", price=3000),
        MobaPrice(sku="D", name=BASE + " - Hard OLED (качество Партс)", price=3100),
    ])
    by_sku = {item["product"].sku: item for item in items}
    assert by_sku["A"]["label"] == "ПАРТС"
    assert by_sku["A"]["grade"] == "ПАРТС"
    assert "InCell" in by_sku["A"]["detail"]
    assert by_sku["B"]["label"] == "InCell FHD"
    assert by_sku["B"]["grade"] == "InCell"
    assert by_sku["C"]["label"] == "ПАРТС Soft OLED"
    assert by_sku["D"]["label"] == "ПАРТС Hard OLED"


def test_dont_infer_parts_tier_from_legacy_alias_if_current_1c_doesnt_say_parts():
    from app.services import catalog_variants
    product = MobaPrice(sku="X", name=BASE + " - in-cell HD")
    old = catalog_variants._display_aliases
    try:
        catalog_variants._display_aliases = lambda: {
            "X": {"sku": "X", "name": BASE + " - in-cell HD", "quality": "качество Партс"}
        }
        options = variants([product, MobaPrice(sku="Y", name=BASE + " - in-cell FHD")])
        result = next(item for item in options if item["product"].sku == "X")
        assert result["grade"] == "InCell"
        assert result["label"] == "InCell HD"
    finally:
        catalog_variants._display_aliases = old



def test_verified_real_1c_removed_display_is_or100_and_other_two_remain_or():
    from app.services.catalog_variants import display_title, family_key

    # Public names on the running site were shortened; reliable 1C identities
    # are matched via the SKU-to-GUID-reviewed, minimal public quality map.
    names = {
        "00-00001560": BASE + " - OR",
        "2000000027593": BASE + " - OR",
        "00-00001563": BASE + " - со шлейфом OR",
    }
    groups = {sku: family_key(sku, name) for sku, name in names.items()}
    assert len(set(groups.values())) == 1
    assert display_title("00-00001563", names["00-00001563"]) == (
        BASE, "снятый OR100%"
    )
    menu = variants([MobaPrice(sku=sku, name=name, price=1000 + i * 100)
                     for i, (sku, name) in enumerate(names.items())])
    assert len(menu) == 3
    grade_by_sku = {row["product"].sku: row["grade"] for row in menu}
    assert grade_by_sku == {
        "00-00001560": "OR",
        "2000000027593": "OR",
        "00-00001563": "100% OR",
    }
    assert len({row["product"].sku for row in menu}) == 3


def test_nonexistent_soft_hard_oled_variants_are_never_fabricated():
    from app.services.catalog_variants import display_title
    two_items = [
        MobaPrice(sku="only-parts", name=BASE + " - in-cell FHD (качество Партс)"),
        MobaPrice(sku="only-or", name=BASE + " - OR"),
    ]
    rows = variants(two_items)
    assert len(rows) == 2
    assert {row["label"] for row in rows} == {"OR", "ПАРТС"}
    assert not any("Soft OLED" in row["label"] or "Hard OLED" in row["label"] for row in rows)
