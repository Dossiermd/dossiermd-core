"""Actual final source/family conflicts; execution requires disposable migrated PG/Redis."""

import asyncio
import datetime
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.api import documents as document_api
from app.models.family import Family
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.models.supplement import Supplement
from app.services import private_egress
from app.worker import main as worker
from tests.policy_assertions import no_policy_effects
from tests.private_egress_helpers import prepare_digest_dispatch_case, prepare_manual_extract_case

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
]
_actor = ContextVar("processing_race_actor", default=None)
_final = ContextVar("processing_final_release", default=False)


@dataclass
class ProcessingRaceResult:
    blocking_edge_observed: bool
    status: int | None = None
    forbidden_decrypts: int = 0
    extraction_calls: int = 0
    transport_bodies: tuple[str, ...] = ()
    next_status: int | None = None
    attention_count: int = 0
    next_attention_count: int = 0
    worker_sent: int = 0
    next_counts: object | None = None


async def run_processing_privacy_race(
    pg_race,
    pg_client,
    monkeypatch,
    *,
    operation,
    privacy_first,
    parent_link="direct",
    stored_text=True,
    mutation="service_private",
    source_kind="medical_records",
    mixed=False,
    mail=None,
):
    manual = operation.startswith("document_")
    if manual:
        case = await prepare_manual_extract_case(
            pg_client, parent_link=parent_link, stored_text=stored_text, private=False
        )
        model, source_id = MedicalRecord, case.parent_id
        route = "lab-extract" if operation == "document_lab_extract" else "extract"
    else:
        kind = "weekly" if operation == "weekly_digest" else "caregiver"
        case = await prepare_digest_dispatch_case(
            pg_client, kind=kind, mixed=mixed, source_kind=source_kind
        )
        # The digest workers sweep EVERY opted-in family, and this lane's database keeps
        # every earlier test's families: switch theirs off so only this case's unit is swept.
        async with db.SessionLocal() as session:
            await session.execute(
                update(Family)
                .where(Family.id != case.family_id)
                .values(digest_email_enabled=False, caregiver_digest_enabled=False)
            )
            await session.commit()
        model = {
            "medical_records": MedicalRecord,
            "connected_record": MedicalRecord,
            "calendar_events": CalendarEvent,
            "supplements": Supplement,
        }[source_kind]
        source_id = case.source_id

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                value = datetime.datetime.combine(
                    case.today, datetime.time(12), tzinfo=datetime.UTC
                )
                return value.astimezone(tz) if tz else value.replace(tzinfo=None)

        monkeypatch.setattr(worker, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    first = "mutation" if privacy_first else "operation"
    held, release = asyncio.Event(), asyncio.Event()
    arrived = {name: asyncio.Event() for name in ("operation", "mutation")}
    pids = {}
    observed = False
    scalar, execute = AsyncSession.scalar, AsyncSession.execute
    freeze = private_egress.lock_source_egress_families

    async def checkpoint(session):
        actor = _actor.get()
        pids[actor] = await scalar(session, text("SELECT pg_backend_pid()"))
        arrived[actor].set()

    async def frozen(session, **kwargs):
        actor = _actor.get()
        relevant = actor and (actor == "mutation" or _final.get() or privacy_first)
        if relevant and mutation != "raw_private":
            await checkpoint(session)
        result = await freeze(session, **kwargs)
        if relevant and mutation != "raw_private" and actor == first and not held.is_set():
            held.set()
            await release.wait()
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "lock_source_egress_families", None) is freeze
        ):
            monkeypatch.setattr(module, "lock_source_egress_families", frozen)

    # A worker (its owner lookup) and an application writer (a supplement edit) take the family
    # crypto lock themselves before any egress fence, so they arrive at their blocking edge there.
    from app.security import locks

    acquire = locks.acquire_family_crypto_lock

    async def arriving_lock(session, family_id, **kwargs):
        actor = _actor.get()
        relevant = actor and (actor == "mutation" or _final.get() or privacy_first)
        if relevant and mutation != "raw_private" and actor not in pids:
            await checkpoint(session)
        result = await acquire(session, family_id, **kwargs)
        # A writer that never reaches an egress fence (a supplement edit) is parked here, once
        # it holds the lock, exactly where the fence's own hook would park it.
        if (
            relevant
            and result is not False
            and mutation != "raw_private"
            and actor == first
            and not held.is_set()
        ):
            held.set()
            await release.wait()
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "acquire_family_crypto_lock", None) is acquire
        ):
            monkeypatch.setattr(module, "acquire_family_crypto_lock", arriving_lock)

    def traced(original):
        async def call(session, statement, *args, **kwargs):
            actor = _actor.get()
            lock = getattr(statement, "_for_update_arg", None)
            relevant = (
                actor
                and mutation == "raw_private"
                and lock is not None
                and any(
                    getattr(t, "name", None) == model.__tablename__
                    for t in statement.get_final_froms()
                )
                and (actor == "mutation" or _final.get() or privacy_first)
            )
            if relevant:
                await checkpoint(session)
            result = await original(session, statement, *args, **kwargs)
            if relevant and actor == first and not held.is_set():
                held.set()
                await release.wait()
            return result

        return call

    monkeypatch.setattr(AsyncSession, "scalar", traced(scalar))
    monkeypatch.setattr(AsyncSession, "execute", traced(execute))
    recheck = document_api._recheck_review_snapshot

    async def final_review(*args, **kwargs):
        token = _final.set(True)
        try:
            return await recheck(*args, **kwargs)
        finally:
            _final.reset(token)

    monkeypatch.setattr(document_api, "_recheck_review_snapshot", final_review)
    attention_counts = []
    if operation == "caregiver_digest":
        from app.services import caregiver

        count_attention = caregiver.members_needing_attention

        async def counted_attention(*args, **kwargs):
            result = await count_attention(*args, **kwargs)
            if _final.get():
                attention_counts.append(result)
            return result

        monkeypatch.setattr(caregiver, "members_needing_attention", counted_attention)
    callbacks = worker._digest_dispatch_callbacks
    from contextlib import asynccontextmanager

    def final_digest(**kwargs):
        guard, body = callbacks(**kwargs)

        @asynccontextmanager
        async def wrapped():
            token = _final.set(True)
            try:
                async with guard() as allowed:
                    yield allowed
            finally:
                _final.reset(token)

        return wrapped, body

    monkeypatch.setattr(worker, "_digest_dispatch_callbacks", final_digest)

    async def operate():
        if first != "operation":
            await held.wait()
        token = _actor.set("operation")
        try:
            with no_policy_effects(
                monkeypatch,
                forbidden_contexts=(f"document:{case.document_id}".encode(),) if manual else (),
                # Keeping the record private seals its file's text again, under the private key.
                only_when=lambda: _actor.get() == "operation",
            ) as effects:
                if manual:
                    outcome = await pg_client.post(
                        f"/families/{case.family_id}/documents/{case.document_id}/{route}",
                        headers={"Authorization": f"Bearer {case.token}"},
                    )
                else:
                    outcome = await getattr(worker, operation)({})
            return outcome, effects
        finally:
            _actor.reset(token)

    async def mutate():
        if first != "mutation":
            await held.wait()
        token = _actor.set("mutation")
        try:
            if mutation == "raw_private":
                async with pg_race.participant("processing-privacy") as participant:
                    await participant.session.execute(
                        select(model.id).where(model.id == source_id).with_for_update()
                    )
                    await participant.session.execute(
                        update(model)
                        .where(model.id == source_id)
                        .values(exclude_from_processing=True)
                    )
                    await participant.session.commit()
            elif manual:
                response = await pg_client.patch(
                    f"/families/{case.family_id}/records/{source_id}",
                    headers={"Authorization": f"Bearer {case.token}"},
                    json={"exclude_from_processing": True},
                )
                assert response.status_code == 200, response.text
            else:
                await case.privatize()
        finally:
            _actor.reset(token)

    async def witness():
        nonlocal observed
        await held.wait()
        waiter = "operation" if privacy_first else "mutation"
        await arrived[waiter].wait()
        try:
            await pg_race.assert_blocked(pids[waiter], pids[first])
            observed = True
        finally:
            release.set()

    try:
        results = await pg_race.run(operate, mutate, witness)
    finally:
        release.set()
    outcome, effects = results[0]
    result = ProcessingRaceResult(
        observed,
        forbidden_decrypts=effects.forbidden_decrypts,
        extraction_calls=effects.extraction_calls,
    )
    if manual:
        result.status = outcome.status_code
        if result.status == 200:
            assert outcome.json()["candidates"]
        result.next_status = (
            await pg_client.post(
                f"/families/{case.family_id}/documents/{case.document_id}/{route}",
                headers={"Authorization": f"Bearer {case.token}"},
            )
        ).status_code
    else:
        result.worker_sent = outcome
        result.transport_bodies = tuple(message["text"] for message in mail.sent)
        if operation == "caregiver_digest":
            from app.services.caregiver import members_needing_attention

            async with db.SessionLocal() as session:
                result.next_attention_count = await members_needing_attention(
                    session, case.family_id, case.today
                )
            # No final dispatch check runs when the privacy cut came first and nobody needs a
            # check-in any more: that is a count of zero, observed before any send.
            result.attention_count = attention_counts[-1] if attention_counts else 0
            remaining = 2 if mixed else 0
            case.today += datetime.timedelta(days=7)
            assert await worker.caregiver_digest({}) == int(remaining > 0)
            if remaining:
                assert mail.sent[-1]["text"].startswith("2 people need a check-in")
        else:
            from app.services.digest import digest_counts

            async with db.SessionLocal() as session:
                result.next_counts = await digest_counts(session, case.family_id, case.today)
    return result


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("operation", ["document_extract", "document_lab_extract"])
@pytest.mark.parametrize("parent_link", ["direct", "collection"])
# A preview reads only the stored extraction, so the race below needs stored text.
# A legacy NULL extraction has no race to serialise: it refuses first (next test).
@pytest.mark.parametrize("stored_text", [True])
@pytest.mark.parametrize("mutation", ["service_private", "raw_private"])
async def test_manual_extract_serializes_parent_privacy(
    pg_race, pg_client, monkeypatch, operation, privacy_first, parent_link, stored_text, mutation
):
    result = await run_processing_privacy_race(
        pg_race,
        pg_client,
        monkeypatch,
        operation=operation,
        privacy_first=privacy_first,
        parent_link=parent_link,
        stored_text=stored_text,
        mutation=mutation,
    )
    assert result.blocking_edge_observed
    assert result.next_status == 409
    assert result.status == (409 if privacy_first else 200)
    if privacy_first:
        assert result.forbidden_decrypts == result.extraction_calls == 0
    else:
        assert result.extraction_calls > 0


