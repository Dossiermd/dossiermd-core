# ruff: noqa: F811
"""Ordering a full export tells every owner of the family."""

import ast
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app import db
from app.models.family import Membership, Role
from app.models.schedule import Notification
from app.models.user import User
from app.services import security_alerts
from app.services.private_egress import _OPERATIONAL_NOTICES
from tests.recent_auth_cases import (  # noqa: F401
    actor_for,
    clock,
    egress_actor,
    mint_receipt,
    receipt_store,
)
from tests.test_recent_auth_compatibility import exercise, target

pytestmark = pytest.mark.asyncio

KIND = "security_export"
FULL_EXPORTS = ["json", "fhir", "backup", "archive", "wrapped", "prepare_archive", "prepare_backup"]


async def _join(actor, family_id: str, role: Role) -> None:
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=actor.user_id, family_id=uuid.UUID(family_id), role=role))
        await session.commit()


async def _email(user_id: uuid.UUID) -> str:
    async with db.SessionLocal() as session:
        return (await session.get(User, user_id)).email


async def _bells(family_id: str) -> list[Notification]:
    async with db.SessionLocal() as session:
        return list(
            await session.scalars(
                select(Notification).where(
                    Notification.family_id == uuid.UUID(family_id), Notification.kind == KIND
                )
            )
        )


@pytest.fixture
async def household(client, egress_actor):
    """The requester's family with a second owner and an ordinary member."""
    co_owner, member = await actor_for(client), await actor_for(client)
    await _join(co_owner, egress_actor.family_id, Role.owner)
    await _join(member, egress_actor.family_id, Role.member)
    return co_owner, member


@pytest.mark.parametrize("case", FULL_EXPORTS)
async def test_a_full_export_tells_every_owner(
    client, egress_actor, receipt_store, household, mail, case
):
    co_owner, member = household
    headers = await mint_receipt(client, egress_actor)
    assert await _bells(egress_actor.family_id) == []

    method, path, extra, body = await target(client, egress_actor, headers, case)
    response = await client.request(method, path, headers={**headers, **extra}, json=body)
    assert response.status_code in {200, 202}, response.text

    bells = await _bells(egress_actor.family_id)
    assert sorted(b.user_id for b in bells) == sorted([egress_actor.user_id, co_owner.user_id])
    assert all(b.read_at is None and b.event_id is None for b in bells)

    await mail.flush()
    notices = [m for m in mail.sent if m["subject"] == security_alerts.EXPORT_ORDERED_SUBJECT]
    assert sorted(m["to"] for m in notices) == sorted(
        [await _email(egress_actor.user_id), await _email(co_owner.user_id)]
    )
    assert {m["text"] for m in notices} == {security_alerts.EXPORT_ORDERED_TEXT}

    # User-scoped: the owner's list has it, an ordinary member's never does.
    listing = f"/families/{egress_actor.family_id}/notifications"
    assert KIND in {n["kind"] for n in (await client.get(listing, headers=co_owner.headers)).json()}
    assert KIND not in {
        n["kind"] for n in (await client.get(listing, headers=member.headers)).json()
    }


async def test_the_notice_is_generic():
    """Fixed text: nothing about who asked, whose data it is or what the export holds."""
    text = (
        security_alerts.EXPORT_ORDERED_SUBJECT + " " + security_alerts.EXPORT_ORDERED_TEXT
    ).lower()
    assert "{" not in text
    for word in ("archive", "backup", "fhir", "json", "record", "health", "medical", "condition"):
        assert word not in text


async def test_a_refused_export_tells_nobody(client, egress_actor, receipt_store, household, mail):
    for case in FULL_EXPORTS:
        method, path, extra, body = await target(client, egress_actor, egress_actor.headers, case)
        response = await client.request(
            method, path, headers={**egress_actor.headers, **extra}, json=body
        )
        assert response.status_code == 428, response.text
    assert await _bells(egress_actor.family_id) == []
    await mail.flush()
    assert not [m for m in mail.sent if m["subject"] == security_alerts.EXPORT_ORDERED_SUBJECT]


async def test_a_second_export_keeps_one_unread_row_with_a_fresh_id(
    client, egress_actor, receipt_store
):
    headers = await mint_receipt(client, egress_actor)
    await exercise(client, egress_actor, headers, "json")
    [first] = await _bells(egress_actor.family_id)
    await exercise(client, egress_actor, headers, "backup")
    [second] = await _bells(egress_actor.family_id)
    assert second.id != first.id  # the Android poller remembers the ids it has posted


async def test_a_members_export_tells_the_owner_and_not_the_member(
    client, egress_actor, receipt_store, household, mail
):
    _, member = household
    as_member = type(egress_actor)(
        member.token,
        member.headers,
        egress_actor.family_id,
        egress_actor.self_id,
        member.user_id,
        member.device_id,
        member.password,
        member.recovery_phrase,
    )
    headers = await mint_receipt(client, as_member)
    await exercise(client, as_member, headers, "archive")
    assert member.user_id not in {b.user_id for b in await _bells(egress_actor.family_id)}
    assert egress_actor.user_id in {b.user_id for b in await _bells(egress_actor.family_id)}
    await mail.flush()
    told = {m["to"] for m in mail.sent if m["subject"] == security_alerts.EXPORT_ORDERED_SUBJECT}
    assert await _email(member.user_id) not in told


