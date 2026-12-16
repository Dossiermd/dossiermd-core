"""A person's own account activity, and whether they hold a second factor."""

import datetime
import json
import uuid

import pytest
from sqlalchemy import text

from app import db
from app.api.users import security_activity_statement
from app.models.audit import SECURITY_ACTIVITY_ACTIONS, ActorType, AuditAction, AuditLog
from app.models.user import User
from app.schemas import AuditEntryOut
from tests.account_acceptance import valid_acceptance
from tests.claim_helpers import PASSWORD
from tests.erasure_helpers import _add_co_member, _auth, _ctx
from tests.recent_auth_cases import add_passkey

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("memory_auth_policy")]

NOW = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)


async def _me(client, token) -> dict:
    return (await client.get("/me", headers=_auth(token))).json()


async def _row(actor_id, action=AuditAction.login, *, at=NOW, **fields) -> uuid.UUID:
    fields.setdefault("actor_type", ActorType.user)
    row = AuditLog(id=uuid.uuid4(), actor_id=str(actor_id), action=action, created_at=at, **fields)
    async with db.SessionLocal() as session:
        session.add(row)
        await session.commit()
        return row.id


async def _activity(client, token, **params):
    return await client.get("/me/security-activity", headers=_auth(token), params=params)


async def _session_count_free(client, token) -> list[dict]:
    response = await _activity(client, token, limit=100)
    assert response.status_code == 200, response.text
    return response.json()


async def test_only_your_own_listed_rows_appear(client, mail):
    token, fid = await _ctx(client, "activity-own@example.com")
    co_member = await _add_co_member(client, token, fid, "activity-co@example.com", mail=mail)
    me, them = (await _me(client, token))["id"], (await _me(client, co_member))["id"]
    mine = await _row(me, AuditAction.password_change, ip="203.0.113.7", client="Firefox on Linux")
    await _row(them, AuditAction.password_change, family_id=uuid.UUID(fid))
    await _row(me, AuditAction.record_read, family_id=uuid.UUID(fid))
    await _row(fid, AuditAction.login, family_id=uuid.UUID(fid))

    rows = await _session_count_free(client, token)

    assert [row["id"] for row in rows if row["id"] == str(mine)] == [str(mine)]
    listed = {row["action"] for row in rows}
    assert "record_read" not in listed
    assert set(rows[0]) == {"id", "at", "action", "ip", "client"}
    target = next(row for row in rows if row["id"] == str(mine))
    assert target["ip"] == "203.0.113.7"
    assert target["client"] == "Firefox on Linux"
    assert {row["id"] for row in rows} & {
        row["id"] for row in await _session_count_free(client, co_member)
    } == set()


async def test_a_worker_written_row_about_you_appears(client):
    token, _ = await _ctx(client, "activity-worker@example.com")
    me = (await _me(client, token))["id"]
    released = await _row(me, AuditAction.password_reset_hold_released, actor_type=ActorType.worker)
    cancelled = await _row(
        me, AuditAction.password_reset_hold_cancelled, actor_type=ActorType.worker
    )
    rows = {row["id"]: row for row in await _session_count_free(client, token)}
    assert rows[str(released)]["action"] == "password_reset_hold_released"
    assert rows[str(cancelled)]["ip"] is None


async def test_what_the_account_shared_shows_up(client):
    """A rescued owner can see the invitations, links and grants made
    while someone else held the account."""
    token, _ = await _ctx(client, "activity-shared@example.com")
    me = (await _me(client, token))["id"]
    shared = {
        await _row(me, action)
        for action in (
            AuditAction.invitation_create,
            AuditAction.report_link_create,
            AuditAction.connection_request,
            AuditAction.break_glass_grant,
        )
    }
    listed = {uuid.UUID(row["id"]) for row in await _session_count_free(client, token)}
    assert shared <= listed


async def test_paging_is_stable_across_tied_timestamps(client):
    token, _ = await _ctx(client, "activity-page@example.com")
    me = (await _me(client, token))["id"]
    ids = {await _row(me) for _ in range(7)}
    seen: list[str] = []
    before = None
    while True:
        params = {"limit": 3} | ({"before": before} if before else {})
        page = (await _activity(client, token, **params)).json()
        page = [row for row in page if uuid.UUID(row["id"]) in ids]
        if not page:
            break
        assert len(page) <= 3
        seen += [row["id"] for row in page]
        before = page[-1]["id"]
    assert len(seen) == len(set(seen)) == 7
    assert seen == sorted(seen, reverse=True)


async def test_limit_is_capped_and_defaults_to_fifty(client):
    token, _ = await _ctx(client, "activity-limit@example.com")
    me = (await _me(client, token))["id"]
    for _ in range(55):
        await _row(me)
    assert len((await _activity(client, token)).json()) == 50
    assert len((await _activity(client, token, limit=100)).json()) >= 55
    assert (await _activity(client, token, limit=101)).status_code == 422
    assert (await _activity(client, token, limit=0)).status_code == 422


