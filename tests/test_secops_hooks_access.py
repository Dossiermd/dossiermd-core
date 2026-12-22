"""Session, access and token hooks of the secops collector."""

from __future__ import annotations

import datetime
import re
import uuid

import jwt
import pytest
from fastapi import HTTPException, Request
from fastapi.routing import iter_route_contexts
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import app.db as db
from app import deps
from app.api.legacy_capabilities import retired_operation
from app.config import get_settings
from app.deps import ApiCaller, CurrentUser
from app.main import app
from app.models.api_key import PersonalAccessToken
from app.models.device import UserDevice
from app.models.family import Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.user import User
from app.security import tokens
from app.security.principal import Principal
from app.security.tokens import InvalidTokenBindingError, create_token, decode_token
from app.services.ratelimit import ClientIdentity
from app.services.secops import SignalKind, collector, flusher, pseudonym
from app.services.security_alerts import touch_device_on_refresh
from tests.edition import hosted
from tests.secops_helpers import events
from tests.test_api_v1 import _auth, _ctx, _FakeAsyncRedis, _mint

OLD_IP = "203.0.113.7"
NEW_IP = "198.51.100.9"


async def _rows(kind: SignalKind) -> list:
    await flusher.flush_now()
    async with db.SessionLocal() as session:
        return await events(session, kind)


async def _device(*, last_ip: str | None = OLD_IP, is_demo: bool = False) -> uuid.UUID:
    async with db.SessionLocal() as session:
        user = User(
            email=f"{uuid.uuid4().hex}@example.com",
            password_hash="unused",
            display_name="Test",
            is_demo=is_demo,
        )
        session.add(user)
        await session.flush()
        device = UserDevice(
            user_id=user.id,
            client_device_id=uuid.uuid4().hex,
            label="Test",
            last_ip=last_ip,
            last_seen_at=datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC),
        )
        session.add(device)
        await session.commit()
        return device.id


async def _touch(device_id: uuid.UUID, ip: str | None, *, verified: bool = True) -> UserDevice:
    async with db.SessionLocal() as session:
        touched = await touch_device_on_refresh(
            session, device_id, identity=ClientIdentity(ip, "direct", verified)
        )
        await session.commit()
        assert touched is not None
        return touched


def _bound_scope(ip: str):
    return collector.bind_scope(
        {"type": "http", "_dossiermd_client_identity": ClientIdentity(ip, "direct", True)}
    )


def _user_id(token: str) -> uuid.UUID:
    return uuid.UUID(decode_token(token, expected_type="access")["sub"])


async def _current(user_id: uuid.UUID, session) -> CurrentUser:
    user = await session.get(User, user_id)
    return CurrentUser(user=user, principal=Principal.user(str(user.id)))


async def _add_membership(user_id: uuid.UUID, family_id: str, role: Role) -> None:
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=user_id, family_id=uuid.UUID(family_id), role=role))
        await session.commit()


async def _token_row(user_id: uuid.UUID) -> PersonalAccessToken:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(PersonalAccessToken).where(PersonalAccessToken.user_id == user_id)
        )


@pytest.fixture
def api_redis(monkeypatch):
    fake = _FakeAsyncRedis()
    monkeypatch.setattr(app.state, "redis", fake, raising=False)
    return fake


# --- Refresh ----------------------------------------------------------------------------


async def test_refresh_from_a_new_network_emits_once_and_same_network_does_not(client, secops_on):
    device_id = await _device()
    bound = _bound_scope(NEW_IP)
    try:
        touched = await _touch(device_id, NEW_IP)
        await _touch(device_id, NEW_IP)
    finally:
        collector.unbind_scope(bound)

    (row,) = await _rows(SignalKind.SESSION_NETWORK_CHANGE)
    assert row.count == 1
    assert row.user_id == touched.user_id
    assert row.token_hash == pseudonym.token_hash(str(device_id))
    assert row.network_hash == pseudonym.network_keys(NEW_IP)[0]


async def test_ipv6_rotation_inside_a_slash_64_is_not_a_change(client, secops_on):
    device_id = await _device(last_ip="2001:db8:1:2::a")
    await _touch(device_id, "2001:db8:1:2:ffff::b")
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []

    await _touch(device_id, "2001:db8:1:3::a")
    assert len(await _rows(SignalKind.SESSION_NETWORK_CHANGE)) == 1


async def test_mapped_ipv4_is_the_same_network_as_its_address(client, secops_on):
    device_id = await _device()
    await _touch(device_id, f"::ffff:{OLD_IP}")
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []


async def test_unverified_identity_emits_nothing(client, secops_on):
    device_id = await _device()
    await _touch(device_id, NEW_IP, verified=False)
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []
    assert collector.health().notes == 0


@pytest.mark.parametrize("ip", ["not-an-ip", None])
async def test_a_verified_refresh_without_a_usable_address_is_not_a_change(client, secops_on, ip):
    device_id = await _device()
    await _touch(device_id, ip)
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []


