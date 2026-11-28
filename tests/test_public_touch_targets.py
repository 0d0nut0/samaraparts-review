"""Mobile-sized public controls retain accessible labels and usable touch targets."""
from pathlib import Path

from app.templating import templates

ROOT = Path(__file__).resolve().parents[1] / "app" / "templates"


def test_product_copy_sku_is_labelled_and_44px_high():
    markup = (ROOT / "product.html").read_text(encoding="utf-8")
    assert "aria-label=\"Скопировать артикул {{ sku }}\"" in markup
    assert "inline-flex min-h-11 items-center" in markup
    assert markup.count('class="w-11 h-11 text-lg') == 2
    assert templates.env.get_template("product.html")


def test_password_visibility_control_toggles_accessible_pressed_state():
    markup = (ROOT / "login.html").read_text(encoding="utf-8")
    assert 'aria-controls="password" aria-pressed="false"' in markup
    assert "this.setAttribute('aria-pressed',String(visible))" in markup
    assert "min-h-11 text-sm" in markup
    assert templates.env.get_template("login.html")
