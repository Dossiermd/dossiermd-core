"""Erasure cuts serialize with every report release on real PostgreSQL.

Requires migrated PostgreSQL and the pg_race harness. The
actual lock winner defines the permitted disclosure: cut-first makes zero forbidden
effects; release-first cannot leave a usable link after the cut. No SQLite result is
evidence of these blocking edges.
"""

from __future__ import annotations

import asyncio
import datetime
import sys
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text, update

from app import db
from app.models.breakglass import BreakGlassRequest
from app.models.family import FamilyMember
from app.models.report import ProfileShareLink, ReportSchedule
from app.security.envelope import FamilyCipher
from tests.capability_client import HANDLE, report_content
from tests.capability_helpers import link_token, open_handle
from tests.report_erasure_helpers import PASSWORD, parked_mail
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
    reviewed_template,
)
from tests.test_breakglass import _add_co_member, _connect, _register

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enforced_mode"),
]
_actor: ContextVar[str | None] = ContextVar("report_cut_racer", default=None)
_ELAPSED = datetime.datetime(2026, 11, 1, 11, tzinfo=datetime.UTC)
OPERATIONS = (
    "mint",
    "assembly",
    "public_read",
    "public_meta",
    "lazy_release",
    "reissue",
    "schedule_dispatch",
    "spawned_dispatch",
)


@pytest.fixture
def release_clock(frozen_app_clock, monkeypatch):
    from app.api import breakglass as breakglass_api
    from app.api import measurement
    from app.services import breakglass, report_schedule, report_share

    # The reissue route checks the released link's expiry itself, so it must read the same
    # frozen clock that minted the link (2026-11-01 + 7 days). On the real clock every reissue
    # case refused with 404 from 2026-11-08 12:00 UTC, and the race these tests wait for never
    # started (TimeoutError).
    for module in (breakglass, report_share, report_schedule, breakglass_api):
        monkeypatch.setattr(module, "datetime", measurement.datetime)


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