async def test_first_stamped_address_is_not_a_change(client, secops_on):
    device_id = await _device(last_ip=None)
    await _touch(device_id, NEW_IP)
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []


async def test_same_network_refresh_feeds_the_hll(client, secops_on):
    device_id = await _device()
    touched = await _touch(device_id, OLD_IP)
    assert collector.health().notes == 1
    (note,) = collector.swap_notes()
    assert note.network_hash == pseudonym.network_keys(OLD_IP)[0]
    assert note.user_id == touched.user_id
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []


async def test_demo_device_refresh_emits_nothing(client, secops_on):
    """Prepare-mode refresh stamps demo visitors' devices; the shared account is never a signal."""
    device_id = await _device(is_demo=True)
    await _touch(device_id, NEW_IP)
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []
    assert collector.health().notes == 0


async def test_disabled_touch_derives_no_pseudonym(client, monkeypatch):
    def forbidden(_ip):
        raise AssertionError("secops is off, so no address may be keyed")

    monkeypatch.setattr(pseudonym, "network_keys", forbidden)
    device_id = await _device()
    touched = await _touch(device_id, NEW_IP)
    assert touched.last_ip == NEW_IP
    assert collector.health().buffered == 0
    assert collector.health().notes == 0


async def test_revoked_device_touch_stays_refused_and_quiet(client, secops_on):
    device_id = await _device()
    async with db.SessionLocal() as session:
        device = await session.get(UserDevice, device_id)
        device.revoked_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
        assert (
            await touch_device_on_refresh(
                session, device_id, identity=ClientIdentity(NEW_IP, "direct", True)
            )
            is None
        )
    assert collector.health().notes == 0
    assert await _rows(SignalKind.SESSION_NETWORK_CHANGE) == []


async def _browser_device(c) -> tuple[str | None, datetime.datetime]:
    async with c.core.harness.observer() as session:
        device = await session.get(UserDevice, c.core.device_id)
        return device.last_ip, device.last_seen_at.replace(tzinfo=datetime.UTC)


async def _stale_device(c) -> None:
    async with c.core.harness.observer() as session:
        device = await session.get(UserDevice, c.core.device_id)
        device.last_ip, device.ip_source = OLD_IP, "direct"
        await session.commit()


async def test_browser_refresh_is_covered(db_session, secops_on):
    from tests.browser_session_cases import browser_case
    from tests.test_sessions_core import LocalHarness

    harness = LocalHarness(db_session.bind)
    async with browser_case(harness) as c:
        c.settings.secops_enabled = True
        await _stale_device(c)
        reply = await c.post("/refresh", {"request_id": c.operation_id(1)})
        assert reply.status_code == 200, reply.text
        assert (await _browser_device(c))[0] == "127.0.0.1"
        assert collector.health().notes == 1

        await flusher.flush_now(session_factory=harness.factory)
        async with harness.observer() as session:
            (row,) = await events(session, SignalKind.SESSION_NETWORK_CHANGE)
            assert row.user_id == c.core.user_id
            assert row.token_hash == pseudonym.token_hash(str(c.core.device_id))


async def test_browser_refresh_touch_is_off_when_disabled(db_session):
    from tests.browser_session_cases import browser_case
    from tests.test_sessions_core import LocalHarness

    commits = 0

    def count(_session):
        nonlocal commits
        commits += 1

    harness = LocalHarness(db_session.bind)
    async with browser_case(harness) as c:
        await _stale_device(c)
        event.listen(Session, "after_commit", count)
        try:
            reply = await c.post("/refresh", {"request_id": c.operation_id(1)})
            assert reply.status_code == 200, reply.text
            without_touch, commits = commits, 0

            # Rotation stamps last_seen_at itself, on the frozen clock; a touch uses the wall clock.
            assert await _browser_device(c) == (OLD_IP, c.core.now)

            c.settings.secops_enabled = True
            reply = await c.post("/refresh", {"request_id": c.operation_id(2)})
            assert reply.status_code == 200, reply.text
            assert commits == without_touch + 1
        finally:
            event.remove(Session, "after_commit", count)


async def test_browser_refresh_never_touches_a_demo_device(db_session, secops_on):
    from tests.browser_session_cases import browser_case
    from tests.test_sessions_core import LocalHarness

    harness = LocalHarness(db_session.bind)
    async with browser_case(harness) as c:
        c.settings.secops_enabled = True
        await _stale_device(c)
        async with harness.observer() as session:
            (await session.get(User, c.core.user_id)).is_demo = True
            await session.commit()
        reply = await c.post("/refresh", {"request_id": c.operation_id(1)})
        assert reply.status_code == 200, reply.text
        assert (await _browser_device(c))[0] == OLD_IP


