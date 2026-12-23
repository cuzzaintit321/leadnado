"""LeadNado web application and API server."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import http.client
import io
import json
import logging
import os
import re
import secrets
import ssl
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode, urlsplit

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger("leadnado")
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
PAGES_DIR = BASE_DIR / "pages"

AUTH_MAX_FAILURES = 20
COLLECT_MAX_BYTES = 2048
WEBHOOK_MAX_BYTES = 262_144
OUTBOUND_MAX_BYTES = 1_048_576
COLLECT_RATE_LIMIT_PER_MINUTE = 600
PLAN_LIMITS: dict[str, int] = {"pro": 10, "business": 50, "agency": 200}

CSP_POLICY = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'"
)

DUMMY_SCRYPT_SALT = bytes(16)
DUMMY_SCRYPT_DIGEST = "0" * 64

HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
SITE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")

_pool: ConnectionPool | None = None
security = HTTPBasic()


def _get_database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


def _get_admin_password() -> str:
    return os.environ.get("ADMIN_PASSWORD", "")


def _get_admin_user() -> str:
    return os.getenv("ADMIN_USER", "admin")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _neutralize_csv_cell(value: str) -> str:
    if value.lstrip(" ").startswith(CSV_FORMULA_PREFIXES) or value.lstrip().startswith(
        ("=", "+", "-", "@")
    ):
        return "'" + value
    return value


@contextmanager
def db() -> Iterator[psycopg.Connection]:
    """Yield a PostgreSQL connection with transaction commit/rollback semantics."""
    if _pool is not None:
        with _pool.connection() as conn:
            yield conn
        return

    dsn = _get_database_url()
    if not dsn:
        raise RuntimeError("DATABASE_URL is not configured")

    with psycopg.connect(
        dsn,
        row_factory=dict_row,
        connect_timeout=5,
        options="-c statement_timeout=5000",
    ) as conn:
        yield conn


def init_schema(conn: psycopg.Connection) -> None:
    """Create or migrate required application tables and indexes."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sites (id text PRIMARY KEY, domain text UNIQUE NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
        "site text REFERENCES sites(id) ON DELETE CASCADE, "
        "visitor text NOT NULL, "
        "path text NOT NULL, "
        "created timestamptz DEFAULT now())"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS customers ("
        "username text PRIMARY KEY, salt text NOT NULL, password_hash text NOT NULL)"
    )
    conn.execute("ALTER TABLE sites ADD COLUMN IF NOT EXISTS owner text NOT NULL DEFAULT 'admin'")
    conn.execute("ALTER TABLE sites DROP CONSTRAINT IF EXISTS sites_domain_key")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS sites_owner_domain ON sites(owner,domain)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS contacts ("
        "id text PRIMARY KEY, owner text NOT NULL, email text NOT NULL, "
        "name text NOT NULL, permission_note text NOT NULL, "
        "created timestamptz DEFAULT now(), UNIQUE(owner,email))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS campaign_drafts ("
        "id text PRIMARY KEY, owner text NOT NULL, subject text NOT NULL, "
        "body text NOT NULL, created timestamptz DEFAULT now())"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS auth_limits ("
        "bucket text PRIMARY KEY, hits integer NOT NULL, expires timestamptz NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS billing_events ("
        "id text PRIMARY KEY, event_type text NOT NULL, received timestamptz DEFAULT now())"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS billing_checkouts ("
        "session_id text PRIMARY KEY, owner text NOT NULL, "
        "payment_status text NOT NULL, received timestamptz DEFAULT now())"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS subscriptions ("
        "id text PRIMARY KEY, owner text NOT NULL, status text NOT NULL, "
        "plan text NOT NULL, event_time bigint NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS events_site_time ON events(site,created)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS collection_limits ("
        "site text REFERENCES sites(id) ON DELETE CASCADE, "
        "minute timestamptz, hits integer NOT NULL, PRIMARY KEY(site,minute))"
    )


def purge() -> None:
    """Remove expired analytics events and rate-limit windows."""
    with db() as conn:
        conn.execute("DELETE FROM events WHERE created < now() - interval '30 days'")
        conn.execute("DELETE FROM auth_limits WHERE expires < now()")
        conn.execute("DELETE FROM collection_limits WHERE minute < now() - interval '1 hour'")


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Initialize DB pool/schema, schedule retention cleanup, and shut down gracefully."""
    global _pool
    dsn = _get_database_url()
    admin_password = _get_admin_password()
    if not dsn or not admin_password:
        raise RuntimeError("DATABASE_URL and ADMIN_PASSWORD must be non-empty")

    pool = ConnectionPool(
        dsn,
        min_size=1,
        max_size=20,
        timeout=5.0,
        max_lifetime=1800.0,
        max_idle=300.0,
        open=False,
        kwargs={
            "row_factory": dict_row,
            "connect_timeout": 5,
            "options": "-c statement_timeout=5000",
        },
    )
    pool.open(wait=True, timeout=10.0)
    _pool = pool

    with db() as conn:
        init_schema(conn)

    async def cleanup_loop() -> None:
        while True:
            try:
                await run_in_threadpool(purge)
            except Exception:
                logger.exception("Retention cleanup failed")
            await asyncio.sleep(3600)

    cleanup_task = asyncio.create_task(cleanup_loop())
    logger.info("LeadNado started")
    try:
        yield
    finally:
        cleanup_task.cancel()
        await asyncio.gather(cleanup_task, return_exceptions=True)
        _pool = None
        pool.close(timeout=10.0)
        logger.info("LeadNado stopped")


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(psycopg.Error)
@app.exception_handler(PoolTimeout)
async def database_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.warning(
        "Database error handling %s %s: %s",
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse({"detail": "Database temporarily unavailable"}, status_code=503)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error handling %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


@app.middleware("http")
async def security_headers_and_origin(request: Request, call_next) -> Response:
    """Enforce CSRF origin checks on protected API writes and attach security headers."""
    path = request.url.path
    if (
        request.method in ("POST", "PUT", "PATCH", "DELETE")
        and path.startswith("/api/")
        and path != "/api/billing/webhook"
    ):
        origin = request.headers.get("origin")
        host = request.headers.get("host", "").strip()
        sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
        if sec_fetch_site in ("cross-site", "same-site") or (
            origin is not None
            and (not host or origin.strip() not in (f"https://{host}", f"http://{host}"))
        ):
            return Response("Cross-origin request denied", status_code=403)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = CSP_POLICY
    response.headers["Permissions-Policy"] = (
        "geolocation=(), microphone=(), camera=(), payment=(), usb=()"
    )
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"

    if path == "/static/pixel.js" or path.startswith("/collect/"):
        response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    else:
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"

    if not path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    elif "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "public, max-age=300"

    return response


@app.get("/healthz")
def health() -> Response:
    """Check database connectivity for readiness probes."""
    try:
        with db() as conn:
            conn.execute("SELECT 1")
        return JSONResponse({"ok": True}, status_code=200)
    except (psycopg.Error, PoolTimeout, RuntimeError):
        logger.warning("Health check failed")
        return JSONResponse({"ok": False, "detail": "Database unavailable"}, status_code=503)


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> str:
    """Return crawl directives keeping API and authenticated routes unindexed."""
    return "User-agent: *\nAllow: /welcome\nDisallow: /api/\n"


def _verify_customer_password(password: str, row: dict[str, Any] | None) -> bool:
    if row is None:
        hashlib.scrypt(password.encode(), salt=DUMMY_SCRYPT_SALT, n=16384, r=8, p=1)
        hmac.compare_digest(DUMMY_SCRYPT_DIGEST, DUMMY_SCRYPT_DIGEST)
        return False

    digest = hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(row["salt"]),
        n=16384,
        r=8,
        p=1,
    ).hex()
    return hmac.compare_digest(digest, row["password_hash"])


def auth(
    request: Request,
    credentials: Annotated[HTTPBasicCredentials, Depends(security)],
) -> str:
    """Authenticate admin or provisioned customer accounts with per-IP brute-force throttling."""
    if len(credentials.password) > 256 or len(credentials.username) > 128:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )

    client_host = request.client.host if request.client else "unknown"
    bucket = hashlib.sha256(client_host.encode()).hexdigest()
    admin_user = _get_admin_user()
    admin_password = _get_admin_password()

    rate_limited = False
    authenticated_owner: str | None = None

    with db() as conn:
        blocked = conn.execute(
            "SELECT 1 FROM auth_limits WHERE bucket=%s AND hits>%s AND expires>now()",
            (bucket, AUTH_MAX_FAILURES),
        ).fetchone()
        if blocked:
            rate_limited = True
        elif (
            admin_password
            and credentials.username == admin_user
            and hmac.compare_digest(credentials.password.encode(), admin_password.encode())
        ):
            authenticated_owner = "admin"
        else:
            row = conn.execute(
                "SELECT salt, password_hash FROM customers WHERE username=%s",
                (credentials.username,),
            ).fetchone()
            if _verify_customer_password(credentials.password, row):
                authenticated_owner = f"customer:{credentials.username}"
            else:
                attempt = conn.execute(
                    "INSERT INTO auth_limits VALUES (%s, 1, now() + interval '5 minutes') "
                    "ON CONFLICT(bucket) DO UPDATE SET "
                    "hits = CASE WHEN auth_limits.expires < now() THEN 1 "
                    "ELSE auth_limits.hits + 1 END, "
                    "expires = CASE WHEN auth_limits.expires < now() THEN excluded.expires "
                    "ELSE auth_limits.expires END "
                    "RETURNING hits",
                    (bucket,),
                ).fetchone()
                if attempt and attempt["hits"] > AUTH_MAX_FAILURES:
                    rate_limited = True

    if rate_limited:
        raise HTTPException(
            status_code=429,
            detail="Too many failed attempts",
            headers={"Retry-After": "300"},
        )
    if authenticated_owner is None:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )
    return authenticated_owner


class Customer(BaseModel):
    username: str = Field(min_length=3, max_length=128, pattern=r"^[a-zA-Z0-9_.@-]+$")
    password: str = Field(min_length=16, max_length=256)


@app.post("/api/admin/customers", status_code=201)
def provision(customer: Customer, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Provision a new isolated customer account (admin only)."""
    if owner != "admin":
        raise HTTPException(status_code=403, detail="Forbidden")
    if customer.username == _get_admin_user():
        raise HTTPException(status_code=409, detail="Customer already exists")

    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(
        customer.password.encode(),
        salt=bytes.fromhex(salt),
        n=16384,
        r=8,
        p=1,
    ).hex()
    with db() as conn:
        row = conn.execute(
            "INSERT INTO customers VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING username",
            (customer.username, salt, digest),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=409, detail="Customer already exists")
    return row


def site_limit(conn: psycopg.Connection, owner: str) -> int:
    """Resolve the active site quota for the given account owner."""
    if owner == "admin":
        return 1000
    if os.getenv("ENABLE_TEST_ENTITLEMENTS") != "1":
        return 2
    rows = conn.execute(
        "SELECT plan FROM subscriptions WHERE owner=%s AND status IN ('active','trialing')",
        (owner,),
    ).fetchall()
    return max([2] + [PLAN_LIMITS.get(row["plan"], 2) for row in rows])


def require_site(conn: psycopg.Connection, site: str, owner: str) -> None:
    """Ensure the requested site exists and belongs to the authenticated owner."""
    if not conn.execute(
        "SELECT id FROM sites WHERE id=%s AND owner=%s",
        (site, owner),
    ).fetchone():
        raise HTTPException(status_code=404, detail="Site not found")


@app.get("/welcome", response_class=HTMLResponse)
def welcome() -> str:
    """Serve the public product preview page."""
    return (PAGES_DIR / "landing.html").read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
def home() -> str:
    """Serve the authenticated analytics and CRM dashboard."""
    return (PAGES_DIR / "index.html").read_text(encoding="utf-8")


class Site(BaseModel):
    domain: str = Field(max_length=253)


@app.post("/api/sites")
def add_site(site: Site, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Register a website domain under the authenticated owner's quota."""
    domain = site.domain.strip().lower()
    if not HOSTNAME_RE.fullmatch(domain):
        raise HTTPException(status_code=400, detail="Enter a hostname only")

    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (owner,))
        existing = conn.execute(
            "SELECT id FROM sites WHERE owner=%s AND domain=%s",
            (owner, domain),
        ).fetchone()
        if not existing:
            count = conn.execute(
                "SELECT count(*) AS n FROM sites WHERE owner=%s",
                (owner,),
            ).fetchone()["n"]
            if count >= site_limit(conn, owner):
                raise HTTPException(status_code=409, detail="Website plan limit reached")
        return conn.execute(
            "INSERT INTO sites(id,domain,owner) VALUES (%s,%s,%s) "
            "ON CONFLICT(owner,domain) DO UPDATE SET domain=excluded.domain RETURNING id,domain",
            (secrets.token_urlsafe(24), domain, owner),
        ).fetchone()


@app.get("/api/sites")
def list_sites(owner: Annotated[str, Depends(auth)]) -> list[dict[str, Any]]:
    """List websites belonging to the authenticated owner."""
    with db() as conn:
        return conn.execute(
            "SELECT id,domain FROM sites WHERE owner=%s ORDER BY domain",
            (owner,),
        ).fetchall()


@app.get("/api/stats/{site}")
def stats(site: str, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Return 7-day engagement metrics and recent page views for a site."""
    if not SITE_ID_RE.fullmatch(site):
        raise HTTPException(status_code=404, detail="Site not found")
    with db() as conn:
        require_site(conn, site, owner)
        totals = conn.execute(
            "SELECT count(*) AS views, count(DISTINCT visitor) AS visitors "
            "FROM events WHERE site=%s AND created > now() - interval '7 days'",
            (site,),
        ).fetchone()
        recent = conn.execute(
            "SELECT path, created, visitor FROM events "
            "WHERE site=%s ORDER BY created DESC LIMIT 50",
            (site,),
        ).fetchall()
        leads = conn.execute(
            "SELECT visitor, count(*) AS views, "
            "least(100, count(*)*5 + count(*) FILTER (WHERE path LIKE '%%pricing%%')*20) AS score "
            "FROM events WHERE site=%s AND created > now() - interval '7 days' "
            "GROUP BY visitor ORDER BY score DESC LIMIT 20",
            (site,),
        ).fetchall()
    return {"totals": totals, "recent": recent, "leads": leads}


@app.delete("/api/sites/{site}")
def delete_site(site: str, owner: Annotated[str, Depends(auth)]) -> dict[str, bool]:
    """Delete a website and cascade-delete all associated events and rate counters."""
    if not SITE_ID_RE.fullmatch(site):
        raise HTTPException(status_code=404, detail="Site not found")
    with db() as conn:
        require_site(conn, site, owner)
        conn.execute("DELETE FROM sites WHERE id=%s AND owner=%s", (site, owner))
    return {"ok": True}


@app.post("/collect/{site}")
async def collect(site: str, request: Request) -> Response:
    """Ingest a consent-triggered browser page view event."""
    if not SITE_ID_RE.fullmatch(site):
        return Response(status_code=403)

    origin = request.headers.get("origin", "").strip()
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return Response(status_code=400)

    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        return Response(status_code=403)

    if request.headers.get("sec-gpc") == "1" or request.headers.get("dnt") == "1":
        return Response(status_code=204)

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > COLLECT_MAX_BYTES:
            return Response(status_code=413)

    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            return Response(status_code=400)
        visitor = data["visitor"]
        path = data["path"]
        if (
            not isinstance(visitor, str)
            or not visitor
            or len(visitor) > 64
            or _has_control_chars(visitor)
            or not isinstance(path, str)
            or not path.startswith("/")
            or len(path) > 512
            or _has_control_chars(path)
        ):
            return Response(status_code=400)
    except (ValueError, KeyError, TypeError):
        return Response(status_code=400)

    host = parsed.hostname.lower()
    return await run_in_threadpool(store_event, site, host, origin, visitor, path)


def store_event(site: str, host: str, origin: str, visitor: str, path: str) -> Response:
    """Validate site ownership against Origin, apply rate limit, and store event."""
    with db() as conn:
        row = conn.execute("SELECT domain FROM sites WHERE id=%s", (site,)).fetchone()
        if not row or host != row["domain"]:
            return Response(status_code=403)
        limit = conn.execute(
            "INSERT INTO collection_limits VALUES (%s, date_trunc('minute', now()), 1) "
            "ON CONFLICT(site, minute) DO UPDATE SET hits = collection_limits.hits + 1 "
            "WHERE collection_limits.hits < %s RETURNING hits",
            (site, COLLECT_RATE_LIMIT_PER_MINUTE),
        ).fetchone()
        if not limit:
            return Response(status_code=429)
        visitor_hash = hashlib.sha256((site + visitor).encode()).hexdigest()[:16]
        clean_path = path.split("?", 1)[0].split("#", 1)[0]
        conn.execute(
            "INSERT INTO events(site, visitor, path) VALUES (%s,%s,%s)",
            (site, visitor_hash, clean_path),
        )
    return Response(
        status_code=204,
        headers={"Access-Control-Allow-Origin": origin, "Vary": "Origin"},
    )


class Contact(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(max_length=200)
    permission_note: str = Field(min_length=5, max_length=1000)


@app.post("/api/contacts", status_code=201)
def add_contact(contact: Contact, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Store a consent-documented CRM contact scoped to the authenticated owner."""
    email = contact.email.strip().lower()
    name = contact.name.strip()
    permission_note = contact.permission_note.strip()

    if (
        not EMAIL_RE.fullmatch(email)
        or ".." in email
        or _has_control_chars(email)
        or _has_control_chars(name)
    ):
        raise HTTPException(status_code=400, detail="Invalid email")
    if len(permission_note) < 5 or _has_control_chars(permission_note):
        raise HTTPException(status_code=400, detail="Valid permission source required")

    with db() as conn:
        row = conn.execute(
            "INSERT INTO contacts(id, owner, email, name, permission_note) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT(owner,email) DO NOTHING "
            "RETURNING id, email, name, permission_note",
            (secrets.token_urlsafe(24), owner, email, name, permission_note),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=409, detail="Contact already exists")
    return row


@app.get("/api/contacts")
def list_contacts(owner: Annotated[str, Depends(auth)]) -> list[dict[str, Any]]:
    """List contacts belonging to the authenticated owner."""
    with db() as conn:
        return conn.execute(
            "SELECT id, email, name, permission_note, created FROM contacts "
            "WHERE owner=%s ORDER BY created DESC LIMIT 1000",
            (owner,),
        ).fetchall()


@app.delete("/api/contacts/{contact}")
def delete_contact(contact: str, owner: Annotated[str, Depends(auth)]) -> dict[str, bool]:
    """Delete a contact belonging to the authenticated owner."""
    with db() as conn:
        if not conn.execute(
            "DELETE FROM contacts WHERE id=%s AND owner=%s RETURNING id",
            (contact, owner),
        ).fetchone():
            raise HTTPException(status_code=404, detail="Contact not found")
    return {"ok": True}


class Draft(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)


@app.post("/api/campaigns", status_code=201)
def create_draft(draft: Draft, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Save a campaign draft for human review (no delivery is performed)."""
    subject = draft.subject.strip()
    body = draft.body.strip()
    if not subject or not body:
        raise HTTPException(status_code=400, detail="Subject and message are required")
    with db() as conn:
        return conn.execute(
            "INSERT INTO campaign_drafts(id, owner, subject, body) "
            "VALUES (%s,%s,%s,%s) RETURNING id, subject, body, created",
            (secrets.token_urlsafe(24), owner, subject, body),
        ).fetchone()


@app.get("/api/campaigns")
def list_drafts(owner: Annotated[str, Depends(auth)]) -> list[dict[str, Any]]:
    """List saved campaign drafts belonging to the authenticated owner."""
    with db() as conn:
        return conn.execute(
            "SELECT id, subject, body, created FROM campaign_drafts "
            "WHERE owner=%s ORDER BY created DESC LIMIT 100",
            (owner,),
        ).fetchall()


@app.delete("/api/campaigns/{draft}")
def delete_draft(draft: str, owner: Annotated[str, Depends(auth)]) -> dict[str, bool]:
    """Delete a campaign draft belonging to the authenticated owner."""
    with db() as conn:
        if not conn.execute(
            "DELETE FROM campaign_drafts WHERE id=%s AND owner=%s RETURNING id",
            (draft, owner),
        ).fetchone():
            raise HTTPException(status_code=404, detail="Draft not found")
    return {"ok": True}


@app.get("/api/integrations")
def integrations(owner: Annotated[str, Depends(auth)]) -> dict[str, bool]:
    """Report active optional integration flags for the authenticated UI."""
    return {
        "ai_configured": bool(os.getenv("OPENAI_API_KEY") and os.getenv("OPENAI_MODEL")),
        "billing_enabled": False,
        "email_delivery_enabled": False,
        "enrichment_enabled": False,
    }


def _https_post(
    host: str,
    path: str,
    body: bytes,
    headers: dict[str, str],
    timeout: int,
    error_detail: str,
) -> dict[str, Any]:
    """Perform a direct TLS HTTPS POST without redirects or alternate URI schemes."""
    ctx = ssl.create_default_context()
    try:
        with closing(http.client.HTTPSConnection(host, timeout=timeout, context=ctx)) as conn:
            conn.request("POST", path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read(OUTBOUND_MAX_BYTES + 1)
            if len(raw) > OUTBOUND_MAX_BYTES or response.status < 200 or response.status >= 300:
                raise HTTPException(status_code=502, detail=error_detail)
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise HTTPException(status_code=502, detail=error_detail)
            return parsed
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Outbound HTTPS request to %s failed: %s", host, type(exc).__name__)
        raise HTTPException(status_code=502, detail=error_detail) from exc


class DraftPrompt(BaseModel):
    brief: str = Field(min_length=5, max_length=2000)


@app.post("/api/ai/draft")
def ai_draft(prompt: DraftPrompt, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Generate a campaign email draft via OpenAI Responses API (admin only)."""
    key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_MODEL", "").strip()
    if not key or not model:
        raise HTTPException(status_code=503, detail="AI integration not configured")
    if owner != "admin":
        raise HTTPException(status_code=403, detail="AI is restricted to administrator during beta")

    brief = prompt.brief.strip()
    if len(brief) < 5:
        raise HTTPException(status_code=400, detail="Brief must be at least 5 characters")

    payload = {
        "model": model,
        "input": brief,
        "instructions": (
            "Draft a permission-based marketing email for human review. "
            "Do not invent claims or imply a prior relationship. Return subject and body."
        ),
        "max_output_tokens": 600,
        "store": False,
    }
    result = _https_post(
        "api.openai.com",
        "/v1/responses",
        json.dumps(payload).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        timeout=30,
        error_detail="AI provider request failed",
    )
    draft = "\n".join(
        part.get("text", "")
        for item in result.get("output", [])
        if isinstance(item, dict)
        for part in item.get("content", [])
        if isinstance(part, dict) and part.get("type") == "output_text"
    ).strip()
    if not draft:
        raise HTTPException(status_code=502, detail="No draft returned")
    return {"draft": draft, "requires_review": True}


@app.get("/api/plans")
def plans() -> dict[str, Any]:
    """Return preview plan tiers (production billing disabled)."""
    return {
        "billing_enabled": False,
        "plans": [
            {"name": "Free", "monthly_usd": 0},
            {"name": "Pro", "monthly_usd": 29},
            {"name": "Business", "monthly_usd": 79},
            {"name": "Agency", "monthly_usd": 199},
        ],
        "preview": True,
    }


class CheckoutRequest(BaseModel):
    plan: Literal["pro", "business", "agency"]


@app.post("/api/billing/checkout")
def checkout(data: CheckoutRequest, owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Create a Stripe test-mode subscription checkout session for a customer account."""
    if owner == "admin":
        raise HTTPException(status_code=403, detail="Customer account required")

    key = os.getenv("STRIPE_SECRET_KEY", "").strip()
    base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    parsed_base = urlsplit(base)
    prices = {p: os.getenv(f"STRIPE_PRICE_{p.upper()}", "").strip() for p in PLAN_LIMITS}
    price = prices.get(data.plan, "")

    if (
        not key.startswith("sk_test_")
        or parsed_base.scheme != "https"
        or not parsed_base.hostname
        or not price
    ):
        raise HTTPException(status_code=503, detail="Test billing not configured")

    fields = {
        "mode": "subscription",
        "line_items[0][price]": price,
        "line_items[0][quantity]": "1",
        "client_reference_id": owner,
        "subscription_data[metadata][owner]": owner,
        "subscription_data[metadata][plan]": data.plan,
        "success_url": f"{base}/welcome?checkout=complete",
        "cancel_url": f"{base}/welcome?checkout=cancelled",
    }
    result = _https_post(
        "api.stripe.com",
        "/v1/checkout/sessions",
        urlencode(fields).encode(),
        {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        timeout=15,
        error_detail="Billing provider unavailable",
    )
    checkout_url = result.get("url")
    if not isinstance(checkout_url, str) or not checkout_url.startswith("https://"):
        raise HTTPException(status_code=502, detail="Billing provider unavailable")
    return {"url": checkout_url, "test_mode": True}


@app.post("/api/billing/webhook")
async def stripe_webhook(request: Request) -> dict[str, bool]:
    """Verify Stripe test-mode webhook signatures and persist idempotent billing events."""
    secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Webhook not configured")

    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > WEBHOOK_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Payload too large")

    try:
        sig_header = request.headers.get("stripe-signature", "")
        fields = [part.split("=", 1) for part in sig_header.split(",") if "=" in part]
        t_str = next(v.strip() for k, v in fields if k.strip() == "t")
        if not t_str.isdigit():
            raise ValueError("Invalid timestamp")
        timestamp = int(t_str)
        signatures = [v.strip() for k, v in fields if k.strip() == "v1"]
        if not signatures:
            raise ValueError("Missing v1 signature")

        signed_payload = f"{timestamp}.".encode() + bytes(raw)
        expected = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
        if abs(time.time() - timestamp) > 300 or not any(
            hmac.compare_digest(expected, sig) for sig in signatures
        ):
            raise ValueError("Signature mismatch")

        event = json.loads(raw)
        if not isinstance(event, dict) or event.get("livemode") is not False:
            raise ValueError("Live events rejected")
        event_id = event["id"]
        event_type = event["type"]
        if (
            not isinstance(event_id, str)
            or not event_id
            or not isinstance(event_type, str)
            or not event_type
        ):
            raise ValueError("Invalid event identifiers")
    except (ValueError, KeyError, TypeError, StopIteration) as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook") from exc

    return await run_in_threadpool(record_billing_event, event_id, event_type, event)


def record_billing_event(event_id: str, event_type: str, event: dict[str, Any]) -> dict[str, bool]:
    """Persist verified Stripe test-mode billing events idempotently."""
    with db() as conn:
        row = conn.execute(
            "INSERT INTO billing_events(id,event_type) VALUES (%s,%s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (event_id, event_type),
        ).fetchone()
        data = event.get("data")
        obj = data.get("object") if isinstance(data, dict) else None

        if row and isinstance(obj, dict) and isinstance(obj.get("id"), str):
            if event_type == "checkout.session.completed":
                owner = obj.get("client_reference_id", "")
                if (
                    isinstance(owner, str)
                    and owner.startswith("customer:")
                    and conn.execute(
                        "SELECT 1 FROM customers WHERE username=%s",
                        (owner[9:],),
                    ).fetchone()
                ):
                    conn.execute(
                        "INSERT INTO billing_checkouts(session_id, owner, payment_status) "
                        "VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                        (obj["id"], owner, str(obj.get("payment_status", "unknown"))),
                    )
            elif event_type in (
                "customer.subscription.created",
                "customer.subscription.updated",
                "customer.subscription.deleted",
            ):
                metadata = obj.get("metadata")
                if isinstance(metadata, dict):
                    owner = metadata.get("owner", "")
                    plan = metadata.get("plan", "")
                    created_ts = event.get("created")
                    if (
                        isinstance(owner, str)
                        and owner.startswith("customer:")
                        and plan in PLAN_LIMITS
                        and isinstance(created_ts, int)
                        and conn.execute(
                            "SELECT 1 FROM customers WHERE username=%s",
                            (owner[9:],),
                        ).fetchone()
                    ):
                        status = (
                            "canceled"
                            if event_type.endswith(".deleted")
                            else str(obj.get("status", "unknown"))
                        )
                        conn.execute(
                            "INSERT INTO subscriptions VALUES (%s,%s,%s,%s,%s) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "status=excluded.status, plan=excluded.plan, "
                            "event_time=excluded.event_time "
                            "WHERE subscriptions.owner=excluded.owner "
                            "AND subscriptions.event_time<=excluded.event_time",
                            (obj["id"], owner, status, plan, created_ts),
                        )
    return {"received": True}


@app.get("/api/billing/status")
def billing_status(owner: Annotated[str, Depends(auth)]) -> dict[str, Any]:
    """Return test checkout receipts and subscription status for the authenticated owner."""
    with db() as conn:
        rows = conn.execute(
            "SELECT session_id, payment_status, received FROM billing_checkouts "
            "WHERE owner=%s ORDER BY received DESC LIMIT 10",
            (owner,),
        ).fetchall()
        subscriptions = conn.execute(
            "SELECT id, status, plan FROM subscriptions WHERE owner=%s ORDER BY event_time DESC",
            (owner,),
        ).fetchall()
    return {
        "test_mode": True,
        "checkouts": rows,
        "subscriptions": subscriptions,
        "paid_entitlements_enabled": os.getenv("ENABLE_TEST_ENTITLEMENTS") == "1",
    }


@app.get("/api/contacts/export")
def export_contacts(owner: Annotated[str, Depends(auth)]) -> Response:
    """Export owner-scoped contacts as CSV with spreadsheet formula neutralization."""
    with db() as conn:
        rows = conn.execute(
            "SELECT email, name, permission_note FROM contacts "
            "WHERE owner=%s ORDER BY created DESC",
            (owner,),
        ).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["email", "name", "permission_note"])
    for row in rows:
        writer.writerow(
            [
                _neutralize_csv_cell(row["email"]),
                _neutralize_csv_cell(row["name"]),
                _neutralize_csv_cell(row["permission_note"]),
            ]
        )
    return Response(
        output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="leadnado-contacts.csv"'},
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
