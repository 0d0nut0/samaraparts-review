import unittest
from unittest.mock import patch

from starlette.requests import Request
from starlette.responses import Response

from app.main import add_security_headers
from app.routers.auth import router as auth_router


class OriginProtectionTest(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, method, path, headers=None):
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": method, "scheme": "https", "path": path,
            "raw_path": path.encode(), "query_string": b"", "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
                       + [(b"host", b"shop.example")],
            "server": ("shop.example", 443), "client": ("127.0.0.1", 12345),
        }
        request = Request(scope)
        reached = False

        async def downstream(_):
            nonlocal reached
            reached = True
            return Response("ok")

        with patch("app.main.settings.MAINTENANCE_FILE", "missing-maintenance.flag"):
            response = await add_security_headers(request, downstream)
        return response, reached

    async def test_same_origin_post_is_allowed(self):
        response, reached = await self.invoke("POST", "/checkout/process", {"origin": "https://shop.example"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(reached)

    async def test_explicit_default_port_is_same_origin(self):
        response, reached = await self.invoke("POST", "/checkout/process", {"origin": "https://shop.example:443"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(reached)

    async def test_cross_origin_post_is_rejected_before_route(self):
        response, reached = await self.invoke("POST", "/admin/settings", {"origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(reached)
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_missing_origin_and_referer_fails_closed(self):
        response, reached = await self.invoke("POST", "/cart/clear")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(reached)

    async def test_same_origin_referer_is_supported(self):
        response, reached = await self.invoke("POST", "/auth/login", {"referer": "https://shop.example/login"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(reached)

    async def test_fetch_metadata_is_fallback_when_referer_is_absent(self):
        response, reached = await self.invoke("POST", "/chat/send", {"sec-fetch-site": "same-origin"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(reached)

    async def test_bad_origin_is_not_overridden_by_good_referer(self):
        response, reached = await self.invoke("POST", "/checkout/process", {
            "origin": "null", "referer": "https://shop.example/checkout"
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(reached)

    async def test_json_request_receives_json_error(self):
        response, reached = await self.invoke("POST", "/chat/send", {
            "origin": "https://evil.example", "content-type": "application/json"
        })
        self.assertEqual(response.status_code, 403)
        self.assertIn(b"Cross-site request rejected", response.body)
        self.assertFalse(reached)

    async def test_one_c_protocol_endpoints_remain_available_to_basic_auth(self):
        for path in ("/1c_exchange", "/1c_exchange.php"):
            with self.subTest(path=path):
                response, reached = await self.invoke("POST", path)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(reached)

    def test_logout_route_is_post_only(self):
        route = next(route for route in auth_router.routes if getattr(route, "path", None) == "/auth/logout")
        self.assertEqual(route.methods, {"POST"})

    async def test_safe_get_does_not_require_origin(self):
        response, reached = await self.invoke("GET", "/catalog")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(reached)


if __name__ == "__main__":
    unittest.main()