@pytest.mark.parametrize(
    "failure",
    [
        OperationalError("touch", {}, Exception("store outage")),
        ConnectionRefusedError("store outage"),
        TimeoutError("store outage"),
    ],
    ids=lambda failure: type(failure).__name__,
)
async def test_browser_refresh_survives_a_failed_touch(db_session, secops_on, monkeypatch, failure):
    """The rotation already committed: losing the advisory touch must not lose the new cookie."""
    from app.services import security_alerts
    from tests.browser_session_cases import browser_case
    from tests.test_sessions_core import LocalHarness

    async def fails(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(security_alerts, "touch_device_on_refresh", fails)
    harness = LocalHarness(db_session.bind)
    async with browser_case(harness) as c:
        c.settings.secops_enabled = True
        reply = await c.post("/refresh", {"request_id": c.operation_id(1)})
        assert reply.status_code == 200, reply.text


# --- Bearer decode ----------------------------------------------------------------------


async def test_bad_signature_is_signature(client, secops_on):
    forged = jwt.encode({"sub": str(uuid.uuid4()), "type": "access"}, "x" * 48, algorithm="HS256")
    assert (await client.get("/me", headers=_auth(forged))).status_code == 401
    (row,) = await _rows(SignalKind.TOKEN_INVALID)
    assert row.attrs == {"reason": "signature"}


@pytest.mark.parametrize("path", ["/me", "/admin/stats"])
@pytest.mark.parametrize(
    ("key", "algorithm"), [(None, "none"), ("x" * 64, "HS512")], ids=["alg-none", "wrong-alg"]
)
async def test_a_forged_algorithm_is_signature(client, secops_on, path, key, algorithm):
    forged = jwt.encode({"sub": str(uuid.uuid4()), "type": "access"}, key, algorithm=algorithm)
    assert (await client.get(path, headers=_auth(forged))).status_code == 401
    (row,) = await _rows(SignalKind.TOKEN_INVALID)
    assert row.attrs == {"reason": "signature"}


async def test_expired_token_emits_nothing(client, secops_on, monkeypatch):
    token, _, _ = await _ctx(client, "expired@example.com")
    claims = decode_token(token, expected_type="access")
    past = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)
    with monkeypatch.context() as m:
        m.setattr(tokens, "_now", lambda: past)
        expired = create_token(claims["sub"], "access", token_version=claims["tv"])

    assert (await client.get("/me", headers=_auth(expired))).status_code == 401
    assert await _rows(SignalKind.TOKEN_INVALID) == []


async def test_patient_token_on_admin_route_is_realm(client, secops_on):
    token, _, _ = await _ctx(client, "realm@example.com")
    assert (await client.get("/admin/stats", headers=_auth(token))).status_code == 401
    (row,) = await _rows(SignalKind.TOKEN_INVALID)
    assert row.attrs == {"reason": "realm"}


async def test_binding_refusal_is_realm_and_keeps_its_answer(client, secops_on, monkeypatch):
    def refused(*_args, **_kwargs):
        raise InvalidTokenBindingError("invalid session binding")

    monkeypatch.setattr(deps, "decode_token", refused)
    reply = await client.get("/me", headers=_auth("anything"))
    assert reply.status_code == 401
    assert reply.json()["detail"]["code"] == "invalid"
    (row,) = await _rows(SignalKind.TOKEN_INVALID)
    assert row.attrs == {"reason": "realm"}


# --- Personal access tokens -------------------------------------------------------------


async def test_pat_invalid_hashes_a_prefix_only(client, secops_on):
    raw = "dmk_" + "a1b2c3d4" * 6
    assert (await client.get("/api/v1/whoami", headers=_auth(raw))).status_code == 401
    (row,) = await _rows(SignalKind.PAT_INVALID)
    assert row.token_hash == pseudonym.token_hash(raw[:16])
    assert row.token_hash != pseudonym.token_hash(raw)
    assert row.user_id is None


async def test_a_token_without_the_prefix_is_not_a_pat_signal(client, secops_on):
    assert (await client.get("/api/v1/whoami", headers=_auth("nope"))).status_code == 401
    assert await _rows(SignalKind.PAT_INVALID) == []


async def test_pat_used_coalesces_per_token_network_hour(client, secops_on, monkeypatch):
    fixed = datetime.datetime(2026, 11, 6, 9, 30, tzinfo=datetime.UTC)
    monkeypatch.setattr(collector, "_now", lambda: fixed)
    token, _, _ = await _ctx(client, "patused@example.com")
    pat = await _mint(client, token, ["read"])
    for _ in range(5):
        assert (await client.get("/api/v1/whoami", headers=_auth(pat))).status_code == 200

    row = await _token_row(_user_id(token))
    (event_row,) = await _rows(SignalKind.PAT_USED)
    assert event_row.count == 5
    assert event_row.user_id == row.user_id
    assert event_row.token_hash == pseudonym.token_hash(str(row.id))
    assert event_row.network_hash is not None


