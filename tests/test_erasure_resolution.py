"""Erasure cuts resolve people and guard activation without auth polling."""

import datetime
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.family import FamilyMember
from app.models.user import User
from app.services.erasure.cut import cut_family, cut_person
from tests.erasure_helpers import _add_member, _add_record, _auth, _ctx


@pytest.mark.asyncio
async def test_authenticated_read_does_not_query_pending_login_erasures(client):
    token, _ = await _ctx(client, "auth-query@example.com")
    statements = []
    async with db.SessionLocal() as session:
        engine = session.bind.sync_engine

    def record(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        response = await client.get("/me", headers=_auth(token))
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    assert not any("erasure_requests" in statement for statement in statements)


@pytest.mark.asyncio
async def test_person_filtered_handler_resolves_pending_member_without_auth_parameter_gate(client):
    from app.api.records import list_records
    from app.deps import CurrentUser
    from app.security.principal import Principal

    token, fid = await _ctx(client, "handler-resolves@example.com")
    person = await _add_member(client, token, fid, "Relative")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(person["id"]))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
        current = CurrentUser(user=await session.get(User, uid), principal=Principal.user(str(uid)))
        with pytest.raises(HTTPException) as error:
            await list_records(
                uuid.UUID(fid),
                member_id=member.id,
                record_type=None,
                is_hereditary=None,
                limit=None,
                offset=None,
                current=current,
                session=session,
            )
        assert error.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "person"])
async def test_target_cut_does_not_mask_unrelated_integrity_error(client, monkeypatch, scope):
    from app.services.erasure import cut

    token, fid = await _ctx(client, "unrelated-integrity@example.com")
    person = await _add_member(client, token, fid, "Relative")
    # The error text deliberately resembles the old unique-index test; its
    # origin is a different failing insert, which must propagate unchanged.
    error = IntegrityError(
        "insert unrelated",
        {},
        Exception(f'other integrity failure mentioning "uq_erasure_requests_open_{scope}"'),
    )

    async def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(cut, "new_request", fail)
    async with db.SessionLocal() as session:
        with pytest.raises(IntegrityError) as caught:
            if scope == "family":
                await cut_family(
                    session, uuid.UUID(fid), requested_by=None, via="operator", actor_id="operator"
                )
            else:
                await cut_person(
                    session,
                    uuid.UUID(fid),
                    member_id=uuid.UUID(person["id"]),
                    stays="nothing",
                    new_owner_user_id=None,
                    via="operator",
                    actor_id="operator",
                )
        assert caught.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize("address_person", [False, True])
async def test_person_resolution_queries_only_explicit_selectors_once(client, address_person):
    token, fid = await _ctx(client, "person-query@example.com")
    person = await _add_member(client, token, fid, "Relative")
    medical_record = await _add_record(client, token, fid, person["id"], "Retained until sweep")
    statements = []
    async with db.SessionLocal() as session:
        engine = session.bind.sync_engine
        if not address_person:
            member = await session.get(FamilyMember, uuid.UUID(person["id"]))
            member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
            await session.commit()

    def record(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith("SELECT") and "FROM family_members" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        path = f"members/{person['id']}" if address_person else "records"
        response = await client.get(f"/families/{fid}/{path}", headers=_auth(token))
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    assert len(statements) == int(address_person)
    if not address_person:
        assert [row["id"] for row in response.json()] == [medical_record["id"]]
        detail = await client.get(
            f"/families/{fid}/records/{medical_record['id']}", headers=_auth(token)
        )
        # get_record_resource: a pending-erasure person's record is not served singly.
        assert detail.status_code == 404, detail.text
        assert detail.json() == {"detail": "record not found"}
        missing_links = await client.get(
            f"/families/{fid}/members/{uuid.uuid4()}/report-links", headers=_auth(token)
        )
        assert missing_links.status_code == 200, missing_links.text
        assert missing_links.json() == []


@pytest.mark.asyncio
async def test_pending_person_under_other_member_id_is_not_found(client):
    token, fid = await _ctx(client, "other-person@example.com")
    person = await _add_member(client, token, fid, "Relative")
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(person["id"]))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    response = await client.post(
        f"/families/{fid}/members",
        headers=_auth(token),
        json={
            "display_name": "Sibling",
            "relationship": {"other_member_id": person["id"], "relation_type": "sibling"},
        },
    )
    assert response.status_code == 404, response.text
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == uuid.UUID(fid), FamilyMember.display_name == "Sibling"
                )
            )
            is None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("during_preparation", [False, True])
async def test_inbox_filing_rejects_pending_person_before_writing(
    client, monkeypatch, during_preparation
):
    from app.models.document import Document
    from app.services.inbound_mail import filing
    from tests.inbound_mail_fixtures import plain_trusted_forward
    from tests.inbound_mail_helpers import (
        deliver,
        drain,
        only_item,
        patch_trust,
        setup_account,
        trust,
    )

    ctx = await setup_account(client, monkeypatch, "pending-file@example.com")
    await trust(ctx.user_id, "sender@clinic.example.org")
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender="sender@clinic.example.org"), ctx.address)
    assert await drain() == 1
    item = await only_item(ctx.user_id)

    async def mark_pending():
        async with db.SessionLocal() as session:
            member = await session.get(FamilyMember, uuid.UUID(ctx.self_id))
            member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
            await session.commit()

    if during_preparation:
        scan = filing._scan

        async def cut_before_scan(*args, **kwargs):
            await mark_pending()
            return await scan(*args, **kwargs)

        monkeypatch.setattr(filing, "_scan", cut_before_scan)
    else:
        await mark_pending()
    response = await client.post(
        f"/families/{ctx.unit_id}/inbox/{item.id}/file",
        headers=_auth(ctx.token),
        json={"member_id": ctx.self_id},
    )
    assert response.status_code == 404, response.text
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(Document.id).where(Document.family_id == uuid.UUID(ctx.unit_id))
            )
            is None
        )


@pytest.mark.asyncio
async def test_workout_update_resolves_its_body_person_before_writing(client):
    token, fid = await _ctx(client, "pending-workout@example.com")
    person = await _add_member(client, token, fid, "Relative")
    payload = {"member_id": person["id"], "performed_on": "2026-10-04", "activity_type": "run"}
    created = await client.post(
        f"/families/{fid}/workout-sessions", headers=_auth(token), json=payload
    )
    assert created.status_code == 201, created.text
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(person["id"]))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    response = await client.put(
        f"/families/{fid}/workout-sessions/{created.json()['id']}",
        headers=_auth(token),
        json=payload,
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_unaddressed_tree_keeps_aggregate_read_without_extra_person_resolution(client):
    token, fid = await _ctx(client, "tree-aggregate@example.com")
    person = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()[0]
    statements = []
    async with db.SessionLocal() as session:
        engine = session.bind.sync_engine
        member = await session.get(FamilyMember, uuid.UUID(person["id"]))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()

    def record(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith("SELECT") and "FROM family_members" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        response = await client.get(f"/families/{fid}/tree", headers=_auth(token))
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    assert len(statements) == 1  # The existing roster read, no separate person resolver.
    addressed = await client.get(
        f"/families/{fid}/tree", params={"root_member_id": person["id"]}, headers=_auth(token)
    )
    assert addressed.status_code == 404, addressed.text