async def test_someone_elses_cursor_reveals_nothing(client):
    token, _ = await _ctx(client, "activity-cursor@example.com")
    other, _ = await _ctx(client, "activity-cursor-2@example.com")
    foreign = await _row((await _me(client, other))["id"], at=NOW + datetime.timedelta(days=1))
    assert (await _activity(client, token, before=str(foreign))).json() == []
    assert (await _activity(client, token, before=str(uuid.uuid4()))).json() == []


async def test_a_failed_sign_in_shows_up_with_where_it_came_from(client):
    token, _ = await _ctx(client, "activity-failed@example.com")
    refused = await client.post(
        "/auth/login",
        json={"email": "activity-failed@example.com", "password": "wrong horse battery"},
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0"},
    )
    assert refused.status_code in {400, 401}, refused.text
    rows = await _session_count_free(client, token)
    failed = [row for row in rows if row["action"] == "login_failed"]
    assert len(failed) == 1
    assert failed[0]["client"]


async def test_demo_reads_an_empty_feed(client):
    """Every demo visitor is the same login, so the feed would show
    one visitor's address and device to the next. Demo reads succeed and list nothing."""
    token, _ = await _ctx(client, "activity-demo@example.com")
    me = (await _me(client, token))["id"]
    await _row(me, AuditAction.session_reuse, ip="203.0.113.9", client="Chrome on macOS")
    await _row(me, AuditAction.logout, ip="203.0.113.10", client="Safari on iOS")
    async with db.SessionLocal() as session:
        (await session.get(User, uuid.UUID(me))).is_demo = True
        await session.commit()
    response = await _activity(client, token)
    assert response.status_code == 200
    assert response.json() == []


async def test_it_needs_a_session(client):
    assert (await client.get("/me/security-activity")).status_code == 401


async def test_the_family_audit_projection_stays_without_network_evidence():
    assert not {"ip", "client", "subject_key"} & set(AuditEntryOut.model_fields)


async def test_mfa_enrolled_for_none_passkey_and_totp(client):
    token, fid = await _ctx(client, "activity-mfa@example.com")
    me = await _me(client, token)
    assert me["mfa_enrolled"] is False

    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(me["id"]))
        user.totp_enabled, user.totp_secret = True, b"synthetic"
        await session.commit()
    assert (await _me(client, token))["mfa_enrolled"] is True

    async with db.SessionLocal() as session:
        (await session.get(User, uuid.UUID(me["id"]))).totp_enabled = False
        await session.commit()
    assert (await _me(client, token))["mfa_enrolled"] is False

    actor = type("Actor", (), {"user_id": uuid.UUID(me["id"])})
    await add_passkey(actor)
    assert (await _me(client, token))["mfa_enrolled"] is True
    patched = await client.patch("/me", headers=_auth(token), json={"display_name": "Renamed"})
    assert patched.json()["mfa_enrolled"] is True


async def test_the_label_fixture_covers_exactly_the_closed_list():
    fixture = json.loads(open("tests/fixtures/security_activity_v1.json").read())
    assert set(fixture["labels"]) == {action.value for action in SECURITY_ACTIVITY_ACTIONS}
    assert len(SECURITY_ACTIVITY_ACTIONS) == 31
    assert fixture["fallback"] == "Account activity"
    assert fixture["labels"]["login"] == "Signed in"
    assert fixture["labels"]["login_failed"] == "Failed sign-in attempt"
    assert fixture["labels"]["twofa_enable"] == "Turned on authenticator app"
    # Sharing creation is listed, so a rescued owner can find it.
    assert fixture["labels"]["invitation_create"] == "Invited someone to your family"
    assert fixture["labels"]["share_link_create"] == "Shared a document link"
    for label in fixture["labels"].values():
        assert label[0].isupper() and not label.endswith(".")


@pytest.mark.pg
async def test_the_query_uses_the_partial_index(pg_client):
    response = await pg_client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": f"activity-{uuid.uuid4().hex}@example.com",
            "password": PASSWORD,
            "display_name": "Plan",
            "family_name": "Plan",
            "country": "GB",
        },
    )
    assert response.status_code == 201, response.text
    me = (await _me(pg_client, response.json()["access_token"]))["id"]
    statement = security_activity_statement(uuid.UUID(me), limit=50, cursor=None)
    compiled = statement.compile(
        dialect=db.SessionLocal.kw["bind"].dialect, compile_kwargs={"literal_binds": True}
    )
    async with db.SessionLocal() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(await session.scalars(text(f"EXPLAIN {compiled}")))
        await session.rollback()
    assert "ix_audit_logs_actor_security" in plan
