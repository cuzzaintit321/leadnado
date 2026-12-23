"""Shared in-memory database test fixtures for LeadNado."""

from __future__ import annotations

import copy
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest


class FakeResult:
    """Minimal psycopg cursor result wrapper for unit tests."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []

    def fetchone(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._rows[0]) if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._rows)


class FakeState:
    """In-memory relational state matching app.py PostgreSQL schema."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.sites: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.customers: dict[str, dict[str, Any]] = {}
        self.contacts: dict[str, dict[str, Any]] = {}
        self.campaign_drafts: dict[str, dict[str, Any]] = {}
        self.auth_limits: dict[str, dict[str, Any]] = {}
        self.collection_limits: dict[tuple[str, datetime], int] = {}
        self.billing_events: dict[str, dict[str, Any]] = {}
        self.billing_checkouts: dict[str, dict[str, Any]] = {}
        self.subscriptions: dict[str, dict[str, Any]] = {}
        self._event_seq = 0
        self.fail_db_error: Exception | None = None


class FakeConnection:
    """In-memory DB connection with transactional commit/rollback semantics."""

    def __init__(self, state: FakeState) -> None:
        self.state = state
        self._snapshot: dict[str, Any] | None = None

    def __enter__(self) -> FakeConnection:
        self._snapshot = copy.deepcopy(
            {
                "sites": self.state.sites,
                "events": self.state.events,
                "customers": self.state.customers,
                "contacts": self.state.contacts,
                "campaign_drafts": self.state.campaign_drafts,
                "auth_limits": self.state.auth_limits,
                "collection_limits": self.state.collection_limits,
                "billing_events": self.state.billing_events,
                "billing_checkouts": self.state.billing_checkouts,
                "subscriptions": self.state.subscriptions,
                "_event_seq": self.state._event_seq,
            }
        )
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None and self._snapshot is not None:
            for key, value in self._snapshot.items():
                setattr(self.state, key, value)
        self._snapshot = None
        return False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        if self.state.fail_db_error is not None:
            raise self.state.fail_db_error

        q = " ".join(sql.split())
        now = datetime.now(UTC)

        if q == "SELECT 1":
            return FakeResult([{"?column?": 1}])

        if q.startswith("SELECT pg_advisory_xact_lock"):
            return FakeResult([])

        if q.startswith("SELECT 1 FROM auth_limits WHERE bucket=%s"):
            bucket, max_hits = params
            rec = self.state.auth_limits.get(bucket)
            if rec and rec["hits"] > max_hits and rec["expires"] > now:
                return FakeResult([{"?column?": 1}])
            return FakeResult([])

        if q.startswith("INSERT INTO auth_limits VALUES"):
            (bucket,) = params
            expires = now + timedelta(minutes=5)
            rec = self.state.auth_limits.get(bucket)
            if rec is None or rec["expires"] < now:
                rec = {"bucket": bucket, "hits": 1, "expires": expires}
            else:
                rec["hits"] += 1
            self.state.auth_limits[bucket] = rec
            return FakeResult([{"hits": rec["hits"]}])

        if q.startswith("SELECT salt, password_hash FROM customers WHERE username=%s"):
            (username,) = params
            row = self.state.customers.get(username)
            if not row:
                return FakeResult([])
            return FakeResult([{"salt": row["salt"], "password_hash": row["password_hash"]}])

        if q.startswith("SELECT 1 FROM customers WHERE username=%s"):
            (username,) = params
            return FakeResult([{"?column?": 1}] if username in self.state.customers else [])

        if q.startswith("INSERT INTO customers VALUES"):
            username, salt, digest = params
            if username in self.state.customers:
                return FakeResult([])
            self.state.customers[username] = {
                "username": username,
                "salt": salt,
                "password_hash": digest,
            }
            return FakeResult([{"username": username}])

        if q.startswith("SELECT plan FROM subscriptions WHERE owner=%s"):
            (owner,) = params
            rows = [
                {"plan": s["plan"]}
                for s in self.state.subscriptions.values()
                if s["owner"] == owner and s["status"] in ("active", "trialing")
            ]
            return FakeResult(rows)

        if q.startswith("SELECT id FROM sites WHERE id=%s AND owner=%s"):
            site_id, owner = params
            site = self.state.sites.get(site_id)
            if site and site["owner"] == owner:
                return FakeResult([{"id": site["id"]}])
            return FakeResult([])

        if q.startswith("SELECT id FROM sites WHERE owner=%s AND domain=%s"):
            owner, domain = params
            for site in self.state.sites.values():
                if site["owner"] == owner and site["domain"] == domain:
                    return FakeResult([{"id": site["id"]}])
            return FakeResult([])

        if q.startswith("SELECT count(*) AS n FROM sites WHERE owner=%s"):
            (owner,) = params
            count = sum(1 for site in self.state.sites.values() if site["owner"] == owner)
            return FakeResult([{"n": count}])

        if q.startswith("INSERT INTO sites(id,domain,owner)"):
            site_id, domain, owner = params
            for existing in self.state.sites.values():
                if existing["owner"] == owner and existing["domain"] == domain:
                    return FakeResult([{"id": existing["id"], "domain": existing["domain"]}])
            self.state.sites[site_id] = {"id": site_id, "domain": domain, "owner": owner}
            return FakeResult([{"id": site_id, "domain": domain}])

        if q.startswith("SELECT id,domain FROM sites WHERE owner=%s"):
            (owner,) = params
            rows = [
                {"id": s["id"], "domain": s["domain"]}
                for s in self.state.sites.values()
                if s["owner"] == owner
            ]
            rows.sort(key=lambda r: r["domain"])
            return FakeResult(rows)

        if q.startswith("SELECT domain FROM sites WHERE id=%s"):
            (site_id,) = params
            site = self.state.sites.get(site_id)
            return FakeResult([{"domain": site["domain"]}] if site else [])

        if q.startswith("DELETE FROM sites WHERE id=%s AND owner=%s"):
            site_id, owner = params
            site = self.state.sites.get(site_id)
            if site and site["owner"] == owner:
                del self.state.sites[site_id]
                self.state.events = [e for e in self.state.events if e["site"] != site_id]
                self.state.collection_limits = {
                    k: v for k, v in self.state.collection_limits.items() if k[0] != site_id
                }
            return FakeResult([])

        if q.startswith("INSERT INTO collection_limits VALUES"):
            site_id, max_hits = params
            minute = now.replace(second=0, microsecond=0)
            key = (site_id, minute)
            hits = self.state.collection_limits.get(key, 0)
            if hits >= max_hits:
                return FakeResult([])
            self.state.collection_limits[key] = hits + 1
            return FakeResult([{"hits": hits + 1}])

        if q.startswith("INSERT INTO events(site, visitor, path)"):
            site_id, visitor_hash, path = params
            self.state._event_seq += 1
            self.state.events.append(
                {
                    "id": self.state._event_seq,
                    "site": site_id,
                    "visitor": visitor_hash,
                    "path": path,
                    "created": now,
                }
            )
            return FakeResult([])

        if q.startswith("SELECT count(*) AS views, count(DISTINCT visitor)"):
            (site_id,) = params
            cutoff = now - timedelta(days=7)
            evs = [e for e in self.state.events if e["site"] == site_id and e["created"] > cutoff]
            return FakeResult(
                [{"views": len(evs), "visitors": len({e["visitor"] for e in evs})}]
            )

        if q.startswith("SELECT path, created, visitor FROM events WHERE site=%s"):
            (site_id,) = params
            evs = [e for e in self.state.events if e["site"] == site_id]
            evs.sort(key=lambda e: e["created"], reverse=True)
            return FakeResult(
                [
                    {"path": e["path"], "created": e["created"], "visitor": e["visitor"]}
                    for e in evs[:50]
                ]
            )

        if q.startswith("SELECT visitor, count(*) AS views"):
            (site_id,) = params
            cutoff = now - timedelta(days=7)
            evs = [e for e in self.state.events if e["site"] == site_id and e["created"] > cutoff]
            by_visitor: dict[str, list[dict[str, Any]]] = {}
            for ev in evs:
                by_visitor.setdefault(ev["visitor"], []).append(ev)
            rows = []
            for visitor, items in by_visitor.items():
                pricing_hits = sum(1 for item in items if "pricing" in item["path"])
                score = min(100, len(items) * 5 + pricing_hits * 20)
                rows.append({"visitor": visitor, "views": len(items), "score": score})
            rows.sort(key=lambda r: r["score"], reverse=True)
            return FakeResult(rows[:20])

        if q.startswith("INSERT INTO contacts("):
            cid, owner, email, name, note = params
            for existing in self.state.contacts.values():
                if existing["owner"] == owner and existing["email"] == email:
                    return FakeResult([])
            self.state.contacts[cid] = {
                "id": cid,
                "owner": owner,
                "email": email,
                "name": name,
                "permission_note": note,
                "created": now,
            }
            return FakeResult(
                [{"id": cid, "email": email, "name": name, "permission_note": note}]
            )

        if q.startswith("SELECT id, email, name, permission_note, created FROM contacts"):
            (owner,) = params
            rows = [c for c in self.state.contacts.values() if c["owner"] == owner]
            rows.sort(key=lambda c: c["created"], reverse=True)
            return FakeResult(rows[:1000])

        if q.startswith("SELECT email, name, permission_note FROM contacts"):
            (owner,) = params
            rows = [c for c in self.state.contacts.values() if c["owner"] == owner]
            rows.sort(key=lambda c: c["created"], reverse=True)
            return FakeResult(
                [
                    {
                        "email": c["email"],
                        "name": c["name"],
                        "permission_note": c["permission_note"],
                    }
                    for c in rows
                ]
            )

        if q.startswith("DELETE FROM contacts WHERE id=%s AND owner=%s"):
            cid, owner = params
            contact = self.state.contacts.get(cid)
            if contact and contact["owner"] == owner:
                del self.state.contacts[cid]
                return FakeResult([{"id": cid}])
            return FakeResult([])

        if q.startswith("INSERT INTO campaign_drafts("):
            did, owner, subject, body = params
            row = {
                "id": did,
                "owner": owner,
                "subject": subject,
                "body": body,
                "created": now,
            }
            self.state.campaign_drafts[did] = row
            return FakeResult([{"id": did, "subject": subject, "body": body, "created": now}])

        if q.startswith("SELECT id, subject, body, created FROM campaign_drafts"):
            (owner,) = params
            rows = [d for d in self.state.campaign_drafts.values() if d["owner"] == owner]
            rows.sort(key=lambda d: d["created"], reverse=True)
            return FakeResult(
                [
                    {
                        "id": d["id"],
                        "subject": d["subject"],
                        "body": d["body"],
                        "created": d["created"],
                    }
                    for d in rows[:100]
                ]
            )

        if q.startswith("DELETE FROM campaign_drafts WHERE id=%s AND owner=%s"):
            did, owner = params
            draft = self.state.campaign_drafts.get(did)
            if draft and draft["owner"] == owner:
                del self.state.campaign_drafts[did]
                return FakeResult([{"id": did}])
            return FakeResult([])

        if q.startswith("INSERT INTO billing_events("):
            event_id, event_type = params
            if event_id in self.state.billing_events:
                return FakeResult([])
            self.state.billing_events[event_id] = {
                "id": event_id,
                "event_type": event_type,
                "received": now,
            }
            return FakeResult([{"id": event_id}])

        if q.startswith("INSERT INTO billing_checkouts("):
            session_id, owner, payment_status = params
            if session_id not in self.state.billing_checkouts:
                self.state.billing_checkouts[session_id] = {
                    "session_id": session_id,
                    "owner": owner,
                    "payment_status": payment_status,
                    "received": now,
                }
            return FakeResult([])

        if q.startswith("INSERT INTO subscriptions VALUES"):
            sub_id, owner, status, plan, event_time = params
            existing = self.state.subscriptions.get(sub_id)
            if existing is None:
                self.state.subscriptions[sub_id] = {
                    "id": sub_id,
                    "owner": owner,
                    "status": status,
                    "plan": plan,
                    "event_time": event_time,
                }
            elif existing["owner"] == owner and existing["event_time"] <= event_time:
                existing["status"] = status
                existing["plan"] = plan
                existing["event_time"] = event_time
            return FakeResult([])

        if q.startswith("SELECT session_id, payment_status, received FROM billing_checkouts"):
            (owner,) = params
            rows = [c for c in self.state.billing_checkouts.values() if c["owner"] == owner]
            rows.sort(key=lambda c: c["received"], reverse=True)
            return FakeResult(
                [
                    {
                        "session_id": c["session_id"],
                        "payment_status": c["payment_status"],
                        "received": c["received"],
                    }
                    for c in rows[:10]
                ]
            )

        if q.startswith("SELECT id, status, plan FROM subscriptions"):
            (owner,) = params
            rows = [s for s in self.state.subscriptions.values() if s["owner"] == owner]
            rows.sort(key=lambda s: s["event_time"], reverse=True)
            return FakeResult(
                [{"id": s["id"], "status": s["status"], "plan": s["plan"]} for s in rows]
            )

        if q.startswith("DELETE FROM events WHERE created <"):
            cutoff = now - timedelta(days=30)
            self.state.events = [e for e in self.state.events if e["created"] >= cutoff]
            return FakeResult([])

        if q.startswith("DELETE FROM auth_limits WHERE expires <"):
            self.state.auth_limits = {
                k: v for k, v in self.state.auth_limits.items() if v["expires"] >= now
            }
            return FakeResult([])

        if q.startswith("DELETE FROM collection_limits WHERE minute <"):
            cutoff = now - timedelta(hours=1)
            self.state.collection_limits = {
                k: v for k, v in self.state.collection_limits.items() if k[1] >= cutoff
            }
            return FakeResult([])

        raise AssertionError(f"Unhandled SQL in fake DB: {re.sub(r'\\s+', ' ', sql)}")


@pytest.fixture()
def fake_db(monkeypatch):
    """Provide an isolated fake PostgreSQL layer and configured test environment."""
    import app as leadnado_app

    state = FakeState()

    @contextmanager
    def _fake_db():
        with FakeConnection(state) as conn:
            yield conn

    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost/test")
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-admin-secret-value-12345")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.setenv("ENABLE_TEST_ENTITLEMENTS", "0")
    monkeypatch.setattr(leadnado_app, "db", _fake_db)
    return state