async def test_pat_denied(client, secops_on):
    token, _, member_id = await _ctx(client, "patdenied@example.com")
    pat = await _mint(client, token, ["read"])
    reply = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70.0, "unit": "kg"},
        headers=_auth(pat),
    )
    assert reply.status_code == 403

    row = await _token_row(_user_id(token))
    (event_row,) = await _rows(SignalKind.PAT_DENIED)
    assert event_row.user_id == row.user_id
    assert event_row.token_hash == pseudonym.token_hash(str(row.id))


async def test_pat_denied_on_the_write_lock_recheck(client, secops_on):
    token, _, _ = await _ctx(client, "patrecheck@example.com")
    pat = await _mint(client, token, ["read"])
    row = await _token_row(_user_id(token))
    async with db.SessionLocal() as session:
        user = await session.get(User, row.user_id)
        caller = ApiCaller(
            user, row.family_id, frozenset(row.scopes), Principal.user(str(user.id)), row.id
        )
        with pytest.raises(HTTPException) as refused:
            await deps.refresh_api_caller(
                session, caller, f"Bearer {pat}", scope="measurements:write"
            )
    assert refused.value.status_code == 403

    (event_row,) = await _rows(SignalKind.PAT_DENIED)
    assert event_row.user_id == row.user_id
    assert event_row.token_hash == pseudonym.token_hash(str(row.id))


@pytest.mark.parametrize("window", ["api_rate_per_minute", "api_rate_per_day"])
async def test_pat_limited(client, secops_on, api_redis, monkeypatch, window):
    monkeypatch.setattr(get_settings(), window, 2)
    token, _, _ = await _ctx(client, f"{window.replace('_', '')}@example.com")
    pat = await _mint(client, token, ["read"])
    statuses = [
        (await client.get("/api/v1/whoami", headers=_auth(pat))).status_code for _ in range(3)
    ]
    assert statuses == [200, 200, 429]

    row = await _token_row(_user_id(token))
    (limited,) = await _rows(SignalKind.PAT_LIMITED)
    assert limited.user_id == row.user_id
    assert limited.token_hash == pseudonym.token_hash(str(row.id))
    (used,) = await _rows(SignalKind.PAT_USED)
    assert used.count == 2


# --- Foreign family ---------------------------------------------------------------------


GATES = (deps.require_family_access, deps.require_family_member, deps.require_family_admin)


def _member_gated(family_id: str) -> str:
    return f"/families/{family_id}/relationships/{uuid.uuid4()}"


@pytest.mark.parametrize("gate", GATES, ids=lambda gate: gate.__name__)
async def test_foreign_family_emits_with_a_target_hash(client, secops_on, gate):
    _, family_id, _ = await _ctx(client, f"owner-{gate.__name__}@example.com")
    outsider, _, _ = await _ctx(client, f"outsider-{gate.__name__}@example.com")
    async with db.SessionLocal() as session:
        current = await _current(_user_id(outsider), session)
        with pytest.raises(HTTPException) as refused:
            await gate(uuid.UUID(family_id), current, session)
    assert refused.value.status_code == 403

    (row,) = await _rows(SignalKind.ACCESS_FOREIGN_FAMILY)
    assert row.user_id == _user_id(outsider)
    assert row.target_hash == pseudonym.target_hash(family_id)


async def test_foreign_family_through_a_route_emits_once(client, secops_on):
    _, family_id, _ = await _ctx(client, "owner-route@example.com")
    outsider, _, _ = await _ctx(client, "outsider-route@example.com")
    reply = await client.get(f"/families/{family_id}/members", headers=_auth(outsider))
    assert reply.status_code == 403
    (row,) = await _rows(SignalKind.ACCESS_FOREIGN_FAMILY)
    assert row.count == 1


async def test_viewer_write_refusal_emits_nothing(client, secops_on):
    _, family_id, _ = await _ctx(client, "viewer-owner@example.com")
    viewer, _, _ = await _ctx(client, "viewer@example.com")
    await _add_membership(_user_id(viewer), family_id, Role.viewer)
    reply = await client.delete(_member_gated(family_id), headers=_auth(viewer))
    assert reply.status_code == 403
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


@pytest.mark.parametrize("role", [Role.viewer, Role.member])
async def test_member_admin_refusal_emits_nothing(client, secops_on, role):
    _, family_id, _ = await _ctx(client, f"admin-owner-{role.value}@example.com")
    member, _, _ = await _ctx(client, f"plain-{role.value}@example.com")
    await _add_membership(_user_id(member), family_id, role)
    reply = await client.patch(
        f"/units/{family_id}", json={"name": "Renamed"}, headers=_auth(member)
    )
    assert reply.status_code == 403
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


@pytest.mark.parametrize("gate", GATES, ids=lambda gate: gate.__name__)
async def test_demo_refusal_emits_nothing(client, secops_on, gate):
    _, family_id, _ = await _ctx(client, f"demo-owner-{gate.__name__}@example.com")
    demo, _, _ = await _ctx(client, f"demo-{gate.__name__}@example.com")
    async with db.SessionLocal() as session:
        (await session.get(User, _user_id(demo))).is_demo = True
        await session.commit()
        current = await _current(_user_id(demo), session)
        with pytest.raises(HTTPException) as refused:
            await gate(uuid.UUID(family_id), current, session)
    assert refused.value.status_code == 403
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


