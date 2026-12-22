"""Conflicting event/source writers must serialize before taking any row locks."""

import asyncio
import io
import uuid
import zipfile

import pytest
from sqlalchemy import select, text

from app import db
from app.api import schedule as api
from app.api import supplement as supplement_api
from app.export.portable import apply_portable_import, prepare_portable_import
from app.models.family import Family
from app.models.schedule import CalendarEvent
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.archive_import import ensure_archive_capacity, prepare_archive_capacity
from app.services.erasure import sweep
from app.services.inbound_mail import retention
from app.services.malware import get_scanner
from app.tasks import InlineDispatcher
from tests.erasure_helpers import _add_member
from tests.event_helpers import resolve_body
from tests.quota_cases import family_owner
from tests.recent_auth_cases import proof_headers
from tests.test_api_v1 import _auth, _ctx
from tests.test_api_v1_events_privacy import _event
from tests.test_bulk_delete_privacy import _assert_visibility, _linked_source
from tests.test_creator_access_pg import WAIT_S, _tasks

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


async def _blocked(tasks, waiter, holder):
    """Accept a row or advisory wait, so the unfixed implementation reaches its cycle."""
    async with db.SessionLocal() as observer:
        async with asyncio.timeout(WAIT_S):
            while True:
                for task in tasks:
                    if task.done():
                        task.result()
                        pytest.fail("Writer finished without waiting for the held transaction")
                waiting = await observer.scalar(
                    text("SELECT :holder = ANY(pg_blocking_pids(:waiter))"),
                    {"holder": holder, "waiter": waiter},
                )
                await observer.commit()
                if waiting:
                    return
                await asyncio.sleep(0.02)


async def _fixture(client, source):
    token, family, owner = await _ctx(client, f"lock-order-{uuid.uuid4()}@example.com")
    subject = (await _add_member(client, token, family, "Synthetic subject"))["id"]
    resource, survivor = await _linked_source(client, token, family, subject, owner, source, True)
    own = await _event(
        client,
        token,
        family,
        subject,
        title="Synthetic own appointment",
        days=1,
        record=resource if source == "record" else None,
    )
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(own["id"]))
        if source == "document":
            event.document_id = uuid.UUID(resource)
        event.recurrence_interval = 1
        event.recurrence_unit = "day"
        event.recurrence_count = 2
        await session.commit()
    return token, family, owner, subject, resource, survivor, own["id"]