@dataclass
class ReportCutRaceResult:
    blocking_edge_observed: bool
    forbidden_effects: int
    tokens_created: int
    body_marks: int
    next_public_status: int
    pending_requests: int
    uncancelled_schedules: int
    permitted: dict[str, int] = field(default_factory=dict)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _world(client, *, scope: str, operation: str, mail):
    """Owner unit, subject + record + password link, a pending emergency request and an
    active schedule (so retirement is observable), plus what the operation races."""
    tag = uuid.uuid4().hex[:10]
    owner_tok, fid, _ = await _register(client, f"l9pg-owner-{tag}@example.com")
    subject = await client.post(
        f"/families/{fid}/members", json={"display_name": "Subject"}, headers=_auth(owner_tok)
    )
    assert subject.status_code == 201, subject.text
    mid = subject.json()["id"]
    record = await client.post(
        f"/families/{fid}/records",
        json={"member_id": mid, "record_type": "condition", "title": "Asthma"},
        headers=_auth(owner_tok),
    )
    assert record.status_code == 201, record.text
    co_tok = None
    if scope == "login":
        # A separate synthetic subject bound to a real co-member login: closing that
        # login cuts this person, while the racing owner's session stays valid.
        co_tok = await _add_co_member(
            client, owner_tok, fid, f"l9pg-co-{tag}@example.com", "member", mail=mail
        )
        co_id = (await client.get("/me", headers=_auth(co_tok))).json()["id"]
        async with db.SessionLocal() as session:
            member = await session.get(FamilyMember, uuid.UUID(mid))
            member.user_id = uuid.UUID(co_id)
            await session.commit()
    link = await mint_report_link(
        client, fid, mid, {"sections": ["records"], "password_protect": True}, _auth(owner_tok)
    )
    assert link.status_code == 201, link.text
    g_tok, g_fid, _ = await _register(client, f"l9pg-grantee-{tag}@example.com")
    conn = await _connect(client, owner_tok, fid, g_tok, g_fid)
    grant = await client.post(
        f"/families/{fid}/break-glass-grants",
        json={"member_id": mid, "connection_id": conn, "sections": ["records"], "delay_hours": 24},
        headers=_auth(owner_tok),
    )
    assert grant.status_code == 201, grant.text
    pending = await client.post(
        f"/connections/{conn}/break-glass?family_id={g_fid}",
        json={"member_id": mid},
        headers=_auth(g_tok),
    )
    assert pending.status_code == 201, pending.text
    template = await reviewed_template(
        client, fid, {"member_id": mid, "name": "Weekly", "sections": ["records"]}, _auth(owner_tok)
    )
    assert template.status_code == 201, template.text
    schedule = await client.post(
        f"/families/{fid}/report-schedules",
        json={
            "template_id": template.json()["id"],
            "recipient_email": "gp@example.org",
            "cadence": "weekly",
            "shows_password": True,
        },
        headers=_auth(owner_tok),
    )
    assert schedule.status_code == 201, schedule.text
    world = {
        "owner_tok": owner_tok,
        "fid": fid,
        "mid": mid,
        "co_tok": co_tok,
        "token": link.json()["token"],
        "password": link.json()["password"],
        "g_tok": g_tok,
        "conn": conn,
        "pending": pending.json()["id"],
        "schedule": schedule.json()["id"],
    }
    # The public reader opened the report link before the race (a held handle).
    world["handle"] = await open_handle(client, "report", world["token"])
    if operation in ("lazy_release", "reissue"):
        g2_tok, g2_fid, _ = await _register(client, f"l9pg-grantee2-{tag}@example.com")
        conn2 = await _connect(client, owner_tok, fid, g2_tok, g2_fid)
        grant2 = await client.post(
            f"/families/{fid}/break-glass-grants",
            json={
                "member_id": mid,
                "connection_id": conn2,
                "sections": ["records"],
                "delay_hours": 0 if operation == "reissue" else 24,
                # Only the covered login may include its private records.
                "include_private": False,
            },
            headers=_auth(owner_tok),
        )
        assert grant2.status_code == 201, grant2.text
        request2 = await client.post(
            f"/connections/{conn2}/break-glass?family_id={g2_fid}",
            json={"member_id": mid},
            headers=_auth(g2_tok),
        )
        assert request2.status_code == 201, request2.text
        world.update(g2_tok=g2_tok, g2_fid=g2_fid, conn2=conn2, request2=request2.json()["id"])
        if operation == "reissue":
            polled = await client.get(
                f"/connections/{conn2}/break-glass?family_id={g2_fid}", headers=_auth(g2_tok)
            )
            released = next(r for r in polled.json() if r["id"] == world["request2"])
            assert released["status"] == "released" and released["url"], polled.text
            world["released_token"] = link_token(released["url"])
        else:
            async with db.SessionLocal() as session:
                req = await session.get(BreakGlassRequest, uuid.UUID(world["request2"]))
                req.veto_deadline = _ELAPSED  # due: the poll would release now
                await session.commit()
    if operation == "schedule_dispatch":
        async with db.SessionLocal() as session:
            # The dispatcher sweeps EVERY due schedule and this lane's database keeps every
            # earlier test's: switch the others off so only this world's schedule is sent.
            await session.execute(
                update(ReportSchedule)
                .where(ReportSchedule.id != uuid.UUID(world["schedule"]))
                .values(active=False)
            )
            await session.execute(
                update(ReportSchedule)
                .where(ReportSchedule.id == uuid.UUID(world["schedule"]))
                .values(next_run_at=_ELAPSED)
            )
            await session.commit()
    return world


async def _cut(client, world, scope):
    with patch("app.tasks.InlineDispatcher.wake_erasure", AsyncMock()):
        if scope == "person":
            response = await client.request(
                "DELETE",
                f"/families/{world['fid']}/members/{world['mid']}",
                json={"password": "correct horse battery staple"},
                headers=_auth(world["owner_tok"]),
            )
        elif scope == "family":
            response = await client.post(
                f"/families/{world['fid']}/erase",
                json={"password": PASSWORD, "confirm": "DELETE"},
                headers=_auth(world["owner_tok"]),
            )
        else:
            response = await client.post(
                "/auth/close-account",
                json={
                    "confirm": True,
                    "password": PASSWORD,
                    "shared_families": [{"family_id": world["fid"], "stays": "nothing"}],
                },
                headers=_auth(world["co_tok"]),
            )
    assert response.status_code == 202, response.text
    return response


