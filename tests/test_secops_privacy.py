"""What the secops tables may hold, read back after real traffic, not asserted from the code."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from sqlalchemy import JSON, CheckConstraint, String, Text, func, select

from app import db
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.base import Base
from app.models.instance_setting import InstanceSetting
from app.models.secops import (
    SecopsAlert,
    SecopsBlock,
    SecopsEvent,
    SecopsMute,
    SecopsUnwrapHourly,
)
from app.models.user import User
from app.security import boundary
from app.security.envelope import FamilyCipher
from app.services.secops import SignalKind, collector, flusher, notify, pseudonym, threat_ranges
from app.services.secops.engine import TickResult
from app.services.secops.mutes import as_utc
from app.services.secops.rules import RULE_BY_ID
from tests.capability_client import document_content
from tests.secops_helpers import alerts, tick_now
from tests.test_api_v1 import _auth, _ctx
from tests.test_secops_erasure import _login_request, scrub_erasing
from tests.test_secops_hooks_auth import _login
from tests.test_secops_threshold_rules import (
    WRONG,
    _account,
    _failed_logins,
    _from_address,
    open_limits,  # noqa: F401
)
from tests.test_share_links import _token_from_url, _upload

pytestmark = pytest.mark.usefixtures("secops_on")

MODELS = (
    SecopsEvent,
    SecopsAlert,
    SecopsMute,
    SecopsBlock,
    SecopsUnwrapHourly,
    # The hosted extension's agent proposals, where it is loaded (its models are mapped then).
    *(m.class_ for m in Base.registry.mappers if m.local_table.name == "secops_agent_proposals"),
)
# Each stays a `String` with no CHECK for the reason given. Nothing else may.
OPEN_COLUMNS = {
    "kind": "a catalog value or audit.<action>; `audit.*` is too long a list for a CHECK",
    "key_id": "16 hex characters of a derived key",
    "rule_id": "a RULES id; a retired rule's rows must stay readable",
    "entity_key": "a UUID, 64 hex characters, or one of the literals in plan F1",
    "actor_id": "a user or admin UUID, or a closed worker name",
    "scope_ref": 'a family UUID, or the literal "none"',
    "external_ref": "a ticket number, held to a reference shape by `SecopsAlertTransitionRequest`",
}
# Allowed in one table only, so a column of the same name anywhere else keeps the rule.
OPEN_COLUMNS_BY_TABLE = {
    "secops_agent_proposals": {
        # Design call: the ONE free-text secops column, on purpose. An operator
        # needs the agent's reasoning to approve a proposal. Bounded to 2,000 characters,
        # rendered as plain escaped text, never put into mail or webhooks, pruned 30 days after
        # decision, and kept in its own table so the tables above keep the rule.
        "rationale": "the agent's reasoning for one proposal; see the design call above",
        "idempotency_key": "a proposal confirm's Idempotency-Key, 8-64 of [A-Za-z0-9_-]",
    },
}


def _open_columns(table: str) -> set[str]:
    return {*OPEN_COLUMNS, *OPEN_COLUMNS_BY_TABLE.get(table, {})}


JSON_COLUMNS = {
    "secops_events.attrs",
    "secops_alerts.evidence",
    "secops_alerts.actions_taken",
    "secops_alerts.checks_performed",
}
ROUTES_DRIVEN = 30
INTIMACY = "intimacy"
# These call out to the file store or stream forever, and teach this test nothing new.
UNDRIVEN_SEGMENTS = re.compile(r"export|backup|archive|download|stream|events|sse")

IP = "203.0.113.77"
EMAIL = "needle-person@example.com"
OTHER_EMAIL = "needle-outsider@example.com"
PAT_NEEDLE = "dmk_needleneedleneedleneedle"
CAPABILITY_NEEDLE = "needlecapabilityneedlecapability"
NEEDLES = (IP, EMAIL, OTHER_EMAIL, PAT_NEEDLE, CAPABILITY_NEEDLE, WRONG, "needle")
# The test's own client and database driver, which see the request by definition.
OUTSIDE_THE_APP = ("httpx", "httpcore", "aiosqlite", "sqlalchemy", "asyncio", "hpack")


@dataclass(frozen=True)
class FullRun:
    tick: TickResult
    user_id: UUID


async def _rows() -> list[dict[str, object]]:
    """Every stored secops value, by column, with the state rows as one JSON text each."""
    found: list[dict[str, object]] = []
    async with db.SessionLocal() as session:
        for model in MODELS:
            for row in await session.scalars(select(model)):
                found.append({c.key: getattr(row, c.key) for c in model.__table__.columns})
        settings = await session.scalars(
            select(InstanceSetting).where(InstanceSetting.key.like("secops\\_%", escape="\\"))
        )
        found.extend({"state": json.dumps(row.value)} for row in settings)
    return found


def _texts(row: dict[str, object]) -> list[str]:
    values = []
    for value in row.values():
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, dict | list):
            values.append(json.dumps(value))
    return values


async def _bare_events() -> list[SecopsEvent]:
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(SecopsEvent)))


async def _full_run(forget) -> FullRun:
    async with _from_address(IP) as http:
        await _failed_logins(http, [EMAIL], forget)
        token, family_id, _ = await _ctx(http, EMAIL)
        await _failed_logins(http, [EMAIL] * 10, forget)
        for address in (EMAIL, "needle-stranger@example.com"):
            reply = await http.post("/auth/request-reset", json={"email": address})
            assert reply.status_code < 300, reply.text
        assert (await http.get("/me", headers=_auth(PAT_NEEDLE))).status_code == 401
        assert (await http.get("/api/v1/whoami", headers=_auth(PAT_NEEDLE))).status_code == 401
        outsider, _, _ = await _ctx(http, OTHER_EMAIL)
        refused = await http.get(f"/families/{family_id}/members", headers=_auth(outsider))
        assert refused.status_code == 403
        await document_content(http, CAPABILITY_NEEDLE)
        await http.get(f"/{CAPABILITY_NEEDLE}.php")
    result = await tick_now()
    assert result.ran and result.failed_rules == ()
    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == EMAIL))
    return FullRun(result, user_id)


def _family_routes() -> list[tuple[str, str]]:
    reads = sorted(
        route.path
        for route in iter_route_contexts(app.routes)
        if route.path.startswith("/families/{family_id}/")
        and "GET" in route.methods
        and not UNDRIVEN_SEGMENTS.search(route.path)
    )
    step = len(reads) // (ROUTES_DRIVEN - 1)
    return [("POST", "/families/{family_id}/intimacy-log")] + [
        ("GET", path) for path in reads[::step][: ROUTES_DRIVEN - 1]
    ]


def _filled(template: str, family_id: str) -> str:
    return re.sub(r"\{[^}]+\}", lambda _: str(uuid4()), template.replace("{family_id}", family_id))


def test_no_free_text_columns():
    for model in MODELS:
        table = model.__table__
        checks = " ".join(
            str(constraint.sqltext)
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        )
        open_columns = _open_columns(table.name)
        for column in table.columns:
            if isinstance(column.type, JSON):
                assert f"{table.name}.{column.name}" in JSON_COLUMNS
            elif isinstance(column.type, String | Text) and column.name not in open_columns:
                assert re.search(rf"\b{column.name} IN \(", checks), f"{table.name}.{column.name}"
            if column.name in open_columns:
                assert isinstance(column.type, String) and not isinstance(column.type, Text)
                assert column.type.length is not None


async def test_no_route_template_or_clinical_segment_is_stored(client, open_limits):  # noqa: F811
    token, family_id, _ = await _ctx(client, "routes-owner@example.com")
    outsider, _, _ = await _ctx(client, "routes-outsider@example.com")
    routes = _family_routes()
    assert len(routes) == ROUTES_DRIVEN
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        for method, template in routes:
            path = _filled(template, family_id)
            for caller in (token, outsider):
                await http.request(method, path, headers=_auth(caller), json={})
            open_limits()
        for path in ("/intimacy-log.php", f"/families/{family_id}/intimacy-log/.env"):
            await http.get(path)
    await tick_now()

    rows = await _rows()
    assert any(row.get("kind") == SignalKind.ACCESS_FOREIGN_FAMILY.value for row in rows)
    assert any(row.get("kind") == SignalKind.PROBE_UNMATCHED.value for row in rows)
    segments = {
        segment
        for _, template in routes
        for segment in template.split("/")
        if segment and not segment.startswith("{")
    }
    for row in rows:
        assert not any("/" in text or INTIMACY in text for text in _texts(row)), row
        open_values = {
            name: value
            for name, value in row.items()
            if name in OPEN_COLUMNS and name != "kind" or name == "attrs"
        }
        words = {
            word
            for text in _texts(open_values)
            for word in re.split(r"[^a-z0-9-]+", text.lower())
            if word
        }
        assert not words & segments, row


async def test_shared_paths_never_reach_target_hash(client, monkeypatch):
    token, family_id, self_id = await _ctx(client, "shared-owner@example.com")
    document = await _upload(client, token, family_id, self_id)
    link = await client.post(
        f"/families/{family_id}/documents/{document}/share-links",
        json={"expires_in_days": 14, "password_protect": False},
        headers=_auth(token),
    )
    assert link.status_code == 201, link.text
    stored = await client.post(
        f"/families/{family_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Clinic letter"},
        headers=_auth(token),
    )
    assert stored.status_code < 300, stored.text

    async def unwrap(*_args, **_kwargs):
        raise InvalidTag

    monkeypatch.setattr(boundary.get_kms(), "unwrap_async", unwrap)
    assert (await document_content(client, CAPABILITY_NEEDLE)).status_code == 404
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        await document_content(http, _token_from_url(link.json()["url"]))
    await flusher.flush_now()

    rows = await _bare_events()
    integrity = [row for row in rows if row.kind == SignalKind.KMS_INTEGRITY.value]
    assert integrity, "the shared route never reached the family key"
    assert all(row.target_hash is None for row in integrity)

    # The same failure on a family route keeps its target, so the check above can fail.
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        await http.get(f"/families/{family_id}/records", headers=_auth(token))
    await flusher.flush_now()
    expected = pseudonym.target_hash(family_id)
    rows = await _bare_events()
    assert any(row.target_hash == expected for row in rows)
    assert all(
        row.target_hash is None
        for row in rows
        if row.kind == SignalKind.LINK_PROBE.value or row.route_class == "public_link"
    )


async def test_user_and_subject_never_share_a_row(client, open_limits):  # noqa: F811
    run = await _full_run(open_limits)

    rows = await _bare_events()
    assert any(row.user_id == run.user_id for row in rows)
    assert any(row.subject_hash is not None for row in rows)
    assert not [row for row in rows if row.user_id and row.subject_hash]


async def test_no_email_ip_or_token_in_any_row_or_log(client, open_limits, caplog):  # noqa: F811
    with caplog.at_level(logging.DEBUG):
        await _full_run(open_limits)
    async with db.SessionLocal() as session:
        fired = await alerts(session, "ato.brute_force")
    assert fired, "the run never reached an alert, so no alert was scanned"

    rows = await _rows()
    assert rows
    assert any(row.get("token_hash") for row in rows), "no token was stored, so none was scanned"
    for row in rows:
        for value in row.values():
            text = value.hex() if isinstance(value, bytes) else str(value)
            raw = value if isinstance(value, bytes) else text.encode()
            for needle in NEEDLES:
                assert needle not in text and needle.encode() not in raw, row
    records = [r for r in caplog.records if not r.name.startswith(OUTSIDE_THE_APP)]
    assert records
    for record in records:
        line = f"{record.getMessage()} {record.exc_text or ''}"
        assert not any(needle in line for needle in NEEDLES), record.name


async def test_tick_never_opens_the_crypto_boundary(client, open_limits, monkeypatch):  # noqa: F811
    token, family_id, member_id = await _ctx(client, "boundary@example.com")
    stored = await client.post(
        f"/families/{family_id}/records",
        json={"member_id": member_id, "record_type": "condition", "title": "Clinic letter"},
        headers=_auth(token),
    )
    assert stored.status_code < 300, stored.text
    await _full_run(open_limits)
    calls: list[str] = []

    def spy(name: str):
        def called(*_args, **_kwargs):
            calls.append(name)
            raise AssertionError("the detector never reads content")

        return called

    monkeypatch.setattr(boundary, "open_family_cipher", spy("open_family_cipher"))
    monkeypatch.setattr(boundary, "get_kms", spy("get_kms"))
    monkeypatch.setattr(FamilyCipher, "decrypt", spy("decrypt"))
    monkeypatch.setattr(FamilyCipher, "decrypt_str", spy("decrypt_str"))

    async def unwraps() -> int:
        async with db.SessionLocal() as session:
            return await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == AuditAction.key_unwrap)
            )

    before = await unwraps()
    result = await tick_now()
    await notify.run_notify(now=datetime.now(UTC))

    assert result.ran and result.failed_rules == ()
    assert calls == []
    assert await unwraps() == before


async def test_erasure_scrubs_events_and_alerts(client, open_limits):  # noqa: F811
    run = await _full_run(open_limits)
    rule = RULE_BY_ID["ato.brute_force"]
    entity = str(run.user_id)
    async with db.SessionLocal() as session:
        [alert] = await alerts(session, rule.id)
        assert alert.entity_key == entity
        first_seen, last_seen = alert.first_seen_at, alert.last_seen_at
        request = await _login_request(session, run.user_id)
        await scrub_erasing(session, request)

    assert (await tick_now()).failed_rules == ()

    subject = pseudonym.subject_hash(EMAIL)
    rows = await _bare_events()
    assert rows
    assert not [row for row in rows if row.user_id == run.user_id]
    assert not [row for row in rows if row.subject_hash == subject]
    async with db.SessionLocal() as session:
        [kept] = await alerts(session, rule.id)
        assert kept.entity_key == pseudonym.tombstone(entity)
        assert (kept.rule_id, kept.first_seen_at, kept.last_seen_at) == (
            rule.id,
            first_seen,
            last_seen,
        )
    for row in await _rows():
        assert not any(entity in text for text in _texts(row)), row


async def test_a_tor_row_cannot_be_joined_to_an_account_by_time(client, monkeypatch):
    """Tor counts are aggregate-only, and a timestamp shared with a sign-in would undo that."""
    real, later = collector._now, timedelta()
    monkeypatch.setattr(collector, "_now", lambda: real().replace(minute=30) + later)
    exit_ip = "203.0.113.99"
    threat_ranges.load("tor", [f"{exit_ip}/32"])
    async with _from_address("198.51.100.200") as http:
        await _account(http, "tor-person@example.com")
    async with _from_address(exit_ip) as http:
        assert (await _login(http, "tor-person@example.com")).status_code == 200
    await flusher.flush_now()
    later = timedelta(hours=1)
    for _ in range(2):
        await flusher.flush_now()

    rows = await _bare_events()
    tor = [row for row in rows if row.kind == SignalKind.FEED_TOR_SEEN.value]
    accounts = [row for row in rows if row.user_id is not None]
    assert tor and accounts
    stamps = {as_utc(at) for row in tor for at in (row.bucket, row.first_seen_at, row.last_seen_at)}
    assert all((at.minute, at.second, at.microsecond) == (0, 0, 0) for at in stamps)
    for row in accounts:
        assert {as_utc(row.first_seen_at), as_utc(row.last_seen_at)}.isdisjoint(stamps)