@pytest.mark.parametrize("source", ["record", "document"])
@pytest.mark.parametrize("cycle", ["sweep_delete", "resolve_delete", "resolve_person"])
async def test_row_lock_cycles_serialize_without_losing_source_privacy(
    pg_client, monkeypatch, source, cycle
):
    token, family, owner, subject, resource, survivor, own = await _fixture(pg_client, source)
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}

    if cycle == "sweep_delete":
        original = sweep.delete_rows

        async def hold_events(session, stmt, **kwargs):
            result = await original(session, stmt, **kwargs)
            if stmt.table.name == "calendar_events" and not held.is_set():
                holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                held.set()
                await asyncio.wait_for(release.wait(), WAIT_S)
            return result

        monkeypatch.setattr(sweep, "delete_rows", hold_events)
    else:
        original = api.lock_event

        async def hold_event(session, *args, **kwargs):
            result = await original(session, *args, **kwargs)
            if not held.is_set():
                holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                held.set()
                await asyncio.wait_for(release.wait(), WAIT_S)
            return result

        monkeypatch.setattr(api, "lock_event", hold_event)

    if cycle != "resolve_person":
        # The delete route reaches the family lock through the egress freeze (retention), not a
        # module-level call of its own. The holder has taken its locks before ``held`` is set,
        # so the first attempt after that is the delete's.
        acquire = retention.acquire_family_crypto_lock

        async def watch_delete(session, *args, **kwargs):
            if held.is_set() and not attempted.is_set():
                waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                attempted.set()
            return await acquire(session, *args, **kwargs)

        monkeypatch.setattr(retention, "acquire_family_crypto_lock", watch_delete)

    async def erase():
        async with db.SessionLocal() as session:
            if cycle == "resolve_person":
                waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                attempted.set()
            await sweep.sweep_person_rows(
                session, uuid.UUID(family), uuid.UUID(subject), keep_hereditary_records=False
            )
            await session.commit()

    async def resolve():
        response = await pg_client.post(
            f"/families/{family}/events/{own}/resolve",
            headers=_auth(token),
            json=await resolve_body(own),
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def delete_source():
        response = await pg_client.delete(
            f"/families/{family}/{('records' if source == 'record' else 'documents')}/{resource}",
            headers=_auth(token),
        )
        assert response.status_code == (404 if cycle == "sweep_delete" else 204), response.text

    first = erase() if cycle == "sweep_delete" else resolve()
    second = erase() if cycle == "resolve_person" else delete_source()
    async with _tasks(first) as holders:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(second) as waiters:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(holders + waiters, waiter["pid"], holder["pid"])
                finally:
                    release.set()
                await asyncio.wait_for(asyncio.gather(*holders, *waiters), WAIT_S)
        finally:
            release.set()
    await _assert_visibility(pg_client, token, family, owner, survivor, True)
    async with db.SessionLocal() as session:
        own_event = await session.get(CalendarEvent, uuid.UUID(own))
        if cycle == "resolve_delete":
            assert own_event.exclude_from_processing
            assert getattr(own_event, f"{source}_id") is None
            occurrences = (
                await session.scalars(
                    select(CalendarEvent).where(
                        CalendarEvent.family_id == uuid.UUID(family),
                        CalendarEvent.member_id == uuid.UUID(subject),
                    )
                )
            ).all()
            assert len(occurrences) == 2
            assert all(
                e.exclude_from_processing and getattr(e, f"{source}_id") is None
                for e in occurrences
            )
        else:
            assert own_event is None


async def test_quota_preflight_takes_family_advisory_before_family_row(pg_client):
    token, family, _ = await _ctx(pg_client, f"quota-lock-{uuid.uuid4()}@example.com")
    async with db.SessionLocal() as session:
        row = await session.get(Family, uuid.UUID(family))
        row.member_seats = 100
        await session.commit()
    archive = await pg_client.get(
        f"/families/{family}/archive", headers=await proof_headers(pg_client, _auth(token), family)
    )
    assert archive.status_code == 200, archive.text
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}

    async def family_writer():
        async with db.SessionLocal() as session:
            await acquire_family_crypto_lock(session, uuid.UUID(family), blocking=True)
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
            await session.execute(
                select(Family.id).where(Family.id == uuid.UUID(family)).with_for_update()
            )
            await session.commit()

    async def importer():
        async with db.SessionLocal() as session:
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
                capacity = prepare_archive_capacity(zf)
            with await prepare_portable_import(
                archive.content, get_scanner(), family_id=uuid.UUID(family)
            ) as prepared:
                waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
                attempted.set()
                await ensure_archive_capacity(session, uuid.UUID(family), capacity)
                result = await apply_portable_import(
                    session,
                    uuid.UUID(family),
                    prepared,
                    Principal.worker("test"),
                    dispatcher=InlineDispatcher(),
                    actor_user_id=await family_owner(uuid.UUID(family)),
                )
                assert result.counts["members"] == 1
                await session.commit()

    async with _tasks(family_writer()) as holders:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            async with _tasks(importer()) as waiters:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(holders + waiters, waiter["pid"], holder["pid"])
                finally:
                    release.set()
                await asyncio.wait_for(asyncio.gather(*holders, *waiters), WAIT_S)
        finally:
            release.set()


@pytest.mark.parametrize("kind", ["events", "supplements"])
async def test_keyed_creation_waits_before_receipt_user_foreign_key(pg_client, monkeypatch, kind):
    token, family, member = await _ctx(pg_client, f"receipt-lock-{uuid.uuid4()}@example.com")
    user_id = (await pg_client.get("/me", headers=_auth(token))).json()["id"]
    body = {"member_id": member}
    if kind == "events":
        body.update(title="Synthetic appointment", scheduled_for="2026-10-20")
    else:
        body.update(name="Synthetic regimen", started_on="2026-10-01")
    held, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    holder, waiter = {}, {}

    async def erasure_writer():
        async with db.SessionLocal() as session:
            await acquire_family_crypto_lock(session, uuid.UUID(family), blocking=True)
            holder["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
            held.set()
            await asyncio.wait_for(release.wait(), WAIT_S)
            await session.execute(
                select(User.id).where(User.id == uuid.UUID(user_id)).with_for_update()
            )
            await session.commit()

    # Discover the request backend through its family-lock attempt, before any receipt.
    module = api if kind == "events" else supplement_api
    original = module.acquire_family_crypto_lock

    async def watch(session, *args, **kwargs):
        waiter["pid"] = await session.scalar(text("SELECT pg_backend_pid()"))
        attempted.set()
        return await original(session, *args, **kwargs)

    # Only this test's endpoint is wrapped; the transaction and lock remain real.
    monkeypatch.setattr(module, "acquire_family_crypto_lock", watch)
    async with _tasks(erasure_writer()) as holders:
        try:
            await asyncio.wait_for(held.wait(), WAIT_S)
            headers = {**_auth(token), "Idempotency-Key": "creation-order-0001"}
            async with _tasks(
                pg_client.post(f"/families/{family}/{kind}", headers=headers, json=body)
            ) as creators:
                try:
                    await asyncio.wait_for(attempted.wait(), WAIT_S)
                    await _blocked(holders + creators, waiter["pid"], holder["pid"])
                finally:
                    release.set()
                results = await asyncio.wait_for(asyncio.gather(*holders, *creators), WAIT_S)
                assert results[1].status_code == 201, results[1].text
        finally:
            release.set()