@pytest.mark.parametrize("operation", ["document_extract", "document_lab_extract"])
@pytest.mark.parametrize("parent_link", ["direct", "collection"])
async def test_manual_extract_of_a_legacy_null_extraction_refuses_before_any_decrypt(
    pg_client, monkeypatch, operation, parent_link
):
    case = await prepare_manual_extract_case(
        pg_client, parent_link=parent_link, stored_text=False, private=False
    )
    route = "lab-extract" if operation == "document_lab_extract" else "extract"
    with no_policy_effects(
        monkeypatch, forbidden_contexts=(f"document:{case.document_id}".encode(),)
    ) as effects:
        response = await pg_client.post(
            f"/families/{case.family_id}/documents/{case.document_id}/{route}",
            headers={"Authorization": f"Bearer {case.token}"},
        )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "extraction_not_ready"
    assert effects.forbidden_decrypts == effects.extraction_calls == 0


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize(
    "source_kind,mutation",
    [
        ("calendar_events", "raw_private"),
        ("medical_records", "service_private"),
        ("medical_records", "raw_private"),
        ("supplements", "service_private"),
        ("supplements", "raw_private"),
    ],
)
async def test_caregiver_digest_serializes_privacy_at_dispatch(
    pg_race, pg_client, monkeypatch, mail, privacy_first, mixed, source_kind, mutation
):
    result = await run_processing_privacy_race(
        pg_race,
        pg_client,
        monkeypatch,
        operation="caregiver_digest",
        privacy_first=privacy_first,
        mixed=mixed,
        source_kind=source_kind,
        mutation=mutation,
        mail=mail,
    )
    remaining = 2 if mixed else 0
    expected = remaining if privacy_first else remaining + 1
    assert result.blocking_edge_observed
    assert result.attention_count == expected
    assert result.next_attention_count == remaining
    assert result.worker_sent == int(expected > 0)
    assert len(result.transport_bodies) == int(expected > 0)
    assert result.forbidden_decrypts == result.extraction_calls == 0


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize(
    "source_kind,mutation",
    [
        ("calendar_events", "raw_private"),
        ("medical_records", "service_private"),
        ("medical_records", "raw_private"),
        ("connected_record", "service_private"),
        ("connected_record", "raw_private"),
    ],
)
async def test_weekly_digest_serializes_privacy_at_dispatch(
    pg_race, pg_client, monkeypatch, mail, privacy_first, mixed, source_kind, mutation
):
    result = await run_processing_privacy_race(
        pg_race,
        pg_client,
        monkeypatch,
        operation="weekly_digest",
        privacy_first=privacy_first,
        mixed=mixed,
        source_kind=source_kind,
        mutation=mutation,
        mail=mail,
    )
    assert result.blocking_edge_observed
    assert result.worker_sent == int(mixed or not privacy_first)
    assert len(result.transport_bodies) == result.worker_sent
    assert result.forbidden_decrypts == result.extraction_calls == 0
    from app.services.digest import DigestCounts, digest_email_text
    from app.services.email import web_base_url

    remaining = DigestCounts(1, 1, 2) if mixed else DigestCounts(0, 0, 0)
    assert result.next_counts == remaining
    if result.worker_sent:
        extra = 0 if privacy_first else 1
        counts = DigestCounts(
            remaining.overdue + (extra if source_kind != "connected_record" else 0),
            remaining.upcoming,
            remaining.unread + extra,
        )
        assert result.transport_bodies == (
            digest_email_text(counts, "Unit", f"{web_base_url()}/digest"),
        )


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("operation", ["index", "retrieval", "structured", "explanation"])
@pytest.mark.parametrize("mutation", ["private", "delete"])
async def test_processing_consumers_serialize_current_source(
    pg_race, pg_client, monkeypatch, frozen_app_clock, privacy_first, operation, mutation
):
    from app.rag.indexer import reindex_family
    from app.rag.retrieval import prepare_retrieval_query, retrieve_prepared
    from app.rag.structured import gather_structured_context
    from app.schemas.record_explanations import SourceRef
    from app.security import locks
    from app.security.principal import Principal
    from app.services.record_explanations.sources import ExplanationUnavailable, load_source
    from tests.test_private_processing_async import readable_case

    case = await readable_case(pg_client)
    if operation == "retrieval":
        async with db.SessionLocal() as session:
            assert await reindex_family(session, case.family_id, full=True) == 2
            await session.commit()
    query = await prepare_retrieval_query("Public")
    first = "mutation" if privacy_first else "operation"
    held, release = asyncio.Event(), asyncio.Event()
    arrived = {name: asyncio.Event() for name in ("operation", "mutation")}
    pids = {}
    acquire = locks.acquire_family_crypto_lock
    acquire_read = locks.acquire_family_crypto_read_lock

    async def observed_lock(session, family_id, *, _lock=acquire, **kwargs):
        actor = _actor.get()
        if actor and actor not in pids:
            pids[actor] = await session.scalar(text("SELECT pg_backend_pid()"))
            arrived[actor].set()
        result = await _lock(session, family_id, **kwargs)
        if actor == first and family_id == case.family_id and not held.is_set():
            held.set()
            await release.wait()
        return result

    async def observed_read_lock(session, family_id):
        await observed_lock(session, family_id, _lock=acquire_read)

    for module in tuple(sys.modules.values()):
        if module is None or not getattr(module, "__name__", "").startswith("app."):
            continue
        if getattr(module, "acquire_family_crypto_lock", None) is acquire:
            monkeypatch.setattr(module, "acquire_family_crypto_lock", observed_lock)
        if getattr(module, "acquire_family_crypto_read_lock", None) is acquire_read:
            monkeypatch.setattr(module, "acquire_family_crypto_read_lock", observed_read_lock)

    async def operate():
        if privacy_first:
            await held.wait()
        marker = _actor.set("operation")
        try:
            async with db.SessionLocal() as session:
                with no_policy_effects(
                    monkeypatch,
                    forbidden_contexts=(
                        f"record:{case.parent_id}".encode(),
                        f"document:{case.document_id}".encode(),
                    ),
                    # The privacy mutation runs concurrently and decrypts its own record.
                    only_when=lambda: _actor.get() == "operation",
                ) as effects:
                    if operation == "index":
                        result = await reindex_family(session, case.family_id, full=True)
                    elif operation == "retrieval":
                        result = await retrieve_prepared(
                            session, case.family_id, query, Principal.worker("test")
                        )
                    elif operation == "structured":
                        result = await gather_structured_context(
                            session,
                            case.family_id,
                            Principal.user(str(case.user_id)),
                            user_id=case.user_id,
                            member_id=case.member_id,
                        )
                    else:
                        try:
                            result = await load_source(
                                session,
                                case.family_id,
                                SourceRef(kind="document", id=case.document_id),
                                Principal.user(str(case.user_id)),
                                user_id=case.user_id,
                            )
                        except ExplanationUnavailable:
                            result = None
                await session.commit()
                return result, effects
        finally:
            _actor.reset(marker)

    async def mutate():
        if not privacy_first:
            await held.wait()
        marker = _actor.set("mutation")
        try:
            path = f"/families/{case.family_id}/records/{case.parent_id}"
            headers = {"Authorization": f"Bearer {case.token}"}
            # Deletion first latches the effective private ancestry, as a real private cut does.
            response = await pg_client.patch(
                path, headers=headers, json={"exclude_from_processing": True}
            )
            assert response.status_code == 200, response.text
            if mutation == "delete":
                response = await pg_client.delete(path, headers=headers)
                assert response.status_code == 204, response.text
        finally:
            _actor.reset(marker)

    async def witness():
        await held.wait()
        other = "operation" if privacy_first else "mutation"
        await arrived[other].wait()
        await pg_race.assert_blocked(pids[other], pids[first])
        release.set()

    try:
        (result, effects), _, _ = await pg_race.run(operate, mutate, witness)
    finally:
        release.set()
    if privacy_first:
        assert not result
        assert effects.forbidden_decrypts == effects.extraction_calls == effects.vendor_calls == 0
    elif operation != "index":
        assert result  # A release admitted first may finish; later reads must deny.
    async with db.SessionLocal() as session:
        assert not await retrieve_prepared(session, case.family_id, query, Principal.worker("test"))


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("raw", [False, True])
async def test_voice_hint_source_serializes_privacy(
    pg_race, pg_client, monkeypatch, privacy_first, raw
):
    import uuid

    import httpx

    from app.api import voice
    from app.config import get_settings
    from app.security import locks
    from tests.test_voice import _add_supplement, _auth, _unit

    token, fid, mid = await _unit(pg_client, f"voice-hint-race-{uuid.uuid4().hex[:8]}@example.com")
    sid = uuid.UUID(await _add_supplement(pg_client, token, fid, mid, "Vitamin D3"))
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(voice, "_is_external_host", lambda _: False)
    bodies = []

    async def transport(request):
        bodies.append(request.content)
        return httpx.Response(200, json={"text": "Synthetic capture"})

    original_client = httpx.AsyncClient

    # Transcription reaches the sidecar through ai_service_client; stand in for its pinned
    # client. The effect observers wrap ``httpx.AsyncClient.send``, which this one still uses.
    async def transport_client(timeout):
        return original_client(transport=httpx.MockTransport(transport), timeout=timeout)

    monkeypatch.setattr(voice, "ai_service_client", transport_client)
    first = "mutation" if privacy_first else "operation"
    held, release = asyncio.Event(), asyncio.Event()
    arrived = {key: asyncio.Event() for key in ("operation", "mutation")}
    pids = {}
    acquire, execute, scalar = (
        locks.acquire_family_crypto_lock,
        AsyncSession.execute,
        AsyncSession.scalar,
    )

    async def checkpoint(session):
        actor = _actor.get()
        pids[actor] = await scalar(session, text("SELECT pg_backend_pid()"))
        arrived[actor].set()

    async def parked(actor):
        if actor == first and not held.is_set():
            held.set()
            await release.wait()

    async def locked(session, family_id, *, blocking=False):
        actor = _actor.get()
        if actor and not raw:
            await checkpoint(session)
        result = await acquire(session, family_id, blocking=blocking)
        if actor and not raw:
            await parked(actor)
        return result

    async def selected(session, statement, *args, **kwargs):
        actor = _actor.get()
        relevant = (
            raw
            and actor
            and getattr(statement, "_for_update_arg", None) is not None
            and any(
                getattr(table, "name", None) == "supplements"
                for table in statement.get_final_froms()
            )
        )
        if relevant:
            await checkpoint(session)
        result = await execute(session, statement, *args, **kwargs)
        if relevant:
            await parked(actor)
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "acquire_family_crypto_lock", None) is acquire
        ):
            monkeypatch.setattr(module, "acquire_family_crypto_lock", locked)
    monkeypatch.setattr(AsyncSession, "execute", selected)

    async def operate():
        if privacy_first:
            await held.wait()
        marker = _actor.set("operation")
        try:
            with no_policy_effects(
                monkeypatch,
                forbidden_contexts=(f"supplement:{sid}".encode(),),
                # The privacy mutation runs concurrently and decrypts its own supplement.
                only_when=lambda: _actor.get() == "operation",
            ) as effects:
                response = await pg_client.post(
                    f"/voice/transcribe?family_id={fid}",
                    headers=_auth(token),
                    files={"file": ("clip.webm", b"synthetic-audio", "audio/webm")},
                    data={"hints": "Vitamin D3"},
                )
            return response, effects
        finally:
            _actor.reset(marker)

    async def mutate():
        if not privacy_first:
            await held.wait()
        marker = _actor.set("mutation")
        try:
            if raw:
                async with pg_race.participant("voice-privacy") as participant:
                    await participant.session.execute(
                        select(Supplement.id).where(Supplement.id == sid).with_for_update()
                    )
                    await participant.session.execute(
                        update(Supplement)
                        .where(Supplement.id == sid)
                        .values(exclude_from_processing=True)
                    )
                    await participant.session.commit()
            else:
                response = await pg_client.patch(
                    f"/families/{fid}/supplements/{sid}",
                    headers=_auth(token),
                    json={"exclude_from_processing": True},
                )
                assert response.status_code == 200, response.text
        finally:
            _actor.reset(marker)

    async def witness():
        await held.wait()
        other = "operation" if privacy_first else "mutation"
        await arrived[other].wait()
        await pg_race.assert_blocked(pids[other], pids[first])
        release.set()

    try:
        (response, effects), _, _ = await pg_race.run(operate, mutate, witness)
    finally:
        release.set()
    assert response.status_code in (200, 404), response.text
    if privacy_first:
        assert response.status_code == 200
        assert effects.forbidden_decrypts == 0
        assert len(bodies) == 1 and b"Vitamin D3" not in bodies[0]
    async with db.SessionLocal() as session:
        assert (await session.get(Supplement, sid)).exclude_from_processing