async def test_neither_narrower_download_repeats_the_notice(client, egress_actor, receipt_store):
    """The download of a prepared job was announced when it was ordered; the readings CSV is
    one person's measurements, not a full export."""
    headers = await mint_receipt(client, egress_actor)
    await exercise(client, egress_actor, headers, "measurement_csv")
    assert await _bells(egress_actor.family_id) == []
    await exercise(client, egress_actor, headers, "download_archive")
    [ordered] = await _bells(egress_actor.family_id)
    job = (await client.get(f"/families/{egress_actor.family_id}/exports", headers=headers)).json()[
        0
    ]
    again = await client.get(
        f"/families/{egress_actor.family_id}/exports/{job['id']}/download", headers=headers
    )
    assert again.status_code == 200
    assert [b.id for b in await _bells(egress_actor.family_id)] == [ordered.id]


async def test_the_kind_is_an_operational_notice():
    assert KIND in _OPERATIONAL_NOTICES
    assert len(KIND) <= 20  # notifications.kind is String(20)


async def test_every_full_export_route_orders_the_notice():
    """A new bulk route must either tell the owners or be named here with its reason."""
    exempt = {
        "download_export",  # announced when the job was ordered
        "export_measurements_csv",  # one person's readings, not a full export
    }
    commits = {"commit", "commit_and_run_followups"}
    silent = set()
    misordered = set()
    for file in sorted(Path("app/api").rglob("*.py")):
        for fn in ast.walk(ast.parse(file.read_text())):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            calls = sorted(
                (
                    node.lineno,
                    node.func.id if isinstance(node.func, ast.Name) else node.func.attr,
                )
                for node in ast.walk(fn)
                if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
            )
            called = {name for _, name in calls}
            if "admit_bulk_egress" not in called:
                continue
            if not {"notify_export_ordered", "announce_export_ordered"} <= called:
                silent.add(fn.name)
                continue
            # The bell rows commit WITH the export (written before its commit); the mail goes
            # only after it, so a rolled-back export never mails.
            notify = min(line for line, name in calls if name == "notify_export_ordered")
            announce = min(line for line, name in calls if name == "announce_export_ordered")
            if not any(notify < line < announce for line, name in calls if name in commits):
                misordered.add(fn.name)
    assert silent == exempt
    assert misordered == set()


async def test_no_owner_is_hung_on_a_person_being_erased(client, egress_actor, household):
    """Review finding: a notice row dies with its person, so the fallback avoids one whose
    erasure is pending."""
    import datetime

    from app.models.family import FamilyMember

    co_owner, _ = household
    family_id = uuid.UUID(egress_actor.family_id)
    async with db.SessionLocal() as session:
        leaving = await session.get(FamilyMember, uuid.UUID(egress_actor.self_id))
        leaving.erasure_requested_at = datetime.datetime.now(tz=datetime.UTC)
        staying = FamilyMember(family_id=family_id, display_name="Staying")
        session.add(staying)
        await session.commit()
        await security_alerts.notify_export_ordered(session, family_id)
        await session.commit()
        staying_id = staying.id
    hung = {b.user_id: b.member_id for b in await _bells(egress_actor.family_id)}
    assert hung[co_owner.user_id] == staying_id
    assert hung[egress_actor.user_id] == staying_id  # their own person is the one leaving


async def test_one_login_cannot_flood_an_owners_security_mail(
    client, egress_actor, receipt_store, household, mail, monkeypatch
):
    """One mail per owner, family, requesting login and UTC day, charged to its own
    ``export_notice`` allowance. A login that orders export after export must not use up the
    ``security`` allowance the owner's new sign-in and reset mails share; another login's first
    export is still announced."""
    co_owner, member = household
    day = ["20261126"]
    monkeypatch.setattr(security_alerts, "_export_notice_day", lambda: day[0])

    async def notices() -> list[str]:
        await mail.flush()
        return sorted(
            m["to"] for m in mail.sent if m["subject"] == security_alerts.EXPORT_ORDERED_SUBJECT
        )

    owners = sorted([await _email(egress_actor.user_id), await _email(co_owner.user_id)])
    headers = await mint_receipt(client, egress_actor)
    for case in ("json", "fhir", "backup", "archive", "prepare_archive", "json"):
        await exercise(client, egress_actor, headers, case)
    assert await notices() == owners  # six exports, one mail each

    # Another login's export the same day is never hidden behind the first: a stolen login
    # exporting after a co-member did is still announced.
    as_member = type(egress_actor)(
        member.token,
        member.headers,
        egress_actor.family_id,
        egress_actor.self_id,
        member.user_id,
        member.device_id,
        member.password,
        member.recovery_phrase,
    )
    member_headers = await mint_receipt(client, as_member)
    await exercise(client, as_member, member_headers, "json")
    assert await notices() == sorted(owners * 2)
    await exercise(client, as_member, member_headers, "json")
    assert await notices() == sorted(owners * 2)  # its repeat charges nothing

    day[0] = "20261127"
    await exercise(client, egress_actor, headers, "json")
    assert await notices() == sorted(owners * 3)
    # The bell is unchanged: one unread row per owner.
    assert len(await _bells(egress_actor.family_id)) == 2