async def test_disabled_admin_refusal_runs_no_membership_query(client, monkeypatch):
    """Only the emit needs the re-check, so the off state keeps the refusal's one query."""
    calls = 0

    async def counted(*_args):
        nonlocal calls
        calls += 1
        return False

    _, family_id, _ = await _ctx(client, "off-owner@example.com")
    outsider, _, _ = await _ctx(client, "off-outsider@example.com")
    monkeypatch.setattr(deps, "user_is_member", counted)
    async with db.SessionLocal() as session:
        current = await _current(_user_id(outsider), session)
        with pytest.raises(HTTPException) as refused:
            await deps.require_family_admin(uuid.UUID(family_id), current, session)
    assert (refused.value.status_code, refused.value.detail) == (403, "requires owner/admin role")
    assert calls == 0


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
async def test_status_codes_are_unchanged(client, monkeypatch, enabled):
    monkeypatch.setattr(get_settings(), "secops_enabled", enabled)
    owner, family_id, _ = await _ctx(client, f"codes-owner-{enabled}@example.com")
    outsider, _, _ = await _ctx(client, f"codes-outsider-{enabled}@example.com")
    viewer, _, _ = await _ctx(client, f"codes-viewer-{enabled}@example.com")
    await _add_membership(_user_id(viewer), family_id, Role.viewer)

    foreign_read = await client.get(f"/families/{family_id}/members", headers=_auth(outsider))
    foreign_write = await client.delete(_member_gated(family_id), headers=_auth(outsider))
    foreign_admin = await client.patch(
        f"/units/{family_id}", json={"name": "Renamed"}, headers=_auth(outsider)
    )
    viewer_write = await client.delete(_member_gated(family_id), headers=_auth(viewer))
    viewer_admin = await client.patch(
        f"/units/{family_id}", json={"name": "Renamed"}, headers=_auth(viewer)
    )
    assert [
        (r.status_code, r.json()["detail"])
        for r in (foreign_read, foreign_write, foreign_admin, viewer_write, viewer_admin)
    ] == [
        (403, "not a member of this family"),
        (403, "not a member of this family"),
        (403, "requires owner/admin role"),
        (403, "read-only access — needs member role or higher"),
        (403, "requires owner/admin role"),
    ]
    assert (await client.get("/me", headers=_auth(owner))).status_code == 200


# --- Foreign family, refused ahead of the gates ------------------------------------------


FLAG_ROUTE = "/families/{}/genetic-variants"

# Every `{family_id}` route that refuses an outsider reports it, wherever the refusal sits. An
# entry may stay only if the route answers every caller alike, with that reason written here.
SILENT_TO_THE_DETECTOR: frozenset[tuple[str, str]] = frozenset()

# Reported from their own refusal rather than from a gate in `app/deps.py`, so the role and
# demo exclusions the gates get for free are pinned here.
REFUSED_OUTSIDE_THE_GATES = (
    ("DELETE", "/families/{family_id}/integrations/{integration_id}"),
    ("DELETE", "/families/{family_id}/measurements"),
    ("DELETE", "/families/{family_id}/measurements/{measurement_id}"),
    ("DELETE", "/units/{family_id}/connection-code"),
    ("GET", "/families/{family_id}/archive"),
    ("GET", "/families/{family_id}/erase-preview"),
    ("GET", "/families/{family_id}/exports/{job_id}/download"),
    ("GET", "/families/{family_id}/intake-submissions"),
    ("GET", "/families/{family_id}/integrations/oauth/{provider}/authorize"),
    ("GET", "/units/{family_id}/connection-code"),
    ("GET", "/units/{family_id}/connections"),
    ("PATCH", "/families/{family_id}/report-schedules/{schedule_id}"),
    ("POST", "/families/{family_id}/archive/import"),
    ("POST", "/families/{family_id}/collections/{collection_id}/share-links"),
    ("POST", "/families/{family_id}/documents/{document_id}/share-links"),
    ("POST", "/families/{family_id}/erase"),
    ("POST", "/families/{family_id}/exports/import"),
    ("POST", "/families/{family_id}/integrations/libreview"),
    ("POST", "/families/{family_id}/integrations/oauth/{provider}/complete"),
    ("POST", "/families/{family_id}/integrations/{integration_id}/sync"),
    ("POST", "/families/{family_id}/measurements"),
    ("POST", "/families/{family_id}/measurements/batch"),
    ("POST", "/families/{family_id}/measurements/import"),
    ("POST", "/families/{family_id}/measurements/import/preview"),
    ("POST", "/families/{family_id}/measurements/import/{run_id}/commit"),
    ("POST", "/families/{family_id}/members/{member_id}/intake-links"),
    ("POST", "/families/{family_id}/members/{member_id}/move-out"),
    ("POST", "/families/{family_id}/members/{member_id}/report-links"),
    ("POST", "/families/{family_id}/profile-sync"),
    ("POST", "/families/{family_id}/report-schedules"),
    ("POST", "/families/{family_id}/report-schedules/{schedule_id}/password"),
    ("POST", "/units/{family_id}/connection-code"),
    ("POST", "/units/{family_id}/connections"),
)