def _alias_all(monkeypatch, original, replacement):
    for module in tuple(sys.modules.values()):
        name = getattr(module, "__name__", "")
        if module is None or not (name.startswith("app.") or name == "app"):
            continue
        for key, value in tuple(vars(module).items()):
            if value is original:
                monkeypatch.setattr(module, key, replacement)


async def run_report_cut_race(
    pg_race, pg_client, monkeypatch, *, operation: str, cut_first: bool, scope: str, mail
) -> ReportCutRaceResult:
    from app.security import locks
    from app.security.principal import Principal
    from app.services import email as email_service
    from app.services import report_share
    from app.services.report_share import ReportUnavailableError, assemble_report

    world = await _world(pg_client, scope=scope, operation=operation, mail=mail)
    fid = uuid.UUID(world["fid"])
    first = "cut" if cut_first else "operation"
    armed, cut_committed = asyncio.Event(), asyncio.Event()
    locked, release = asyncio.Event(), asyncio.Event()
    started = {key: asyncio.Event() for key in ("operation", "cut")}
    pids: dict[str, int] = {}
    effects = {"decrypts": 0, "tokens": 0, "bodies": 0, "sends": 0}
    forbidden = {"count": 0}
    permitted: dict[str, int] = {"decrypts": 0, "tokens": 0, "bodies": 0, "sends": 0}

    def effect(kind: str) -> None:
        if not armed.is_set() or _actor.get() != "operation":
            return
        effects[kind] += 1
        if cut_committed.is_set():
            forbidden["count"] += 1
        else:
            permitted[kind] += 1

    original_lock = locks.acquire_family_crypto_lock

    async def tracked_lock(session, family_id, *, blocking=False):
        actor = _actor.get()
        if armed.is_set() and actor in started and actor not in pids:
            # Announce arrival BEFORE this participant's first conflicting lock.
            pids[actor] = await session.scalar(text("SELECT pg_backend_pid()"))
            started[actor].set()
        got = await original_lock(session, family_id, blocking=blocking)
        if armed.is_set() and actor == first and family_id == fid and not locked.is_set():
            locked.set()  # Park the holder only AFTER the real acquisition.
            await release.wait()
        return got

    _alias_all(monkeypatch, original_lock, tracked_lock)
    decrypt = FamilyCipher.decrypt

    def counted_decrypt(cipher, *args, **kwargs):
        effect("decrypts")
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", counted_decrypt)
    create = report_share.create_report_link

    async def counted_create(*args, **kwargs):
        result = await create(*args, **kwargs)
        effect("tokens")
        return result

    _alias_all(monkeypatch, create, counted_create)
    parked_send = None
    if operation in ("schedule_dispatch", "spawned_dispatch"):
        arrived, mail_release, bodies, sends = parked_mail(monkeypatch)
        marked = email_service.mark_email_body

        async def observed_mark(reservation):
            effect("bodies")
            return await marked(reservation)

        monkeypatch.setattr(email_service, "mark_email_body", observed_mark)
        relay = email_service.get_email_sender()

        class ObservedRelay:
            async def send(self, *, to, subject, text):
                effect("sends")
                return await relay.send(to=to, subject=subject, text=text)

        monkeypatch.setattr(email_service, "get_email_sender", lambda: ObservedRelay())
        token = _actor.set("operation")
        try:
            if operation == "spawned_dispatch":
                monkeypatch.setattr("app.api.members.EMAIL_WAIT_S", 0.01)
                parked_send = asyncio.create_task(
                    mint_report_link(
                        pg_client,
                        world["fid"],
                        world["mid"],
                        {
                            "sections": ["records"],
                            "password_protect": True,
                            "recipient_email": "gp@example.org",
                        },
                        _auth(world["owner_tok"]),
                    )
                )
            else:
                from app.services.report_schedule import send_due_report_schedules

                async def scheduled():
                    async with db.SessionLocal() as session:
                        sent = await send_due_report_schedules(session)
                        await session.commit()
                        return sent

                parked_send = asyncio.create_task(scheduled())
        finally:
            _actor.reset(token)
        # Setup: the admitted send is parked after begin_email, holding no row/advisory lock.
        await asyncio.wait_for(arrived.wait(), timeout=10)
    armed.set()

    async def operate():
        if first != "operation":
            await locked.wait()
        token = _actor.set("operation")
        try:
            if operation in ("schedule_dispatch", "spawned_dispatch"):
                mail_release.set()
                # The admitted send's guard holds the family lock through transport; the
                # spawned response already returned, so wait for the send itself.
                await email_service.drain_spawned_emails(timeout=10)
                return await asyncio.wait_for(asyncio.shield(parked_send), timeout=10)
            if operation == "mint":
                return await mint_report_link(
                    pg_client,
                    world["fid"],
                    world["mid"],
                    {"sections": ["records"], "password_protect": True},
                    _auth(world["owner_tok"]),
                )
            if operation == "assembly":
                async with pg_race.participant("assembly") as participant:
                    try:
                        report = await assemble_report(
                            participant.session,
                            family_id=fid,
                            member_id=uuid.UUID(world["mid"]),
                            sections=["records"],
                            principal=Principal.user("l9-race"),
                            reason="report print/preview",
                        )
                    except ReportUnavailableError:
                        return None
                    except HTTPException as exc:
                        # A cut that changed the family set under the freeze answers "access
                        # changed, retry": a refusal, with nothing released.
                        if exc.status_code != 409:
                            raise
                        return None
                    await participant.session.commit()
                    return report
            if operation in ("public_read", "public_meta"):
                return await pg_client.post(
                    "/capabilities/report/" + ("meta" if operation == "public_meta" else "content"),
                    json={},
                    headers={HANDLE: world["handle"], "x-share-password": world["password"]},
                )
            if operation == "lazy_release":
                return await pg_client.get(
                    f"/connections/{world['conn2']}/break-glass?family_id={world['g2_fid']}",
                    headers=_auth(world["g2_tok"]),
                )
            return await pg_client.post(
                f"/connections/{world['conn2']}/break-glass/{world['request2']}/reissue?family_id={world['g2_fid']}",
                headers=_auth(world["g2_tok"]),
            )
        finally:
            _actor.reset(token)

    async def cut():
        if first != "cut":
            await locked.wait()
        token = _actor.set("cut")
        try:
            response = await _cut(pg_client, world, scope)
            cut_committed.set()
            return response
        finally:
            _actor.reset(token)

    async def witness():
        await locked.wait()
        other = "operation" if cut_first else "cut"
        await started[other].wait()
        await pg_race.assert_blocked(pids[other], pids[first])
        release.set()
        return True

    outcome, _, edge = await pg_race.run(operate, cut, witness)
    if parked_send is not None and not parked_send.done():
        await asyncio.wait_for(parked_send, timeout=10)
    await email_service.drain_spawned_emails(timeout=5)

    # The next public read of any capability the race could have produced always fails.
    tokens = [world["token"]]
    if operation == "mint" and getattr(outcome, "status_code", None) == 201:
        tokens.append(outcome.json()["token"])
    if operation == "lazy_release" and getattr(outcome, "status_code", None) == 200:
        tokens += [link_token(r["url"]) for r in outcome.json() if r.get("url") is not None]
    if operation == "reissue":
        tokens.append(world["released_token"])
        if getattr(outcome, "status_code", None) == 200 and outcome.json().get("url"):
            tokens.append(link_token(outcome.json()["url"]))
    statuses = {
        (await report_content(pg_client, raw, password=world["password"])).status_code
        for raw in tokens
    }
    held = await pg_client.post(
        "/capabilities/report/content",
        json={},
        headers={HANDLE: world["handle"], "x-share-password": world["password"]},
    )
    statuses.add(held.status_code)
    async with pg_race.observer() as session:
        pending_requests = await session.scalar(
            select(func.count(BreakGlassRequest.id)).where(
                BreakGlassRequest.family_id == fid, BreakGlassRequest.status == "pending"
            )
        )
        uncancelled = await session.scalar(
            select(func.count(ReportSchedule.id)).where(
                ReportSchedule.family_id == fid, ReportSchedule.active.is_(True)
            )
        )
        live_links = await session.scalar(
            select(func.count(ProfileShareLink.id)).where(
                ProfileShareLink.family_id == fid, ProfileShareLink.revoked_at.is_(None)
            )
        )
    assert live_links == 0
    if not cut_first:
        # The operation went first. A password-gated link, and a mint's mail guard, release the
        # family lock around their KDF/send and re-resolve, so the queued cut
        # may land in that gap. Then nothing may have been released at all; when something was,
        # it must be exactly the one permitted release. (Forbidden effects, live links and the
        # next public read are asserted for every order by the callers.)
        if operation == "assembly":
            if outcome is not None:
                assert [r.title for r in outcome.records] == ["Asthma"]
        elif operation in ("public_read", "public_meta"):
            # A public holder only ever sees the link or the uniform 404: never
            # the signed-in member's 409 "access changed", and never a 5xx.
            assert outcome.status_code in (200, 404), outcome.text
            if outcome.status_code == 200 and operation == "public_read":
                assert [r["title"] for r in outcome.json()["records"]] == ["Asthma"]
        elif operation in ("schedule_dispatch", "spawned_dispatch"):
            assert (permitted["sends"], permitted["bodies"]) in {(1, 1), (0, 0)}
        else:
            # An explicit status set per operation, so a 5xx can no longer pass: a mint is
            # created or the uniform 404; the outgoing-request poll lists (200) or 404s; a
            # reissue returns the fresh link (200) or the one 404 "report unavailable". These
            # are SIGNED-IN paths: a cut that changed the family set under their egress freeze
            # legitimately answers the member "access changed, retry" (409, exact message) -
            # only the public paths above are held to the uniform 404.
            allowed = {"mint": {201, 404}, "lazy_release": {200, 404}, "reissue": {200, 404}}
            assert operation in allowed, operation
            if outcome.status_code == 409:
                assert outcome.json() == {"detail": "Your family access changed. Please try again."}
                # The freeze was refused before any token existed: nothing was minted for it.
                assert permitted["tokens"] == 0
            else:
                assert outcome.status_code in allowed[operation], outcome.text
            assert permitted["tokens"] in (0, 1)
            if outcome.status_code == 201:
                assert permitted["tokens"] == 1
    return ReportCutRaceResult(
        blocking_edge_observed=bool(edge),
        forbidden_effects=forbidden["count"],
        tokens_created=effects["tokens"],
        body_marks=effects["bodies"],
        next_public_status=max(statuses) if statuses == {404} else min(statuses - {404}),
        pending_requests=int(pending_requests or 0),
        uncancelled_schedules=int(uncancelled or 0),
        permitted=permitted,
    )


