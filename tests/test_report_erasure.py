"""Pending erasure denies every new report disclosure.

The shared family's key still exists while a person's sweep is withheld, so each report
entrance must refuse BEFORE decrypt, password/KDF work, token generation or link insert.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db
from app.models.report import ProfileShareLink
from tests.capability_client import report_content, report_meta
from tests.policy_assertions import no_policy_effects
from tests.report_erasure_helpers import (
    CAPABILITY_UNAVAILABLE,
    REPORT_UNAVAILABLE,
    make_report_erasure_case,
)
from tests.report_review_cases import enforced_mode  # noqa: F401 — fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("frozen_app_clock", "enforced_mode")]

PENDING = ["pending_person", "pending_family", "pending_login", "ledger_only"]


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["mint", "assembly", "read", "meta", "preview", "hub"])
@pytest.mark.parametrize("state", PENDING)
async def test_report_erasure_is_checked_before_effects(client, monkeypatch, entry, state):
    case = await make_report_erasure_case(
        client, state=state, kind="hub" if entry == "hub" else "ordinary"
    )
    before = await case.counts()
    with no_policy_effects(monkeypatch) as effects:
        response = await case.call(entry)
    assert response.status_code == 404, response.text
    assert response.headers["cache-control"].startswith("no-store")
    effects.assert_zero()
    assert await case.counts() == before
    detail = response.json()["detail"]
    if entry in ("read", "meta"):
        assert detail == CAPABILITY_UNAVAILABLE
    elif state == "pending_family" and entry in ("mint", "hub"):
        # The target-family denial precedes the subject check and keeps its copy.
        assert detail == "feature not available"
    else:
        assert detail == REPORT_UNAVAILABLE


@pytest.mark.parametrize("state", ["missing", "foreign"])
@pytest.mark.parametrize("entry", ["mint", "assembly", "preview"])
async def test_missing_and_foreign_subjects_share_the_fixed_refusal(
    client, monkeypatch, entry, state
):
    case = await make_report_erasure_case(client, state=state)
    before = await case.counts()
    with no_policy_effects(monkeypatch) as effects:
        response = await case.call(entry)
    assert (response.status_code, response.json()["detail"]) == (404, REPORT_UNAVAILABLE)
    effects.assert_zero()
    assert await case.counts() == before


@pytest.mark.parametrize("state", PENDING)
async def test_direct_report_services_refuse_pending_subject(client, monkeypatch, state):
    from app.security.principal import Principal
    from app.services.report_share import (
        ReportUnavailableError,
        assemble_report,
        build_report,
        create_report_link,
        resolve_active_report,
    )

    case = await make_report_erasure_case(client, state=state)
    fid, mid = uuid.UUID(case.family_id), uuid.UUID(case.member_id)
    with no_policy_effects(monkeypatch) as effects:
        async with db.SessionLocal() as session:
            with pytest.raises(ReportUnavailableError):
                await assemble_report(
                    session,
                    family_id=fid,
                    member_id=mid,
                    sections=["records"],
                    principal=Principal.user(case.owner_id),
                    reason="report print/preview",
                )
            await session.rollback()
            if state == "pending_family":
                # The target-family policy refuses before the subject check.
                with pytest.raises(HTTPException) as refused:
                    await create_report_link(
                        session,
                        family_id=fid,
                        member_id=mid,
                        sections=["records"],
                        expires_in_days=7,
                        created_by_user_id=uuid.UUID(case.owner_id),
                        principal=Principal.user(case.owner_id),
                    )
                assert refused.value.status_code == 404
            else:
                with pytest.raises(ReportUnavailableError):
                    await create_report_link(
                        session,
                        family_id=fid,
                        member_id=mid,
                        sections=["records"],
                        expires_in_days=7,
                        created_by_user_id=uuid.UUID(case.owner_id),
                        principal=Principal.user(case.owner_id),
                    )
            await session.rollback()
            assert await resolve_active_report(session, case.raw_token) is None
            await session.rollback()
            stored = await session.get(ProfileShareLink, case.link_id)
            if stored is None:
                # The real person cut already deleted its capability rows.
                assert state == "pending_person"
                detached = ProfileShareLink(id=case.link_id, family_id=fid, member_id=mid)
                with pytest.raises(HTTPException) as gone:
                    await build_report(session, detached)
                assert gone.value.status_code == 404
            else:
                with pytest.raises(ReportUnavailableError):
                    await build_report(session, stored)
            await session.rollback()
    effects.assert_zero()


async def test_live_subject_still_mints_assembles_and_reads(client, monkeypatch):
    from app.services.share_link import hash_token

    case = await make_report_erasure_case(client, state="live")
    async with db.SessionLocal() as session:
        stored = await session.get(ProfileShareLink, case.link_id)
        assert stored.token == hash_token(case.raw_token) != case.raw_token
    with no_policy_effects(monkeypatch) as effects:
        minted = await case.call("mint")
    assert minted.status_code == 201, minted.text
    assert minted.json()["token"] and minted.json()["password"]
    # The preview and both reviewed reassemblies (before and after the
    # password preparation) open the boundary; still one token.
    assert effects.tokens == 1 and effects.boundary_opens == 3
    meta = await case.call("meta")
    assert meta.status_code == 200 and meta.json()["requires_password"] is True
    with no_policy_effects(monkeypatch) as effects:
        read = await case.call("read")
    assert read.status_code == 200, read.text
    assert [r["title"] for r in read.json()["records"]] == ["Asthma"]
    assert effects.boundary_opens == 1
    preview = await case.call("preview")
    assert preview.status_code == 200 and preview.json()["records"]
    assembled = await case.call("assembly")
    assert assembled.status_code == 200 and assembled.json()["records"]

    # A condition-scoped link still carries only its own condition.
    scoped = await make_report_erasure_case(client, state="live", kind="condition")
    other = await client.post(
        f"/families/{scoped.family_id}/records",
        json={"member_id": scoped.member_id, "record_type": "condition", "title": "Other"},
        headers=scoped.auth_headers,
    )
    assert other.status_code == 201, other.text
    scoped_read = await scoped.call("read")
    assert [r["title"] for r in scoped_read.json()["records"]] == ["Asthma"]


async def test_live_emergency_private_opt_in_is_preserved(client):
    case = await make_report_erasure_case(client, state="live", kind="emergency")
    private = await client.post(
        f"/families/{case.family_id}/records",
        json={
            "member_id": case.member_id,
            "record_type": "condition",
            "title": "Private condition",
            "exclude_from_processing": True,
        },
        headers=case.auth_headers,
    )
    assert private.status_code == 201, private.text
    read = await case.call("read")
    assert read.status_code == 200, read.text
    assert "Private condition" in [r["title"] for r in read.json()["records"]]


async def test_live_wrong_password_still_asks_for_it(client):
    case = await make_report_erasure_case(client, state="live")
    wrong = await report_content(client, case.raw_token, password="not-it")
    assert (wrong.status_code, wrong.json()["detail"]) == (401, "password_incorrect")


@pytest.mark.parametrize("state", ["ledger_only", "pending_login", "pending_family"])
async def test_public_refusals_are_indistinguishable(client, monkeypatch, state):
    case = await make_report_erasure_case(client, state=state)
    revoked = await make_report_erasure_case(client, state="live")
    async with db.SessionLocal() as session:
        link = await session.get(ProfileShareLink, revoked.link_id)
        link.revoked_at = link.created_at
        await session.commit()
    shapes = set()
    with no_policy_effects(monkeypatch) as effects:
        for token in (case.raw_token, revoked.raw_token, "unknown-" + uuid.uuid4().hex):
            for read in (report_content, report_meta):
                response = await (
                    read(client, token, password="guess")
                    if read is report_content
                    else read(client, token)
                )
                shapes.add(
                    (
                        response.status_code,
                        json.dumps(response.json()["detail"], sort_keys=True),
                        response.headers["cache-control"],
                    )
                )
    assert shapes == {(404, json.dumps(CAPABILITY_UNAVAILABLE), "no-store")}
    effects.assert_zero()


@pytest.mark.security_foundation
async def test_release_route_evidence_runs_guarded_handler(client, monkeypatch):
    """The real guard runs before every observed effect, on denied and live controls."""
    from app.security import boundary
    from app.services import report_share, share_link

    order: list[str] = []
    guard = report_share.subject_erasure_pending

    async def observed_guard(*args, **kwargs):
        order.append("guard")
        return await guard(*args, **kwargs)

    monkeypatch.setattr(report_share, "subject_erasure_pending", observed_guard)
    for target, field in (
        ("app.services.share_link.generate_share_password", "token"),
        ("app.api.public.check_share_password", "password"),
    ):
        original = getattr(share_link, target.rsplit(".", 1)[1])

        def wrapped(*args, _original=original, _field=field, **kwargs):
            order.append(_field)
            return _original(*args, **kwargs)

        monkeypatch.setattr(target, wrapped)
    opener = boundary.open_family_cipher

    def opened(*args, **kwargs):
        order.append("decrypt")
        return opener(*args, **kwargs)

    monkeypatch.setattr(report_share, "open_family_cipher", opened)

    live = await make_report_erasure_case(client, state="live")
    for entry, effect in (("mint", "token"), ("read", "password")):
        order.clear()
        response = await live.call(entry)
        assert response.status_code in (200, 201), response.text
        assert "guard" in order and effect in order
        assert order.index("guard") < order.index(effect)
    order.clear()
    wrong = await report_content(client, live.raw_token, password="not-it")
    assert wrong.status_code == 401
    assert order.index("guard") < order.index("password")
    denied = await make_report_erasure_case(client, state="ledger_only")
    for entry in ("mint", "read", "meta", "preview"):
        order.clear()
        response = await denied.call(entry)
        assert response.status_code == 404, response.text
        assert order and set(order) == {"guard"}, (entry, order)


async def test_pending_subject_rows_stay_unchanged_after_refusals(client):
    case = await make_report_erasure_case(client, state="ledger_only")
    before = await case.counts()
    for entry in ("mint", "read", "meta", "preview", "assembly"):
        assert (await case.call(entry)).status_code == 404
    assert await case.counts() == before
    async with db.SessionLocal() as session:
        link = await session.scalar(
            select(ProfileShareLink).where(ProfileShareLink.id == case.link_id)
        )
        assert link is not None and link.access_count == 0


@pytest.mark.parametrize("state", ["ledger_only", "pending_login", "pending_family"])
@pytest.mark.parametrize("entry", ["open", "meta", "content"])
async def test_capability_report_routes_refuse_an_erasing_subject(client, entry, state):
    """The capability handle routes share the erasure guard: opening, or using a handle opened while the
    subject was live, answers the uniform capability 404 once its erasure is pending."""
    from app.deps import get_redis
    from app.main import app
    from tests.capability_helpers import HandleStore, open_handle
    from tests.report_erasure_helpers import apply_state

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    case = await make_report_erasure_case(client, state="live")
    handle = None if entry == "open" else await open_handle(client, "report", case.raw_token)
    await apply_state(case, state)
    before = await case.counts()
    if entry == "open":
        response = await client.post(
            "/capabilities/open", json={"purpose": "report", "token": case.raw_token}
        )
    else:
        response = await client.post(
            f"/capabilities/report/{entry}",
            json={},
            headers={"X-Capability-Handle": handle, "X-Share-Password": case.password or ""},
        )
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": {"code": "capability_unavailable"}}
    assert response.headers["cache-control"].startswith("no-store")
    assert await case.counts() == before


@pytest.mark.parametrize(
    ("entry", "keyed"),
    [
        ("seat", False),
        ("relationship", False),
        ("relate", False),
        ("seat", True),
        ("relate", True),
    ],
)
async def test_family_row_lock_follows_the_family_crypto_lock(client, entry, keyed):
    """Report reads, the erasure guard and the family cut take the family
    crypto lock, then a row lock on the family row. A member/edge writer that took the row
    FOR UPDATE first and the crypto lock later (a cause-of-death record) deadlocked against
    them. SQLite has no row locks, so this pins the ORDER: every exclusive family-row lock
    those writers take runs with that family's crypto lock already held. The PostgreSQL
    blocking proof is tests/test_report_erasure_pg.py::test_member_create_and_public_report_
    read_do_not_deadlock.

    With an Idempotency-Key the receipt INSERT holds FOR KEY SHARE on the caller's users row,
    which a cut's successor FOR UPDATE (advisory lock already held) waits on, so the receipt
    must also be written with the family crypto lock held."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.models.family import Family
    from app.models.idempotency import IdempotencyKey
    from app.security.locks import _HELD
    from tests.test_breakglass import _auth, _register

    token, fid, me = await _register(client, f"rowlock-{entry}-{keyed}@example.com")
    family_id = uuid.UUID(fid)
    if entry == "seat":
        async with db.SessionLocal() as session:
            (await session.get(Family, family_id)).member_seats = 50
            await session.commit()
    other = None
    if entry == "relate":
        added = await client.post(
            f"/families/{fid}/members", json={"display_name": "Mum"}, headers=_auth(token)
        )
        assert added.status_code == 201, added.text
        other = added.json()["id"]
    held_at_row_lock: list[bool] = []

    def watch(state) -> None:
        arg = getattr(state.statement, "_for_update_arg", None)
        if not state.is_select or arg is None or arg.read:
            return
        if any(getattr(f, "name", None) == "families" for f in state.statement.get_final_froms()):
            held_at_row_lock.append(family_id in state.session.info.get(_HELD, {}))

    held_at_receipt: list[bool] = []

    def watch_receipt(session, _context, _instances) -> None:
        if any(isinstance(obj, IdempotencyKey) for obj in session.new):
            held_at_receipt.append(family_id in session.info.get(_HELD, {}))

    headers = _auth(token) | ({"Idempotency-Key": f"rowlock-{uuid.uuid4()}"} if keyed else {})
    event.listen(Session, "do_orm_execute", watch)
    event.listen(Session, "before_flush", watch_receipt)
    try:
        if entry == "relate":
            response = await client.post(
                f"/families/{fid}/relationships",
                json={"from_member_id": other, "to_member_id": me, "relation_type": "parent"},
                headers=headers,
            )
        else:
            body: dict = {
                "display_name": "Dad",
                "is_deceased": True,
                "cause_of_death": "Stroke",  # the record's write cipher takes the crypto lock
            }
            if entry == "relationship":
                body["relationship"] = {
                    "other_member_id": me,
                    "relation_type": "parent",
                    "new_is_parent": True,
                }
            response = await client.post(f"/families/{fid}/members", json=body, headers=headers)
    finally:
        event.remove(Session, "do_orm_execute", watch)
        event.remove(Session, "before_flush", watch_receipt)
    assert response.status_code == 201, response.text
    assert held_at_row_lock and all(held_at_row_lock), held_at_row_lock
    assert held_at_receipt == ([True] if keyed else []), held_at_receipt
