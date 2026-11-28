"""Google tag installation smoke checks without requiring a database."""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "app" / "templates"
TAG_ID = "GTM-N9WWQGT2"


def test_shared_tag_has_the_exact_google_container_once():
    snippet = (TEMPLATES / "_google_tag.html").read_text(encoding="utf-8")
    assert snippet.count(f"gtm.js?id={TAG_ID}") == 1
    assert snippet.count("window.dataLayer = window.dataLayer || [];") == 1
    assert snippet.count("gtag('js', new Date());") == 1
    assert snippet.count("<script") == 2


def test_tag_is_inserted_immediately_after_head_in_site_and_telegram_layouts():
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    for name in ("base.html", "tg_app.html"):
        source = (TEMPLATES / name).read_text(encoding="utf-8")
        assert source.count('{% include "_google_tag.html" %}') == 1
        assert '<head>\n    {% include "_google_tag.html" %}' in source
        # Render the exact shared tag in isolation, as it is included by both layouts.
        expanded = env.get_template("_google_tag.html").render()
        assert expanded.count(f"gtm.js?id={TAG_ID}") == 1


def test_sensitive_printable_invoice_remains_without_tracking():
    invoice = (TEMPLATES / "invoice.html").read_text(encoding="utf-8")
    assert "googletagmanager" not in invoice
    assert '_google_tag.html' not in invoice


def test_csp_allows_google_tag_script_and_analytics_uploads():
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    script_line = next(line for line in main.splitlines() if 'f"script-src' in line)
    connect_line = next(line for line in main.splitlines() if '"connect-src' in line)
    assert "https://www.googletagmanager.com" in script_line
    assert "https://www.googletagmanager.com" in connect_line
    assert "https://*.google-analytics.com" in connect_line