@pytest.mark.security_foundation
@pytest.mark.parametrize("cut_first", [True, False])
@pytest.mark.parametrize("scope", ["person", "family", "login"])
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_erasure_serializes_report_release(
    pg_race, pg_client, monkeypatch, release_clock, operation, cut_first, scope, *, mail
):
    result = await run_report_cut_race(
        pg_race,
        pg_client,
        monkeypatch,
        operation=operation,
        cut_first=cut_first,
        scope=scope,
        mail=mail,
    )
    assert result.blocking_edge_observed is True
    assert result.next_public_status == 404
    assert result.pending_requests == 0
    assert result.uncancelled_schedules == 0
    assert result.forbidden_effects == 0
    if cut_first:
        assert result.tokens_created == 0
        assert result.body_marks == 0


@pytest.mark.parametrize("marker_first", [True, False])
async def test_raw_person_marker_serializes_report_read(
    pg_race, pg_client, monkeypatch, release_clock, marker_first
):
    """The member SHARE/UPDATE row conflict, without any advisory-lock claim."""
    from app.services import report_share

    tag = uuid.uuid4().hex[:10]
    owner_tok, fid, _ = await _register(pg_client, f"l9pg-raw-{tag}@example.com")
    subject = await pg_client.post(
        f"/families/{fid}/members", json={"display_name": "Subject"}, headers=_auth(owner_tok)
    )
    mid = uuid.UUID(subject.json()["id"])
    record = await pg_client.post(
        f"/families/{fid}/records",
        json={"member_id": str(mid), "record_type": "condition", "title": "Asthma"},
        headers=_auth(owner_tok),
    )
    assert record.status_code == 201, record.text
    link = await mint_report_link(
        pg_client, fid, mid, {"sections": ["records"], "password_protect": False}, _auth(owner_tok)
    )
    raw_token = link.json()["token"]
    held = await open_handle(pg_client, "report", raw_token)
    locked, release, read_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pids: dict[str, int] = {}
    decrypts: list[str] = []
    guard = report_share.subject_erasure_pending

    async def parked_guard(session, **kwargs):
        if _actor.get() == "read" and "read" not in pids:
            pids["read"] = await session.scalar(text("SELECT pg_backend_pid()"))
            read_started.set()
        pending = await guard(session, **kwargs)
        if _actor.get() == "read" and not marker_first and not locked.is_set():
            locked.set()  # Holding the member SHARE lock.
            await release.wait()
        return pending

    monkeypatch.setattr(report_share, "subject_erasure_pending", parked_guard)
    decrypt = FamilyCipher.decrypt

    def counted(cipher, *args, **kwargs):
        if _actor.get() == "read":
            decrypts.append(kwargs.get("context"))
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", counted)

    async def read():
        if marker_first:
            await locked.wait()
        token = _actor.set("read")
        try:
            return await pg_client.post(
                "/capabilities/report/content", json={}, headers={HANDLE: held}
            )
        finally:
            _actor.reset(token)

    async def mark():
        if not marker_first:
            await locked.wait()
        async with pg_race.participant("raw-marker") as participant:
            pids["marker"] = participant.pid
            await participant.session.execute(
                select(FamilyMember.id).where(FamilyMember.id == mid).with_for_update()
            )
            await participant.session.execute(
                update(FamilyMember)
                .where(FamilyMember.id == mid)
                .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
            )
            if marker_first:
                locked.set()
                await release.wait()
            await participant.session.commit()

    async def witness():
        await locked.wait()
        if marker_first:
            await read_started.wait()
            await pg_race.assert_blocked(pids["read"], pids["marker"])
        else:
            while "marker" not in pids:
                await asyncio.sleep(0)
            await pg_race.assert_blocked(pids["marker"], pids["read"])
        release.set()

    response, _, _ = await pg_race.run(read, mark, witness)
    if marker_first:
        assert response.status_code == 404 and decrypts == []
    else:
        assert response.status_code == 200 and response.json()["records"]
    assert (await report_content(pg_client, raw_token)).status_code == 404
    assert (
        await pg_client.post("/capabilities/report/content", json={}, headers={HANDLE: held})
    ).status_code == 404


