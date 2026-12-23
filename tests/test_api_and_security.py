"""Unit, integration, and security regression tests for LeadNado."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

import app as leadnado_app


def _basic_headers(
    username: str,
    password: str,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}"}
    if extra:
        headers.update(extra)
    return headers


def _stripe_signature(secret: str, payload: bytes, timestamp: int | None = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    signed = f"{ts}.".encode() + payload
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


class _FakeHTTPResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._buf = BytesIO(body)

    def read(self, amt: int = -1) -> bytes:
        return self._buf.read(amt)


class _FakeHTTPSConnection:
    def __init__(self, status: int, payload: dict, expected_host: str) -> None:
        self.status = status
        self.payload = payload
        self.expected_host = expected_host
        self.calls: list[tuple[str, str, bytes, dict[str, str]]] = []

    def __call__(self, host: str, timeout: int = 10, context=None):
        assert host == self.expected_host
        self.timeout = timeout
        return self

    def request(
        self,
        method: str,
        path: str,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.calls.append((method, path, body, headers or {}))

    def getresponse(self) -> _FakeHTTPResponse:
        return _FakeHTTPResponse(self.status, json.dumps(self.payload).encode())

    def close(self) -> None:
        return None


def test_public_routes_and_security_headers(fake_db):
    client = TestClient(leadnado_app.app)

    welcome = client.get("/welcome")
    assert welcome.status_code == 200
    assert "text/html" in welcome.headers["content-type"]
    assert "<script" not in welcome.text.lower()
    assert "<style" not in welcome.text.lower()
    assert 'href="/static/styles.css"' in welcome.text
    assert 'name="description"' in welcome.text
    assert 'name="robots"' in welcome.text
    assert welcome.headers["x-content-type-options"] == "nosniff"
    assert welcome.headers["x-frame-options"] == "DENY"
    assert welcome.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in welcome.headers["content-security-policy"]
    assert "'unsafe-inline'" not in welcome.headers["content-security-policy"]
    assert welcome.headers["cross-origin-opener-policy"] == "same-origin"
    assert welcome.headers["cross-origin-resource-policy"] == "same-origin"
    assert welcome.headers["cache-control"] == "no-store"

    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "Disallow: /api/" in robots.text

    plans = client.get("/api/plans")
    assert plans.status_code == 200
    assert plans.json()["billing_enabled"] is False

    pixel = client.get("/static/pixel.js")
    assert pixel.status_code == 200
    assert pixel.headers["cross-origin-resource-policy"] == "cross-origin"

    # Dashboard HTML must not be exposed unauthenticated under /static/
    assert client.get("/static/index.html").status_code == 404
    assert client.get("/").status_code == 401

    admin_dash = client.get("/", headers=_basic_headers("admin", "test-admin-secret-value-12345"))
    assert admin_dash.status_code == 200
    assert '<script src="/static/app.js" defer></script>' in admin_dash.text
    assert '<label for="domain">' in admin_dash.text


def test_healthz_ok_and_database_unavailable(fake_db):
    client = TestClient(leadnado_app.app)
    ok = client.get("/healthz")
    assert ok.status_code == 200
    assert ok.json() == {"ok": True}

    fake_db.fail_db_error = psycopg.OperationalError("connection refused")
    down = client.get("/healthz")
    assert down.status_code == 503
    assert down.json() == {"ok": False, "detail": "Database unavailable"}


def test_unhandled_exception_does_not_leak_details(fake_db):
    client = TestClient(leadnado_app.app, raise_server_exceptions=False)
    err = RuntimeError("sensitive internal trace")
    with patch.object(leadnado_app, "site_limit", side_effect=err):
        resp = client.post(
            "/api/sites",
            json={"domain": "leak-check.example"},
            headers=_basic_headers("admin", "test-admin-secret-value-12345"),
        )
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal server error"}
    assert "sensitive internal trace" not in resp.text


def test_auth_fails_closed_when_admin_password_empty(fake_db, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    client = TestClient(leadnado_app.app)
    resp = client.get("/api/sites", headers=_basic_headers("admin", ""))
    assert resp.status_code == 401


def test_auth_rate_limit_blocks_admin_brute_force(fake_db):
    client = TestClient(leadnado_app.app)
    wrong_secret = secrets.token_hex(12)
    for _ in range(20):
        r = client.get("/api/sites", headers=_basic_headers("admin", wrong_secret))
        assert r.status_code == 401

    # 21st failed attempt triggers 429
    r21 = client.get("/api/sites", headers=_basic_headers("admin", wrong_secret))
    assert r21.status_code == 429
    assert r21.headers.get("retry-after") == "300"

    # Subsequent request with the REAL admin password from the same IP must remain blocked (429)
    r22 = client.get("/api/sites", headers=_basic_headers("admin", "test-admin-secret-value-12345"))
    assert r22.status_code == 429


def test_origin_and_sec_fetch_site_csrf_protection(fake_db):
    client = TestClient(leadnado_app.app)
    auth_hdr = _basic_headers("admin", "test-admin-secret-value-12345")

    assert (
        client.post(
            "/api/sites",
            json={"domain": "example.com"},
            headers={**auth_hdr, "Origin": "https://evil.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/sites",
            json={"domain": "example.com"},
            headers={**auth_hdr, "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/sites",
            json={"domain": "example.com"},
            headers={**auth_hdr, "Sec-Fetch-Site": "same-site"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/sites",
            json={"domain": "example.com"},
            headers={**auth_hdr, "Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        ).status_code
        == 200
    )


def test_customer_provisioning_isolation_and_quotas(fake_db, monkeypatch):
    client = TestClient(leadnado_app.app)
    admin_hdr = _basic_headers("admin", "test-admin-secret-value-12345")

    assert (
        client.post(
            "/api/admin/customers",
            json={"username": "alice", "password": secrets.token_hex(4)},
            headers=admin_hdr,
        ).status_code
        == 422
    )

    cust_pass = secrets.token_hex(16)
    assert (
        client.post(
            "/api/admin/customers",
            json={"username": "alice", "password": cust_pass},
            headers=admin_hdr,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/admin/customers",
            json={"username": "bob", "password": cust_pass},
            headers=admin_hdr,
        ).status_code
        == 201
    )

    alice_hdr = _basic_headers("alice", cust_pass)
    bob_hdr = _basic_headers("bob", cust_pass)

    # Non-admin cannot provision customers
    assert (
        client.post(
            "/api/admin/customers",
            json={"username": "charlie", "password": cust_pass},
            headers=alice_hdr,
        ).status_code
        == 403
    )

    # Invalid domain rejected
    bad_url = client.post("/api/sites", json={"domain": "https://a.com/x"}, headers=alice_hdr)
    assert bad_url.status_code == 400
    bad_dots = client.post("/api/sites", json={"domain": "a..b.com"}, headers=alice_hdr)
    assert bad_dots.status_code == 400

    # Quota of 2 sites enforced for free customer
    s1 = client.post("/api/sites", json={"domain": "alpha.example"}, headers=alice_hdr)
    assert s1.status_code == 200
    site_id = s1.json()["id"]
    s2 = client.post("/api/sites", json={"domain": "beta.example"}, headers=alice_hdr)
    assert s2.status_code == 200
    s3 = client.post("/api/sites", json={"domain": "gamma.example"}, headers=alice_hdr)
    assert s3.status_code == 409

    # Bob cannot access or delete Alice's site
    assert client.get("/api/sites", headers=bob_hdr).json() == []
    assert client.get(f"/api/stats/{site_id}", headers=bob_hdr).status_code == 404
    assert client.delete(f"/api/sites/{site_id}", headers=bob_hdr).status_code == 404

    # Active pro subscription only expands quota when ENABLE_TEST_ENTITLEMENTS=1
    fake_db.subscriptions["sub_1"] = {
        "id": "sub_1",
        "owner": "customer:alice",
        "status": "active",
        "plan": "pro",
        "event_time": 1000,
    }
    assert (
        client.post("/api/sites", json={"domain": "gamma.example"}, headers=alice_hdr).status_code
        == 409
    )
    monkeypatch.setenv("ENABLE_TEST_ENTITLEMENTS", "1")
    assert (
        client.post("/api/sites", json={"domain": "gamma.example"}, headers=alice_hdr).status_code
        == 200
    )


def test_collect_origin_gpc_payload_and_rate_limits(fake_db):
    client = TestClient(leadnado_app.app)
    admin_hdr = _basic_headers("admin", "test-admin-secret-value-12345")
    site = client.post("/api/sites", json={"domain": "tracker.example"}, headers=admin_hdr).json()
    site_id = site["id"]

    # Missing or non-HTTP(S) origin rejected
    missing_origin = client.post(f"/collect/{site_id}", json={"visitor": "v1", "path": "/"})
    assert missing_origin.status_code == 403
    assert (
        client.post(
            f"/collect/{site_id}",
            json={"visitor": "v1", "path": "/"},
            headers={"Origin": "ftp://tracker.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/collect/{site_id}",
            json={"visitor": "v1", "path": "/"},
            headers={"Origin": "https://user@tracker.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/collect/{site_id}",
            json={"visitor": "v1", "path": "/"},
            headers={"Origin": "https://wrong.example"},
        ).status_code
        == 403
    )

    # GPC and DNT return 204 without storing events
    gpc_resp = client.post(
        f"/collect/{site_id}",
        json={"visitor": "v1", "path": "/pricing"},
        headers={"Origin": "https://tracker.example", "Sec-GPC": "1"},
    )
    assert gpc_resp.status_code == 204
    assert len(fake_db.events) == 0

    dnt_resp = client.post(
        f"/collect/{site_id}",
        json={"visitor": "v1", "path": "/pricing"},
        headers={"Origin": "https://tracker.example", "DNT": "1"},
    )
    assert dnt_resp.status_code == 204
    assert len(fake_db.events) == 0

    # Oversized payload rejected
    big_body = json.dumps({"visitor": "v1", "path": "/" + "a" * 2100})
    assert (
        client.post(
            f"/collect/{site_id}",
            content=big_body,
            headers={"Origin": "https://tracker.example"},
        ).status_code
        == 413
    )

    # Invalid visitor/path rejected
    assert (
        client.post(
            f"/collect/{site_id}",
            json={"visitor": "", "path": "/"},
            headers={"Origin": "https://tracker.example"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"/collect/{site_id}",
            json={"visitor": "v1", "path": "no-leading-slash"},
            headers={"Origin": "https://tracker.example"},
        ).status_code
        == 400
    )

    # Valid event stored with query string stripped and CORS headers returned
    ok = client.post(
        f"/collect/{site_id}",
        json={"visitor": "visitor-123", "path": "/pricing?utm=secret#top"},
        headers={"Origin": "https://tracker.example"},
    )
    assert ok.status_code == 204
    assert ok.headers["access-control-allow-origin"] == "https://tracker.example"
    assert "Origin" in ok.headers["vary"]
    assert len(fake_db.events) == 1
    assert fake_db.events[0]["path"] == "/pricing"
    assert fake_db.events[0]["visitor"] != "visitor-123"

    stats = client.get(f"/api/stats/{site_id}", headers=admin_hdr).json()
    assert stats["totals"] == {"views": 1, "visitors": 1}
    assert stats["leads"][0]["score"] == 25

    # Per-site rate limit (600/min) returns 429 when exhausted
    minute = datetime.now(UTC).replace(second=0, microsecond=0)
    fake_db.collection_limits[(site_id, minute)] = leadnado_app.COLLECT_RATE_LIMIT_PER_MINUTE
    throttled = client.post(
        f"/collect/{site_id}",
        json={"visitor": "visitor-123", "path": "/about"},
        headers={"Origin": "https://tracker.example"},
    )
    assert throttled.status_code == 429


def test_contacts_campaigns_and_csv_formula_neutralization(fake_db):
    client = TestClient(leadnado_app.app)
    admin_hdr = _basic_headers("admin", "test-admin-secret-value-12345")

    assert (
        client.post(
            "/api/contacts",
            json={"email": "a@example.com", "name": "Alice", "permission_note": "     "},
            headers=admin_hdr,
        ).status_code
        == 400
    )

    payloads = [
        ("eq@example.com", "=cmd|' /C calc'!A0", "+123456"),
        ("at@example.com", " -2+3", "@SUM(1+1)"),
        ("tab@example.com", "\t=1+1", "\r\n=IMPORTXML()"),
    ]
    for email, name, note in payloads:
        resp = client.post(
            "/api/contacts",
            json={"email": email, "name": name, "permission_note": note},
            headers=admin_hdr,
        )
        assert resp.status_code == 201

    csv_resp = client.get("/api/contacts/export", headers=admin_hdr)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "'=cmd" in csv_resp.text
    assert "'+123456" in csv_resp.text
    assert "'-2+3" in csv_resp.text
    assert "'@SUM(1+1)" in csv_resp.text
    assert "'=1+1" in csv_resp.text
    assert "'=IMPORTXML()" in csv_resp.text

    # Also verify export neutralization directly on unstripped legacy DB values
    assert leadnado_app._neutralize_csv_cell(" -2+3") == "' -2+3"
    assert leadnado_app._neutralize_csv_cell("\t=1+1") == "'\t=1+1"
    assert leadnado_app._neutralize_csv_cell("\r\n=IMPORTXML()") == "'\r\n=IMPORTXML()"
    assert leadnado_app._neutralize_csv_cell("Normal Name") == "Normal Name"

    draft = client.post(
        "/api/campaigns",
        json={"subject": "Update", "body": "Hello consented readers."},
        headers=admin_hdr,
    )
    assert draft.status_code == 201
    draft_id = draft.json()["id"]
    assert len(client.get("/api/campaigns", headers=admin_hdr).json()) == 1
    assert client.delete(f"/api/campaigns/{draft_id}", headers=admin_hdr).status_code == 200


def test_retention_purge_removes_expired_records(fake_db):
    old_ts = datetime.now(UTC) - timedelta(days=31)
    recent_ts = datetime.now(UTC) - timedelta(days=1)
    fake_db.events = [
        {"id": 1, "site": "s1", "visitor": "v1", "path": "/old", "created": old_ts},
        {"id": 2, "site": "s1", "visitor": "v1", "path": "/new", "created": recent_ts},
    ]
    now = datetime.now(UTC)
    fake_db.auth_limits = {
        "expired": {"bucket": "expired", "hits": 5, "expires": now - timedelta(minutes=1)},
        "active": {"bucket": "active", "hits": 2, "expires": now + timedelta(minutes=4)},
    }
    leadnado_app.purge()
    assert [e["path"] for e in fake_db.events] == ["/new"]
    assert list(fake_db.auth_limits.keys()) == ["active"]


def test_ai_draft_and_newline_join(fake_db, monkeypatch):
    client = TestClient(leadnado_app.app)
    admin_hdr = _basic_headers("admin", "test-admin-secret-value-12345")
    unconfigured = client.post("/api/ai/draft", json={"brief": "Follow up"}, headers=admin_hdr)
    assert unconfigured.status_code == 503

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake-key")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-test")

    fake_conn = _FakeHTTPSConnection(
        200,
        {
            "output": [
                {
                    "content": [
                        {"type": "output_text", "text": "Subject: Hello"},
                        {"type": "output_text", "text": "Body line"},
                    ]
                }
            ]
        },
        expected_host="api.openai.com",
    )
    with patch.object(leadnado_app.http.client, "HTTPSConnection", fake_conn):
        resp = client.post(
            "/api/ai/draft",
            json={"brief": "Permission-based follow-up"},
            headers=admin_hdr,
        )
    assert resp.status_code == 200
    assert resp.json() == {"draft": "Subject: Hello\nBody line", "requires_review": True}


def test_stripe_checkout_and_webhook_security(fake_db, monkeypatch):
    client = TestClient(leadnado_app.app)
    admin_hdr = _basic_headers("admin", "test-admin-secret-value-12345")
    cust_pass = secrets.token_hex(16)
    client.post(
        "/api/admin/customers",
        json={"username": "stripe-user", "password": cust_pass},
        headers=admin_hdr,
    )
    cust_hdr = _basic_headers("stripe-user", cust_pass)

    admin_checkout = client.post(
        "/api/billing/checkout",
        json={"plan": "pro"},
        headers=admin_hdr,
    )
    assert admin_checkout.status_code == 403
    bad_plan = client.post(
        "/api/billing/checkout",
        json={"plan": "enterprise"},
        headers=cust_hdr,
    )
    assert bad_plan.status_code == 422

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    monkeypatch.setenv("STRIPE_PRICE_PRO", "price_test_pro")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://leadnado.example")

    fake_conn = _FakeHTTPSConnection(
        200,
        {"url": "https://checkout.stripe.com/c/pay/cs_test_123"},
        expected_host="api.stripe.com",
    )
    with patch.object(leadnado_app.http.client, "HTTPSConnection", fake_conn):
        checkout = client.post("/api/billing/checkout", json={"plan": "pro"}, headers=cust_hdr)
    assert checkout.status_code == 200
    assert checkout.json()["test_mode"] is True

    webhook_key = secrets.token_hex(16)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", webhook_key)

    live_payload = json.dumps(
        {
            "id": "evt_live",
            "type": "checkout.session.completed",
            "livemode": True,
            "data": {"object": {"id": "cs_1"}},
        }
    ).encode()
    assert (
        client.post(
            "/api/billing/webhook",
            content=live_payload,
            headers={"stripe-signature": _stripe_signature(webhook_key, live_payload)},
        ).status_code
        == 400
    )

    expired_payload = json.dumps({"id": "evt_old", "type": "ping", "livemode": False}).encode()
    expired_sig = _stripe_signature(webhook_key, expired_payload, timestamp=1000)
    assert (
        client.post(
            "/api/billing/webhook",
            content=expired_payload,
            headers={"stripe-signature": expired_sig},
        ).status_code
        == 400
    )

    assert (
        client.post(
            "/api/billing/webhook",
            content=expired_payload,
            headers={"stripe-signature": f"t={int(time.time())},v1=deadbeef"},
        ).status_code
        == 400
    )

    sub_created = json.dumps(
        {
            "id": "evt_sub_1",
            "type": "customer.subscription.created",
            "livemode": False,
            "created": 2000,
            "data": {
                "object": {
                    "id": "sub_stripe_1",
                    "status": "active",
                    "metadata": {"owner": "customer:stripe-user", "plan": "pro"},
                }
            },
        }
    ).encode()
    r_sub = client.post(
        "/api/billing/webhook",
        content=sub_created,
        headers={"stripe-signature": _stripe_signature(webhook_key, sub_created)},
    )
    assert r_sub.status_code == 200
    assert fake_db.subscriptions["sub_stripe_1"]["status"] == "active"

    # Same-second subscription deletion must update state properly
    sub_deleted = json.dumps(
        {
            "id": "evt_sub_2",
            "type": "customer.subscription.deleted",
            "livemode": False,
            "created": 2000,
            "data": {
                "object": {
                    "id": "sub_stripe_1",
                    "status": "active",
                    "metadata": {"owner": "customer:stripe-user", "plan": "pro"},
                }
            },
        }
    ).encode()
    r_del = client.post(
        "/api/billing/webhook",
        content=sub_deleted,
        headers={"stripe-signature": _stripe_signature(webhook_key, sub_deleted)},
    )
    assert r_del.status_code == 200
    assert fake_db.subscriptions["sub_stripe_1"]["status"] == "canceled"

    status_resp = client.get("/api/billing/status", headers=cust_hdr)
    assert status_resp.status_code == 200
    assert status_resp.json()["subscriptions"][0]["status"] == "canceled"