# A model validator the schema cannot state: exactly one of its two selectors.
BODIES = {("POST", "/units/{family_id}/connections"): {"target_family_id": str(uuid.uuid4())}}


def _family_operations() -> list[tuple[str, str]]:
    return sorted(
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        # The operator console is another realm: a patient's token is a 401 there, before any family.
        if "{family_id}" in route.path and not route.path.startswith("/admin/")
        for method in route.methods - {"HEAD", "OPTIONS"}
    )


async def _hide_flag(key: str) -> None:
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key=key, default_enabled=False, rules={}))
        await session.commit()


async def test_outsider_refused_by_a_feature_flag_emits_once(client, secops_on):
    _, family_id, _ = await _ctx(client, "flag-owner@example.com")
    outsider, _, _ = await _ctx(client, "flag-outsider@example.com")
    reply = await client.get(FLAG_ROUTE.format(family_id), headers=_auth(outsider))
    assert (reply.status_code, reply.json()["detail"]) == (404, "feature not available")

    (row,) = await _rows(SignalKind.ACCESS_FOREIGN_FAMILY)
    assert row.count == 1
    assert row.user_id == _user_id(outsider)
    assert row.target_hash == pseudonym.target_hash(family_id)


def _sample(schema: dict) -> object:
    """The smallest value a request schema accepts, so a route reaches its real refusal."""
    if "$ref" in schema:
        return _sample(app.openapi()["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]])
    for union in ("anyOf", "oneOf", "allOf"):
        if union in schema:
            return _sample(next(s for s in schema[union] if s.get("type") != "null"))
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "object":
            properties = schema.get("properties", {})
            return {name: _sample(properties[name]) for name in schema.get("required", [])}
        case "array":
            return [_sample(schema["items"]) for _ in range(schema.get("minItems", 0))]
        case "boolean":
            return False
        case "integer" | "number":
            return schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1)
    if schema.get("format") == "binary" or "contentMediaType" in schema:
        return b"probe"
    if schema.get("format") == "uuid":
        return str(uuid.uuid4())
    if schema.get("format") == "date":
        return "2026-01-02"
    if schema.get("format") == "date-time":
        return "2026-01-02T03:04:05Z"
    if schema.get("format") == "email":
        return "probe@example.com"
    return "a" * max(schema.get("minLength", 1), 1)


def _request_for(method: str, path: str, family_id: str) -> tuple[str, dict]:
    operation = app.openapi()["paths"].get(path, {}).get(method.lower(), {})
    parameters = {p["name"]: p for p in operation.get("parameters", [])}
    url = re.sub(
        r"\{([^}]+)\}",
        lambda found: (
            family_id if found[1] == "family_id" else str(_sample(parameters[found[1]]["schema"]))
        ),
        path,
    )
    query = {
        p["name"]: _sample(p["schema"])
        for p in parameters.values()
        if p["in"] == "query" and p.get("required")
    }
    args: dict = {"params": query}
    content = operation.get("requestBody", {}).get("content", {})
    if "application/json" in content:
        args["json"] = BODIES.get((method, path)) or _sample(content["application/json"]["schema"])
    elif "multipart/form-data" in content:
        form = _sample(content["multipart/form-data"]["schema"])
        args["data"] = {k: v for k, v in form.items() if not isinstance(v, bytes)}
        args["files"] = {k: ("probe.csv", v) for k, v in form.items() if isinstance(v, bytes)}
    return url, args


def _spy_on_emit(monkeypatch) -> list[SignalKind]:
    emitted: list[SignalKind] = []
    real_emit = deps.emit

    def spy(kind, **kwargs):
        emitted.append(kind)
        real_emit(kind, **kwargs)

    monkeypatch.setattr(deps, "emit", spy)
    return emitted


async def test_every_family_route_tells_the_detector(client, secops_on, monkeypatch):
    """The sweep behind `exfil.foreign_family_probe`: a route the rule cannot see must be named."""
    _, family_id, _ = await _ctx(client, "sweep-owner@example.com")
    outsider, _, _ = await _ctx(client, "sweep-outsider@example.com")
    emitted = _spy_on_emit(monkeypatch)
    counts: dict[tuple[str, str], int] = {}
    statuses: dict[tuple[str, str], int] = {}
    retired: dict[tuple[str, str], tuple[int, str]] = {}
    for method, path in _family_operations():
        url, args = _request_for(method, path, family_id)
        emitted.clear()
        reply = await client.request(method, url, headers=_auth(outsider), **args)
        if retired_operation(method, path):
            # A retired link route answers its fixed 410 before any family read, so
            # it has no family refusal to report.
            retired[method, path] = (reply.status_code, reply.json()["detail"]["code"])
            assert SignalKind.ACCESS_FOREIGN_FAMILY not in emitted
            continue
        statuses[method, path] = reply.status_code
        counts[method, path] = emitted.count(SignalKind.ACCESS_FOREIGN_FAMILY)

    # The retired link routes are hosted operations; the core has none.
    assert set(retired.values()) == ({(410, "legacy_link_retired")} if hosted() else set())

    # A 422 never reached the refusal, so its silence would prove nothing.
    assert {op: code for op, code in statuses.items() if code not in (403, 404)} == {}
    assert {
        operation for operation, count in counts.items() if count == 0
    } == SILENT_TO_THE_DETECTOR
    assert {count for operation, count in counts.items() if count} == {1}


@pytest.mark.parametrize("role", [Role.viewer, Role.member])
async def test_a_member_refused_outside_the_gates_emits_nothing(
    client, secops_on, monkeypatch, role
):
    _, family_id, _ = await _ctx(client, f"silent-owner-{role.value}@example.com")
    member, _, _ = await _ctx(client, f"silent-{role.value}@example.com")
    await _add_membership(_user_id(member), family_id, role)
    emitted = _spy_on_emit(monkeypatch)
    for method, path in REFUSED_OUTSIDE_THE_GATES:
        url, args = _request_for(method, path, family_id)
        await client.request(method, url, headers=_auth(member), **args)
    assert SignalKind.ACCESS_FOREIGN_FAMILY not in emitted


async def test_a_demo_account_refused_outside_the_gates_emits_nothing(
    client, secops_on, monkeypatch
):
    _, family_id, _ = await _ctx(client, "silent-demo-owner@example.com")
    demo, _, _ = await _ctx(client, "silent-demo@example.com")
    async with db.SessionLocal() as session:
        (await session.get(User, _user_id(demo))).is_demo = True
        await session.commit()
    emitted = _spy_on_emit(monkeypatch)
    for method, path in REFUSED_OUTSIDE_THE_GATES:
        url, args = _request_for(method, path, family_id)
        await client.request(method, url, headers=_auth(demo), **args)
    assert SignalKind.ACCESS_FOREIGN_FAMILY not in emitted


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/families/{family_id}/profile-sync"),
        ("GET", "/families/{family_id}/erase-preview"),
        ("GET", "/units/{family_id}/connection-code"),
    ],
)
async def test_a_refusal_outside_the_gates_names_the_caller_and_the_family(
    client, secops_on, method, path
):
    _, family_id, _ = await _ctx(client, "named-owner@example.com")
    outsider, _, _ = await _ctx(client, "named-outsider@example.com")
    url, args = _request_for(method, path, family_id)
    assert (await client.request(method, url, headers=_auth(outsider), **args)).status_code == 404

    (row,) = await _rows(SignalKind.ACCESS_FOREIGN_FAMILY)
    assert row.count == 1
    assert row.user_id == _user_id(outsider)
    assert row.target_hash == pseudonym.target_hash(family_id)


