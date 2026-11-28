"""Host validation protects Host-derived origin comparisons."""
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app, _trusted_hosts


def test_reject_untrusted_host_before_routing():
    # Host middleware runs before routes and does not require app lifespan or a DB.
    # Avoid starting psycopg on the Windows Proactor loop in this unit test.
    client = TestClient(app)
    response = client.get("/health", headers={"Host": "attacker.example"})
    assert response.status_code == 400


def test_trusted_site_origin_is_always_allowlisted():
    with patch("app.main.settings.SITE_URL", "https://shop.example"), \
         patch("app.main.settings.ALLOWED_HOSTS", "other.example"):
        hosts = _trusted_hosts()
    assert "shop.example" in hosts
    assert "other.example" in hosts


def test_wildcard_host_is_rejected():
    with patch("app.main.settings.SITE_URL", "https://shop.example"), \
         patch("app.main.settings.ALLOWED_HOSTS", "*"):
        try:
            _trusted_hosts()
        except ValueError:
            pass
        else:
            raise AssertionError("Wildcard Host must fail closed")
