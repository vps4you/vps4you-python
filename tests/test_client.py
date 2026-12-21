from __future__ import annotations

import json
import unittest
import urllib.request
from typing import Any

from vps4you import (
    AuthenticationError,
    ConflictError,
    HttpResponse,
    NotFoundError,
    RateLimitError,
    ServerError,
    ValidationError,
    Vps4YouClient,
    Vps4YouError,
    encode_segment,
    parse_retry_after,
    validate_base_url,
    validate_idempotency_key,
)
from vps4you.http import _SafeRedirectHandler, _read_bounded

FAKE_TOKEN = "v4y_live_" + "c" * 48


def _json_resp(status: int, payload: Any, headers: dict[str, str] | None = None) -> HttpResponse:
    hdrs = {"Content-Type": "application/json", "X-Request-Id": "req-py-1"}
    if headers:
        hdrs.update(headers)
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    return HttpResponse(status=status, headers=hdrs, body=body)


class TestVps4YouPythonSdk(unittest.TestCase):
    def test_https_enforcement_and_localhost(self) -> None:
        with self.assertRaises(Vps4YouError) as ctx:
            Vps4YouClient(api_key=FAKE_TOKEN, base_url="http://example.com/api/v2")
        self.assertEqual(ctx.exception.code, "insecure_transport")

        self.assertEqual(validate_base_url("http://localhost:8080/api/v2/"), "http://localhost:8080/api/v2")
        self.assertEqual(validate_base_url("http://127.0.0.1:9000/api/v2"), "http://127.0.0.1:9000/api/v2")
        self.assertEqual(
            validate_base_url("http://staging.internal/api/v2", allow_insecure_http=True),
            "http://staging.internal/api/v2",
        )
        with self.assertRaises(Vps4YouError):
            validate_base_url("https://user:pass@vps4you.hu/api/v2")
        with self.assertRaises(Vps4YouError):
            validate_base_url("ftp://vps4you.hu/api/v2")

    def test_token_redaction_in_repr(self) -> None:
        client = Vps4YouClient(api_key=FAKE_TOKEN, transport=lambda *a: _json_resp(200, {"data": {}}))
        self.assertNotIn(FAKE_TOKEN, repr(client))
        self.assertNotIn(FAKE_TOKEN, repr(client.http))

    def test_path_encoding_and_idempotency_key_validation(self) -> None:
        self.assertEqual(encode_segment("bucket/a b"), "bucket%2Fa%20b")
        for bad in ("..", ".", "", "a\nb"):
            with self.assertRaises(Vps4YouError):
                encode_segment(bad)

        self.assertEqual(validate_idempotency_key("idem-key-12345"), "idem-key-12345")
        for bad in ("short", "bad key space", "bad\r\nkey-123"):
            with self.assertRaises(Vps4YouError):
                validate_idempotency_key(bad)

    def test_error_hierarchy_and_metadata(self) -> None:
        cases = [
            (401, AuthenticationError),
            (403, AuthenticationError),
            (404, NotFoundError),
            (409, ConflictError),
            (422, ValidationError),
            (429, RateLimitError),
            (500, ServerError),
        ]
        for status, exc_cls in cases:
            def transport(method, url, headers, body, timeout, s=status):
                extra = {"Retry-After": "9"} if s == 429 else {}
                return _json_resp(
                    s,
                    {"error": {"code": f"e_{s}", "message": "oops", "details": {"k": 1}}, "request_id": "rid-1"},
                    extra,
                )

            client = Vps4YouClient(api_key=FAKE_TOKEN, max_retries=0, transport=transport)
            with self.assertRaises(exc_cls) as ctx:
                client.account.get()
            err = ctx.exception
            self.assertEqual(err.status, status)
            self.assertEqual(err.code, f"e_{status}")
            self.assertEqual(err.request_id, "rid-1")
            self.assertEqual(err.details, {"k": 1})
            if status == 429:
                self.assertEqual(err.retry_after, 9)

    def test_retry_respects_retry_after_and_caps_at_60s(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def transport(method, url, headers, body, timeout):
            nonlocal calls
            calls += 1
            if calls == 1:
                return _json_resp(429, {"error": {"code": "rate_limit", "message": "slow"}}, {"Retry-After": "999"})
            if calls == 2:
                return _json_resp(503, {"error": {"code": "down", "message": "down"}})
            return _json_resp(200, {"data": [{"id": 10}], "meta": {"page": 1, "per_page": 25, "total": 1, "total_pages": 1}})

        client = Vps4YouClient(api_key=FAKE_TOKEN, max_retries=3, transport=transport, sleep_fn=sleeps.append)
        out = client.vps.list(per_page=25)
        self.assertEqual(out["data"][0]["id"], 10)
        self.assertEqual(calls, 3)
        self.assertEqual(sleeps[0], 60.0)
        self.assertLessEqual(sleeps[1], 60.0)

    def test_no_retry_post_without_idempotency_key_but_retry_with_key(self) -> None:
        calls_no_key = 0

        def t1(method, url, headers, body, timeout):
            nonlocal calls_no_key
            calls_no_key += 1
            return _json_resp(502, {"error": {"code": "bad_gw", "message": "gw"}})

        c1 = Vps4YouClient(api_key=FAKE_TOKEN, max_retries=2, transport=t1, sleep_fn=lambda _: None)
        with self.assertRaises(ServerError):
            c1.vps.power(42, "reboot")
        self.assertEqual(calls_no_key, 1)

        calls_key = 0
        seen_key = None

        def t2(method, url, headers, body, timeout):
            nonlocal calls_key, seen_key
            calls_key += 1
            seen_key = headers.get("Idempotency-Key")
            if calls_key == 1:
                return _json_resp(502, {"error": {"code": "bad_gw", "message": "gw"}})
            return _json_resp(202, {"action": {"id": "act-py", "status": "queued", "progress": 0}})

        c2 = Vps4YouClient(api_key=FAKE_TOKEN, max_retries=2, transport=t2, sleep_fn=lambda _: None)
        res = c2.vps.power(42, "reboot", idempotency_key="reboot-py-key-1")
        self.assertEqual(calls_key, 2)
        self.assertEqual(seen_key, "reboot-py-key-1")
        self.assertEqual(res["action"]["id"], "act-py")

    def test_redirect_handler_strips_authorization_cross_origin(self) -> None:
        handler = _SafeRedirectHandler("https://vps4you.hu/api/v2/account")
        req = urllib.request.Request(
            "https://vps4you.hu/api/v2/account",
            headers={"Authorization": f"Bearer {FAKE_TOKEN}", "Accept": "application/json"},
        )
        new_req = handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/steal")
        self.assertIsNotNone(new_req)
        self.assertNotIn("Authorization", new_req.headers)
        self.assertNotIn("Authorization", new_req.unredirected_hdrs)

        same_origin = handler.redirect_request(req, None, 302, "Found", {}, "https://vps4you.hu/api/v2/account2")
        self.assertIsNotNone(same_origin)
        self.assertEqual(same_origin.headers.get("Authorization"), f"Bearer {FAKE_TOKEN}")

    def test_bounded_read_rejects_oversized_response(self) -> None:
        import io
        with self.assertRaises(Vps4YouError) as ctx:
            _read_bounded(io.BytesIO(b"x" * 100), 32, 200)
        self.assertEqual(ctx.exception.code, "response_too_large")

    def test_wait_helpers(self) -> None:
        action_calls = 0
        vps_calls = 0

        def transport(method, url, headers, body, timeout):
            nonlocal action_calls, vps_calls
            if "/actions/" in url:
                action_calls += 1
                st = "running" if action_calls < 2 else "completed"
                return _json_resp(200, {"data": {"id": "a1", "status": st, "progress": 100 if st == "completed" else 25}})
            vps_calls += 1
            st = "pending_activation" if vps_calls < 2 else "active"
            pst = "stopped" if vps_calls < 2 else "running"
            return _json_resp(200, {"data": {"id": 5, "status": st, "power_status": pst}})

        client = Vps4YouClient(api_key=FAKE_TOKEN, transport=transport)
        act = client.wait_for_action("a1", poll_interval=0.05, sleep_fn=lambda _: None)
        self.assertEqual(act["status"], "completed")
        self.assertEqual(action_calls, 2)

        vps = client.wait_for_vps_ready(5, poll_interval=0.05, sleep_fn=lambda _: None)
        self.assertEqual(vps["status"], "active")
        self.assertEqual(vps_calls, 2)

    def test_resource_routes_and_public_health(self) -> None:
        seen: list[tuple[str, str, str | None]] = []

        def transport(method, url, headers, body, timeout):
            seen.append((method, url, headers.get("Authorization")))
            if method == "DELETE":
                return HttpResponse(status=204, headers={}, body=b"")
            return _json_resp(200, {"data": []})

        client = Vps4YouClient(api_key=FAKE_TOKEN, transport=transport)
        client.catalog.health()
        client.dns.create(7, {"type": "TXT", "name": "_acme-challenge", "data": "abc", "ttl": 60})
        client.s3.delete_bucket(2, "logs-2026")
        client.organizations.update_member(1, 2, {"role": "admin"})
        client.organizations.list_invitations(1, pending_only=True)
        client.organizations.create_invitation(1, {"email": "dev@example.com", "role": "auditor"})
        client.organizations.delete_invitation(1, 9)
        client.billing.get_protection()
        client.billing.update_protection({"notify_email": True})
        client.billing.list_auto_renewal()
        client.billing.set_auto_renewal(42, {"enabled": True})
        client.billing.delete_auto_renewal(42)
        client.billing.list_alerts()
        client.projects.create({"name": "staging"})
        client.projects.list_resources(7)
        client.projects.assign_resource(7, {"service_id": 42})
        client.projects.remove_resource(7, 42)
        client.snapshots.restore(12, "snap-1")
        client.golden_images.update(3, {"name": "ubuntu-base"})
        client.golden_images.deploy(3, {"target_service_id": 42}, dry_run=True)

        self.assertFalse(hasattr(client.organizations, "add_member"))
        self.assertIsNone(seen[0][2])
        self.assertIn(("POST", "https://vps4you.hu/api/v2/domains/7/dns", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("DELETE", "https://vps4you.hu/api/v2/s3/2/buckets/logs-2026", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("PATCH", "https://vps4you.hu/api/v2/organizations/1/members/2", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("GET", "https://vps4you.hu/api/v2/organizations/1/invitations?pending_only=true", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("POST", "https://vps4you.hu/api/v2/organizations/1/invitations", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("DELETE", "https://vps4you.hu/api/v2/organizations/1/invitations/9", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("GET", "https://vps4you.hu/api/v2/billing/protection", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("PATCH", "https://vps4you.hu/api/v2/billing/protection", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("GET", "https://vps4you.hu/api/v2/billing/auto-renewal", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("PUT", "https://vps4you.hu/api/v2/billing/auto-renewal/42", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("DELETE", "https://vps4you.hu/api/v2/billing/auto-renewal/42", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("GET", "https://vps4you.hu/api/v2/billing/alerts", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("POST", "https://vps4you.hu/api/v2/projects", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("GET", "https://vps4you.hu/api/v2/projects/7/resources", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("POST", "https://vps4you.hu/api/v2/projects/7/resources", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("DELETE", "https://vps4you.hu/api/v2/projects/7/resources/42", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("POST", "https://vps4you.hu/api/v2/vps/12/snapshots/snap-1/restore", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("PATCH", "https://vps4you.hu/api/v2/golden-images/3", f"Bearer {FAKE_TOKEN}"), seen)
        self.assertIn(("POST", "https://vps4you.hu/api/v2/golden-images/3/deploy?dry_run=true", f"Bearer {FAKE_TOKEN}"), seen)

    def test_parse_retry_after(self) -> None:
        self.assertEqual(parse_retry_after("7", 60.0), 7.0)
        self.assertEqual(parse_retry_after("999", 60.0), 60.0)
        self.assertIsNone(parse_retry_after(None, 60.0))
        self.assertIsNone(parse_retry_after("²", 60.0))

    def test_security_hardening_regressions(self) -> None:
        for bad in ("../admin", "a/../b", "a/./b", "%2e%2e", "..%2fadmin", "a\\b", "a%00b", None):
            with self.assertRaises(Vps4YouError):
                encode_segment(bad)

        handler = _SafeRedirectHandler("https://vps4you.hu/api/v2/account")
        get_req = urllib.request.Request(
            "https://vps4you.hu/api/v2/account",
            headers={"Authorization": f"Bearer {FAKE_TOKEN}", "Cookie": "sid=1", "Idempotency-Key": "idem-key-1234"},
        )
        with self.assertRaises(Vps4YouError) as ctx:
            handler.redirect_request(get_req, None, 302, "Found", {}, "http://vps4you.hu/api/v2/account")
        self.assertEqual(ctx.exception.code, "unsafe_redirect")
        with self.assertRaises(Vps4YouError):
            handler.redirect_request(get_req, None, 302, "Found", {}, "https://u:p@vps4you.hu/api/v2/account")
        cross_get = handler.redirect_request(get_req, None, 302, "Found", {}, "https://other.example.com/x")
        self.assertNotIn("Cookie", cross_get.headers)
        self.assertNotIn("Idempotency-key", cross_get.headers)
        self.assertNotIn("Idempotency-Key", cross_get.headers)

        post_req = urllib.request.Request(
            "https://vps4you.hu/api/v2/webhooks",
            data=b'{"name":"h"}',
            method="POST",
            headers={"Authorization": f"Bearer {FAKE_TOKEN}"},
        )
        with self.assertRaises(Vps4YouError) as ctx2:
            handler.redirect_request(post_req, None, 307, "Temporary Redirect", {}, "https://other.example.com/hook")
        self.assertEqual(ctx2.exception.code, "unsafe_redirect")

        delete_req = urllib.request.Request(
            "https://vps4you.hu/api/v2/vps/12",
            method="DELETE",
            headers={"Authorization": f"Bearer {FAKE_TOKEN}"},
        )
        with self.assertRaises(Vps4YouError) as ctx_del:
            handler.redirect_request(delete_req, None, 302, "Found", {}, "https://other.example.com/target")
        self.assertEqual(ctx_del.exception.code, "unsafe_redirect")

        loop_handler = _SafeRedirectHandler("https://vps4you.hu/api/v2/account")
        for i in range(5):
            r = loop_handler.redirect_request(get_req, None, 302, "Found", {}, f"https://vps4you.hu/api/v2/step{i}")
            self.assertIsNotNone(r)
        with self.assertRaises(Vps4YouError) as ctx_loop:
            loop_handler.redirect_request(get_req, None, 302, "Found", {}, "https://vps4you.hu/api/v2/step5")
        self.assertEqual(ctx_loop.exception.code, "too_many_redirects")

        local_handler = _SafeRedirectHandler("http://localhost:8080/api/v2/account")
        with self.assertRaises(Vps4YouError) as ctx_local:
            local_handler.redirect_request(
                urllib.request.Request("http://localhost:8080/api/v2/account"),
                None, 302, "Found", {}, "http://evil.example.com/x"
            )
        self.assertEqual(ctx_local.exception.code, "unsafe_redirect")

        c_3xx = Vps4YouClient(
            api_key=FAKE_TOKEN,
            transport=lambda *a: HttpResponse(status=302, headers={"Location": "https://other.example.com"}, body=b""),
        )
        with self.assertRaises(Vps4YouError) as ctx_3xx:
            c_3xx.account.get()
        self.assertEqual(ctx_3xx.exception.code, "unsafe_redirect")

        with self.assertRaises(Vps4YouError) as ctx_ua:
            Vps4YouClient(api_key=FAKE_TOKEN, user_agent="bad\r\nagent")
        self.assertEqual(ctx_ua.exception.code, "invalid_config")

        inv_calls = 0

        def t_inv(method, url, headers, body, timeout):
            nonlocal inv_calls
            inv_calls += 1
            return _json_resp(503, {"error": {"code": "down", "message": "down"}})

        c_inv = Vps4YouClient(api_key=FAKE_TOKEN, max_retries=2, transport=t_inv, sleep_fn=lambda _: None)
        with self.assertRaises(ServerError):
            c_inv.http.request("POST", "/organizations/1/invitations", body={"email": "a@example.com"}, idempotency_key="inv-key-1234")
        with self.assertRaises(ServerError):
            c_inv.http.request("POST", "/orgs/1/invitations", body={"email": "b@example.com"}, idempotency_key="inv-key-5678")
        self.assertEqual(inv_calls, 2)

        calls = 0

        def t_secret(method, url, headers, body, timeout):
            nonlocal calls
            calls += 1
            return _json_resp(503, {"error": {"code": "down", "message": f"bad {FAKE_TOKEN}", "details": {"tok": FAKE_TOKEN}}})

        c = Vps4YouClient(api_key=FAKE_TOKEN, max_retries=2, transport=t_secret, sleep_fn=lambda _: None)
        with self.assertRaises(ServerError) as ctx3:
            c.http.request("POST", "/tokens", body={"name": "ci"}, idempotency_key="tok-create-key-1")
        self.assertEqual(calls, 1)
        self.assertNotIn(FAKE_TOKEN, ctx3.exception.message)
        self.assertNotIn(FAKE_TOKEN, json.dumps(ctx3.exception.details))

        seen_auth: list[str | None] = []

        def t_public(method, url, headers, body, timeout):
            seen_auth.append(headers.get("Authorization") or headers.get("authorization"))
            return HttpResponse(status=200, headers={"Content-Type": "application/json"}, body=b"not-json")

        c_pub = Vps4YouClient(api_key=FAKE_TOKEN, transport=t_public)
        with self.assertRaises(Vps4YouError) as ctx4:
            c_pub.http.request("GET", "/health", auth=False, headers={"authorization": "Bearer leaked"})
        self.assertEqual(ctx4.exception.code, "decode_error")
        self.assertIsNone(seen_auth[0])

        with self.assertRaises(Vps4YouError):
            Vps4YouClient(api_key=FAKE_TOKEN, timeout=-1)
        with self.assertRaises(Vps4YouError):
            Vps4YouClient(api_key=FAKE_TOKEN, max_response_bytes=0)

    def test_floating_ips_and_version(self):
        from vps4you import SDK_VERSION
        self.assertEqual(SDK_VERSION, "2.2.0")
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append((method, url, json.loads(body.decode("utf-8")) if body else None))
            if method == "DELETE" and url.endswith("/14"):
                return HttpResponse(status=200, headers={"Content-Type": "application/json"}, body=b'{"deleted":true,"id":14,"quarantined":true}')
            if method == "DELETE":
                return HttpResponse(status=204, headers={}, body=b"")
            return HttpResponse(status=200, headers={"Content-Type": "application/json"}, body=b'{"data":{"id":14,"ipv4":"203.0.113.10"},"unchanged":false}')

        c = Vps4YouClient(api_key=FAKE_TOKEN, transport=transport)
        c.floating_ips.list()
        c.floating_ips.create({"label": "vip-1"}, idempotency_key="py-fip-key-1")
        c.floating_ips.get(14)
        c.floating_ips.update(14, {"label": "vip-2"})
        res = c.floating_ips.assign(14, {"target_service_id": 412346})
        self.assertFalse(res["unchanged"])
        c.floating_ips.unassign(14)
        c.floating_ips.renew(14, {"months": 2})
        q = c.floating_ips.delete(14)
        self.assertTrue(q["quarantined"])
        self.assertIsNone(c.floating_ips.delete(15))
        self.assertEqual(calls[4][2]["target_service_id"], 412346)


if __name__ == "__main__":
    unittest.main()
