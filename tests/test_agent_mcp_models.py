"""The frozen contract for the patient MCP server.

Patient: ``mcp_clients``, ``mcp_grants`` and ``mcp_tokens``. The operator server's tables
(``admin_agent_keys``, ``secops_agent_proposals``) belong to the hosted extension and are pinned by
its own tests. These tests pin the columns every later task builds on, the
registries each new table must join (step-up purpose, flag, provenance, backup, archive, erasure,
retention), and the retention rules' real effect.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db

NOW = datetime(2026, 11, 12, 12, tzinfo=UTC)
TABLES = ("mcp_clients", "mcp_grants", "mcp_tokens")
_TIMES = {"created_at", "updated_at"}
CONTRACT = {
    "mcp_clients": {
        "id",
        "client_id",
        "kind",
        "client_name",
        "redirect_uris",
        "redirect_host",
        "last_used_at",
        *_TIMES,
    },
    "mcp_grants": {
        "id",
        "user_id",
        "family_id",
        "client_id",
        "name",
        "scope",
        "redirect_host",
        "revoked_at",
        "last_used_at",
        *_TIMES,
    },
    "mcp_tokens": {
        "id",
        "grant_id",
        "family_id",
        "kind",
        "token_hash",
        "last_four",
        "expires_at",
        "revoked_at",
        "replaced_by",
        "used_at",
        # Zero-standing-key custody: the family's standard key wrapped under a key derived
        # from this token, so the connector can read while the member is offline.
        "wrapped_dk_standard",
        *_TIMES,
    },
}


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


@pytest.fixture
def sweep_sessions(db_session, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    return factory


async def test_tables_exist_in_sqlite_lane(db_session):
    def columns(sync):
        found = inspect(sync)
        return {name: {c["name"] for c in found.get_columns(name)} for name in TABLES}

    assert await (await db_session.connection()).run_sync(columns) == CONTRACT
    with pytest.raises(IntegrityError):  # the CHECKs are live, not decorative
        await db_session.execute(
            text(
                "INSERT INTO mcp_clients (id, client_id, kind, client_name, redirect_uris, "
                "redirect_host) VALUES (:id, 'c', 'saml', 'n', '[]', 'h')"
            ),
            {"id": uuid.uuid4().hex},
        )


def test_step_up_purposes_fit_the_stored_constraint():
    from pydantic import ValidationError

    from app.models.admin_security import STEP_UP_PURPOSES
    from app.schemas.admin_auth import ACCEPTED_STEP_UP_PURPOSES, AdminStepUpOptionsRequest
    from app.services.admin_factors import STEP_UP_MIN_ROLE

    # Every purpose a server issues is one the stored CHECK admits, and the wire accepts
    # exactly the purposes that have a minimum role.
    assert set(STEP_UP_MIN_ROLE) <= set(STEP_UP_PURPOSES)
    assert ACCEPTED_STEP_UP_PURPOSES == set(STEP_UP_MIN_ROLE)
    assert (
        AdminStepUpOptionsRequest(purpose="destructive", target="instance").purpose == "destructive"
    )
    with pytest.raises(ValidationError):
        AdminStepUpOptionsRequest(purpose="not_a_purpose", target="instance")


def test_mcp_connector_flag_defaults_off():
    from app.services.feature_flags import registered_flag_defaults

    assert registered_flag_defaults()["mcp_connector"] is False


def test_assistant_source_exists():
    from app.models.measurement import ObservationSource

    assert ObservationSource("assistant") is ObservationSource.assistant


def test_credential_tables_excluded_from_backup_and_archive():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES

    for exclusions in (BACKUP_EXCLUDED_TABLES, ARCHIVE_EXCLUDED_TABLES):
        for name in TABLES:
            assert name in exclusions, name
            assert "credential" in exclusions[name].lower(), name


def test_mcp_tokens_swept_as_capability():
    from app.services.erasure import sweep

    assert "mcp_tokens" in {t.name for t in sweep.capability_tables()}


def test_retention_rules_follow_the_contract():
    from app.services.retention import RETENTION_RULES

    actions = {name: RETENTION_RULES[name].action for name in TABLES}
    assert actions == {
        "mcp_clients": "delete",
        "mcp_grants": "delete",
        "mcp_tokens": "delete",
    }
    assert RETENTION_RULES["mcp_clients"].window_days == 180
    assert RETENTION_RULES["mcp_grants"].window_days == 30
    assert RETENTION_RULES["mcp_tokens"].window_days == 30


async def test_unused_clients_go_after_180_days_unless_a_grant_is_live(db_session, sweep_sessions):
    from app.models import Family, McpClient, McpGrant, User
    from app.services.retention import run_retention_sweep

    user = User(email="mcp-retention@example.test", password_hash="x", display_name="T")
    family = Family(name="T")
    db_session.add_all([user, family])
    await db_session.flush()

    def client(name, **values):
        return McpClient(
            client_id=f"client-{name}",
            kind="dcr",
            client_name=name,
            redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
            redirect_host="claude.ai",
            **{"created_at": _ago(200), **values},
        )

    rows = {
        "old_unused": client("old_unused"),
        "old_used_recently": client("old_used_recently", last_used_at=_ago(10)),
        "used_long_ago": client("used_long_ago", last_used_at=_ago(181)),
        "new": client("new", created_at=_ago(10)),
        "old_with_live_grant": client("old_with_live_grant"),
        "old_with_revoked_grant": client("old_with_revoked_grant"),
    }
    db_session.add_all(rows.values())
    await db_session.flush()
    for name, revoked in (("old_with_live_grant", None), ("old_with_revoked_grant", _ago(190))):
        db_session.add(
            McpGrant(
                user_id=user.id,
                family_id=family.id,
                client_id=rows[name].id,
                name="Claude (claude.ai)",
                scope="read",
                revoked_at=revoked,
            )
        )
    await db_session.commit()

    counts = await run_retention_sweep(now=NOW)

    assert counts["mcp_clients"] == 3
    left = set((await db_session.execute(select(McpClient.client_id))).scalars())
    assert left == {"client-old_used_recently", "client-new", "client-old_with_live_grant"}
    grants = (await db_session.execute(select(McpGrant.client_id))).scalars().all()
    assert grants == [rows["old_with_live_grant"].id]


async def _grant_owner(session):
    from app.models import Family, User

    user = User(
        email=f"mcp-{uuid.uuid4().hex[:8]}@example.test", password_hash="x", display_name="T"
    )
    family = Family(name="T")
    session.add_all([user, family])
    await session.flush()
    return user, family


def _grant(user, family, **values):
    from app.models import McpGrant

    return McpGrant(
        id=uuid.uuid4(), user_id=user.id, family_id=family.id, name="Claude", scope="read", **values
    )


def _token(grant, kind="access", **values):
    from app.models import McpToken

    return McpToken(
        id=uuid.uuid4(),
        grant_id=grant.id,
        family_id=grant.family_id,
        kind=kind,
        token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        last_four="abcd",
        **{"expires_at": _ago(-1), **values},
    )


async def test_ended_mcp_tokens_are_deleted_30_days_after_they_end(db_session, sweep_sessions):
    """Rotated, revoked and expired tokens no longer pile up for an active account."""
    from app.models import McpToken
    from app.services.retention import run_retention_sweep

    user, family = await _grant_owner(db_session)
    grant = _grant(user, family)
    db_session.add(grant)
    await db_session.flush()
    rows = {
        "expired_31": _token(grant, expires_at=_ago(31)),
        # A rotated refresh token: revocation drives the clock although it has not expired.
        "rotated_31": _token(grant, "refresh", revoked_at=_ago(31), used_at=_ago(31)),
        "expired_29": _token(grant, expires_at=_ago(29)),
        # Revocation, when there is one, is the clock: an old expiry never shortens it.
        "revoked_29_expired_40": _token(grant, revoked_at=_ago(29), expires_at=_ago(40)),
        "live": _token(grant, "connector", expires_at=_ago(-60)),
    }
    db_session.add_all(rows.values())
    await db_session.commit()

    counts = await run_retention_sweep(now=NOW)

    assert counts["mcp_tokens"] == 2
    assert counts["mcp_grants"] == 0
    left = set((await db_session.execute(select(McpToken.id))).scalars())
    assert left == {rows[name].id for name in ("expired_29", "revoked_29_expired_40", "live")}


async def test_revoked_grants_go_after_30_days_with_their_tokens(db_session, sweep_sessions):
    """A grant revoked 31 days ago goes and its tokens cascade; one revoked 29 days ago
    and a live grant, however old, stay."""
    from app.models import McpGrant, McpToken
    from app.services.retention import run_retention_sweep

    user, family = await _grant_owner(db_session)
    grants = {
        "revoked_31": _grant(user, family, revoked_at=_ago(31)),
        "revoked_29": _grant(user, family, revoked_at=_ago(29)),
        "live": _grant(user, family, created_at=_ago(400)),
    }
    db_session.add_all(grants.values())
    await db_session.flush()
    # Built unrevoked and unexpired on purpose: only the cascade can remove it.
    cascaded = _token(grants["revoked_31"], expires_at=_ago(-10))
    kept = _token(grants["revoked_29"], expires_at=_ago(-10))
    live = _token(grants["live"], "connector", expires_at=_ago(-10))
    db_session.add_all([cascaded, kept, live])
    await db_session.commit()

    counts = await run_retention_sweep(now=NOW)

    assert counts["mcp_grants"] == 1
    left = set((await db_session.execute(select(McpGrant.id))).scalars())
    assert left == {grants["revoked_29"].id, grants["live"].id}
    tokens = set((await db_session.execute(select(McpToken.id))).scalars())
    assert tokens == {kept.id, live.id}


async def test_a_grant_left_with_no_token_goes_after_30_days(db_session, sweep_sessions):
    """A sign-in that was never finished, or whose last token was deleted, holds nothing."""
    from app.models import McpGrant
    from app.services.retention import run_retention_sweep

    user, family = await _grant_owner(db_session)
    grants = {
        "empty_31": _grant(user, family, created_at=_ago(31)),
        "empty_29": _grant(user, family, created_at=_ago(29)),
        "ended_token_29": _grant(user, family, created_at=_ago(400)),
    }
    db_session.add_all(grants.values())
    await db_session.flush()
    db_session.add(_token(grants["ended_token_29"], "connector", expires_at=_ago(29)))
    await db_session.commit()

    counts = await run_retention_sweep(now=NOW)

    assert counts["mcp_grants"] == 1
    left = set((await db_session.execute(select(McpGrant.id))).scalars())
    assert left == {grants["empty_29"].id, grants["ended_token_29"].id}