async def test_erasure_committed_while_mail_awaits_admission(
    pg_race, pg_client, monkeypatch, release_clock, *, mail
):
    """No lock edge is claimed across the earlier commit: the cut finishes while the
    admitted send waits, and the send's own guard then refuses before any body."""
    from app.services import email as email_service

    world = await _world(pg_client, scope="person", operation="spawned_dispatch", mail=mail)
    arrived, mail_release, bodies, sends = parked_mail(monkeypatch)
    monkeypatch.setattr("app.api.members.EMAIL_WAIT_S", 0.01)
    minted = await mint_report_link(
        pg_client,
        world["fid"],
        world["mid"],
        {"sections": ["records"], "password_protect": True, "recipient_email": "gp@example.org"},
        _auth(world["owner_tok"]),
    )
    assert minted.status_code == 201 and minted.json()["emailed"] is False
    await asyncio.wait_for(arrived.wait(), timeout=10)
    await _cut(pg_client, world, "person")  # completes: the parked send holds nothing
    mail_release.set()
    await email_service.drain_spawned_emails(timeout=10)
    assert bodies == [] and sends == []
    response = await report_content(
        pg_client, minted.json()["token"], password=minted.json()["password"]
    )
    assert response.status_code == 404


@pytest.mark.parametrize("read_first", [True, False])
async def test_member_create_and_public_report_read_do_not_deadlock(
    pg_race, pg_client, monkeypatch, release_clock, read_first
):
    """A seat-checked member create (FOR UPDATE on the family row, then a
    cause-of-death record's write cipher) and a public report read (the family crypto lock,
    then the guard's family/person SHARE locks) must serialize on the family crypto lock in
    BOTH orders. Before the fix the create took the row first and the crypto lock later,
    the read the reverse, and PostgreSQL aborted one of them as a deadlock."""
    from app.models.family import Family
    from app.security import locks
    from app.services import quota, report_share

    tag = uuid.uuid4().hex[:10]
    owner_tok, fid, _ = await _register(pg_client, f"l9pg-seat-{tag}@example.com")
    family_id = uuid.UUID(fid)
    subject = await pg_client.post(
        f"/families/{fid}/members", json={"display_name": "Subject"}, headers=_auth(owner_tok)
    )
    assert subject.status_code == 201, subject.text
    mid = subject.json()["id"]
    record = await pg_client.post(
        f"/families/{fid}/records",
        json={"member_id": mid, "record_type": "condition", "title": "Asthma"},
        headers=_auth(owner_tok),
    )
    assert record.status_code == 201, record.text
    link = await mint_report_link(
        pg_client, fid, mid, {"sections": ["records"], "password_protect": False}, _auth(owner_tok)
    )
    assert link.status_code == 201, link.text
    raw_token = link.json()["token"]
    held = await open_handle(pg_client, "report", raw_token)
    async with db.SessionLocal() as session:
        # A seat limit makes the create's seat check row-lock the family.
        (await session.get(Family, family_id)).member_seats = 50
        await session.commit()

    first = "read" if read_first else "create"
    locked, release = asyncio.Event(), asyncio.Event()
    started = {"read": asyncio.Event(), "create": asyncio.Event()}
    pids: dict[str, int] = {}

    async def announce(session, actor: str) -> None:
        # Announce arrival BEFORE this participant's first conflicting lock.
        if _actor.get() == actor and actor not in pids:
            pids[actor] = await session.scalar(text("SELECT pg_backend_pid()"))
            started[actor].set()

    original_lock = locks.acquire_family_crypto_lock

    async def announced_lock(session, family_id_, *, blocking=False):
        await announce(session, "read")
        # The create takes the family crypto lock first too, so it arrives here.
        await announce(session, "create")
        return await original_lock(session, family_id_, blocking=blocking)

    _alias_all(monkeypatch, original_lock, announced_lock)
    real_lock_family = quota.lock_family

    async def parked_lock_family(session, family_id_):
        await announce(session, "create")
        await real_lock_family(session, family_id_)
        if _actor.get() == "create" and first == "create" and not locked.is_set():
            locked.set()  # Park the holder only AFTER the real acquisition.
            await release.wait()

    monkeypatch.setattr(quota, "lock_family", parked_lock_family)
    guard = report_share.subject_erasure_pending

    async def parked_guard(session, **kwargs):
        pending = await guard(session, **kwargs)
        if _actor.get() == "read" and first == "read" and not locked.is_set():
            locked.set()  # Holding the crypto lock and the family/person SHARE locks.
            await release.wait()
        return pending

    monkeypatch.setattr(report_share, "subject_erasure_pending", parked_guard)

    async def read():
        if first != "read":
            await locked.wait()
        token = _actor.set("read")
        try:
            return await pg_client.post(
                "/capabilities/report/content", json={}, headers={HANDLE: held}
            )
        finally:
            _actor.reset(token)

    async def create():
        if first != "create":
            await locked.wait()
        token = _actor.set("create")
        try:
            return await pg_client.post(
                f"/families/{fid}/members",
                json={"display_name": "Dad", "is_deceased": True, "cause_of_death": "Stroke"},
                headers=_auth(owner_tok),
            )
        finally:
            _actor.reset(token)

    async def witness():
        await locked.wait()
        other = "create" if read_first else "read"
        await started[other].wait()
        await pg_race.assert_blocked(pids[other], pids[first])
        release.set()
        return True

    read_response, create_response, edge = await pg_race.run(read, create, witness)
    assert edge is True
    assert read_response.status_code == 200, read_response.text
    assert [r["title"] for r in read_response.json()["records"]] == ["Asthma"]
    assert create_response.status_code == 201, create_response.text
    async with pg_race.observer() as session:
        created = await session.scalar(
            select(func.count(FamilyMember.id)).where(
                FamilyMember.family_id == family_id, FamilyMember.display_name == "Dad"
            )
        )
    assert created == 1