async def test_a_refusal_outside_the_gates_answers_the_same_on_and_off(client, monkeypatch):
    _, family_id, _ = await _ctx(client, "same-owner@example.com")
    outsider, _, _ = await _ctx(client, "same-outsider@example.com")

    async def answers() -> list[tuple[int, bytes]]:
        replies = []
        for method, path in REFUSED_OUTSIDE_THE_GATES:
            url, args = _request_for(method, path, family_id)
            reply = await client.request(method, url, headers=_auth(outsider), **args)
            replies.append((reply.status_code, reply.content))
        return replies

    silent = await answers()
    monkeypatch.setattr(get_settings(), "secops_enabled", True)
    assert await answers() == silent


async def test_a_disabled_helper_runs_no_query(client, monkeypatch):
    """The off state keeps every refusal's own queries, so a family's cost stays as it was."""
    outsider, _, _ = await _ctx(client, "helper-off@example.com")
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args):
        statements.append(statement)

    async with db.SessionLocal() as session:
        event.listen(session.sync_session.bind, "before_cursor_execute", count)
        try:
            await deps.note_foreign_refusal(session, _user_id(outsider), uuid.uuid4())
        finally:
            event.remove(session.sync_session.bind, "before_cursor_execute", count)
    assert statements == []
    assert collector.health().buffered == 0


async def test_the_helper_flushes_no_pending_write(client, secops_on):
    """A refusal can run with writes staged, and flushing one here could turn it into a 500."""
    outsider, _, _ = await _ctx(client, "helper-flush@example.com")
    async with db.SessionLocal() as session:
        user = await session.get(User, _user_id(outsider))
        user.display_name = "Staged"
        await deps.note_foreign_refusal(session, user.id, uuid.uuid4())
        assert user in session.dirty


@pytest.mark.parametrize(
    "fault",
    [
        OperationalError("SELECT 1", {}, Exception("connection reset")),
        ConnectionResetError("connection reset"),
        TimeoutError("statement timeout"),
    ],
    ids=["database", "socket", "timeout"],
)
async def test_a_sensor_fault_keeps_the_gates_refusal(client, secops_on, monkeypatch, fault):
    """The gate's own check passed, so its refusal stands whatever the sensor's re-check meets."""
    _, family_id, _ = await _ctx(client, "fault-owner@example.com")
    outsider, _, _ = await _ctx(client, "fault-outsider@example.com")
    real_check = deps.user_is_member
    calls = 0

    async def second_check_fails(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise fault
        return await real_check(*args)

    monkeypatch.setattr(deps, "user_is_member", second_check_fails)
    degraded = collector.health().degraded
    reply = await client.get(f"/families/{family_id}/members", headers=_auth(outsider))

    assert (reply.status_code, reply.json()["detail"]) == (403, "not a member of this family")
    assert calls == 2
    assert collector.health().degraded == degraded + 1
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


async def test_a_sensor_fault_keeps_every_refusal_outside_the_gates(client, monkeypatch):
    _, family_id, _ = await _ctx(client, "fault-routes-owner@example.com")
    outsider, _, _ = await _ctx(client, "fault-routes-outsider@example.com")

    async def answers() -> list[tuple[str, int, bytes]]:
        replies = []
        for method, path in REFUSED_OUTSIDE_THE_GATES:
            url, args = _request_for(method, path, family_id)
            reply = await client.request(method, url, headers=_auth(outsider), **args)
            replies.append((path, reply.status_code, reply.content))
        return replies

    async def check_fails(*_args):
        raise OperationalError("SELECT 1", {}, Exception("connection reset"))

    healthy = await answers()
    monkeypatch.setattr(get_settings(), "secops_enabled", True)
    monkeypatch.setattr(deps, "user_is_member", check_fails)
    degraded = collector.health().degraded
    assert await answers() == healthy
    assert collector.health().degraded == degraded + len(REFUSED_OUTSIDE_THE_GATES)


async def test_member_refused_by_a_hidden_feature_emits_nothing(client, secops_on):
    token, family_id, _ = await _ctx(client, "hidden-member@example.com")
    await _hide_flag("genetics")
    reply = await client.get(FLAG_ROUTE.format(family_id), headers=_auth(token))
    assert (reply.status_code, reply.json()["detail"]) == (404, "feature not available")
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


async def test_viewer_refused_by_a_write_flag_emits_nothing(client, secops_on):
    _, family_id, _ = await _ctx(client, "flag-viewer-owner@example.com")
    viewer, _, _ = await _ctx(client, "flag-viewer@example.com")
    await _add_membership(_user_id(viewer), family_id, Role.viewer)
    reply = await client.post(
        FLAG_ROUTE.format(family_id), json={"gene": "BRCA1"}, headers=_auth(viewer)
    )
    assert (reply.status_code, reply.json()["detail"]) == (404, "feature not available")
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


async def test_demo_refused_by_a_feature_flag_emits_nothing(client, secops_on):
    _, family_id, _ = await _ctx(client, "flag-demo-owner@example.com")
    demo, _, _ = await _ctx(client, "flag-demo@example.com")
    async with db.SessionLocal() as session:
        (await session.get(User, _user_id(demo))).is_demo = True
        await session.commit()
    reply = await client.get(FLAG_ROUTE.format(family_id), headers=_auth(demo))
    assert reply.status_code == 404
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


async def test_flag_refusal_without_a_family_emits_nothing(client, secops_on):
    token, _, _ = await _ctx(client, "flag-account@example.com")
    request = Request({"type": "http", "method": "GET", "path_params": {}})
    async with db.SessionLocal() as session:
        current = await _current(_user_id(token), session)
        with pytest.raises(HTTPException) as refused:
            await deps.require_flag("not_a_registered_flag")(request, current, session)
    assert refused.value.status_code == 404
    assert await _rows(SignalKind.ACCESS_FOREIGN_FAMILY) == []


async def test_disabled_flag_refusal_runs_no_membership_query(client, monkeypatch):
    """Only the emit needs the re-check, so the off state keeps the refusal's own queries."""
    calls = 0

    async def counted(*_args):
        nonlocal calls
        calls += 1
        return False

    _, family_id, _ = await _ctx(client, "flag-off-owner@example.com")
    outsider, _, _ = await _ctx(client, "flag-off-outsider@example.com")
    monkeypatch.setattr(deps, "user_is_member", counted)
    reply = await client.get(FLAG_ROUTE.format(family_id), headers=_auth(outsider))
    assert (reply.status_code, reply.json()["detail"]) == (404, "feature not available")
    assert calls == 0
