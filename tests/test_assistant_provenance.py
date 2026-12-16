"""Complete operational grounding, privacy and erasure of derived conversations."""

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.api import assistant as assistant_api
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.family import FamilyMember
from app.models.supplement import Supplement
from tests.test_assistant import _auth, _ctx, _sse_events
from tests.test_assistant_authority import forbid_protected_work


async def dependency_ids(tid):
    from app.models.assistant import AssistantThreadSource, AssistantThreadSubject

    async with db.SessionLocal() as session:
        subjects = set(
            await session.scalars(
                select(AssistantThreadSubject.member_id).where(
                    AssistantThreadSubject.thread_id == uuid.UUID(str(tid))
                )
            )
        )
        sources = set(
            await session.scalars(
                select(AssistantThreadSource.source_id).where(
                    AssistantThreadSource.thread_id == uuid.UUID(str(tid))
                )
            )
        )
        return subjects, sources


async def send(client, token, fid, endpoint, **payload):
    response = await client.post(
        f"/families/{fid}/assistant/{endpoint}",
        headers=_auth(token),
        json={"question": "Summarize my health", **payload},
    )
    assert response.status_code == 200, response.text
    if endpoint == "chat":
        return response.json()["thread_id"]
    done = [event for event in _sse_events(response.text) if event["type"] == "done"]
    assert len(done) == 1, response.text
    return done[0]["thread_id"]


async def people(client):
    token, fid, a = await _ctx(client, "grounding@example.com")
    result = await client.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Person B"}
    )
    assert result.status_code == 201, result.text
    return token, fid, a, result.json()["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_no_hit_explicit_family_scope_still_records_subjects(
    client, endpoint, frozen_app_clock
):
    token, fid, a, b = await people(client)
    tid = await send(client, token, fid, endpoint)
    assert await dependency_ids(tid) == ({uuid.UUID(a), uuid.UUID(b)}, set())


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_private_source_flip_hides_existing_thread_before_history_decrypt(
    client,
    monkeypatch,
    endpoint,
    frozen_app_clock,
):
    token, fid, a, _ = await people(client)
    result = await client.post(
        f"/families/{fid}/supplements",
        headers=_auth(token),
        json={
            "member_id": a,
            "kind": "medication",
            "name": "Synthetic medicine",
            "frequency": "daily",
        },
    )
    assert result.status_code == 201, result.text
    sid = uuid.UUID(result.json()["id"])
    tid = await send(client, token, fid, endpoint, member_id=a)
    assert sid in (await dependency_ids(tid))[1]
    async with db.SessionLocal() as session:
        (await session.get(Supplement, sid)).exclude_from_processing = True
        await session.commit()
    forbid_protected_work(monkeypatch)
    assert (
        await client.get(f"/families/{fid}/assistant/threads", headers=_auth(token))
    ).json() == []
    assert (
        await client.get(f"/families/{fid}/assistant/threads/{tid}", headers=_auth(token))
    ).status_code == 404
    for chat in ("chat", "chat/stream"):
        response = await client.post(
            f"/families/{fid}/assistant/{chat}",
            headers=_auth(token),
            json={"thread_id": tid, "question": "repeat"},
        )
        assert response.status_code == 404, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["private", "deleted"])
async def test_author_can_still_delete_a_thread_whose_source_left(client, change, frozen_app_clock):
    """A hidden conversation still quotes the source; its author must be able to erase it."""
    token, fid, a, _ = await people(client)
    result = await client.post(
        f"/families/{fid}/supplements",
        headers=_auth(token),
        json={"member_id": a, "kind": "medication", "name": "Synthetic medicine"},
    )
    assert result.status_code == 201, result.text
    sid = uuid.UUID(result.json()["id"])
    tid = await send(client, token, fid, "chat", member_id=a)
    assert sid in (await dependency_ids(tid))[1]
    async with db.SessionLocal() as session:
        supplement = await session.get(Supplement, sid)
        if change == "private":
            supplement.exclude_from_processing = True
        else:
            await session.delete(supplement)
        await session.commit()
    path = f"/families/{fid}/assistant/threads/{tid}"
    assert (await client.get(path, headers=_auth(token))).status_code == 404
    stranger_token, _, _ = await _ctx(client, "g04-stranger@example.com")
    assert (await client.delete(path, headers=_auth(stranger_token))).status_code in {403, 404}
    response = await client.delete(path, headers=_auth(token))
    assert response.status_code == 204, response.text
    async with db.SessionLocal() as session:
        assert await session.get(AssistantThread, uuid.UUID(str(tid))) is None
        assert not list(
            await session.scalars(
                select(AssistantMessage).where(AssistantMessage.thread_id == uuid.UUID(str(tid)))
            )
        )


@pytest.mark.asyncio
async def test_unknown_legacy_threads_erased_on_any_person_sweep(client, frozen_app_clock):
    from app.services.erasure.sweep import sweep_person

    token, fid, a, b = await people(client)
    a_tid = await send(client, token, fid, "chat", member_id=a)
    family_tid = await send(client, token, fid, "chat")
    async with db.SessionLocal() as session:
        legacy = AssistantThread(family_id=uuid.UUID(fid), title_ciphertext=b"legacy")
        session.add(legacy)
        await session.commit()
        legacy_id = legacy.id
        await sweep_person(session, uuid.UUID(fid), uuid.UUID(b), stays="placeholder_hereditary")
        await session.commit()
    async with db.SessionLocal() as session:
        assert await session.get(AssistantThread, uuid.UUID(a_tid)) is not None
        assert await session.get(AssistantThread, uuid.UUID(family_tid)) is None
        assert await session.get(AssistantThread, legacy_id) is None
        assert len(list(await session.scalars(select(AssistantMessage)))) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize(
    "domain,lower,inside,outside",
    [
        ("sleep", "2026-10-18", "2026-10-31", "2026-10-17"),
        ("workout", "2026-10-04", "2026-10-31", "2026-10-03"),
        ("nutrition", "2026-10-25", "2026-10-31", "2026-10-24"),
    ],
)
async def test_diary_provenance_respects_fixed_lookback(
    client,
    monkeypatch,
    endpoint,
    domain,
    lower,
    inside,
    outside,
    frozen_app_clock,
):
    token, fid, a = await _ctx(client, f"{domain}-window@example.com")
    ids = []
    for on in (lower, inside, outside):
        if domain == "sleep":
            path, payload = "sleep-entries", {"night_of": on, "duration_min": 420, "quality": 4}
        elif domain == "workout":
            path, payload = (
                "workout-sessions",
                {
                    "performed_on": on,
                    "activity_type": "running",
                    "title": f"Synthetic run {on}",
                    "duration_min": 45,
                },
            )
        else:
            path, payload = (
                "food-entries",
                {
                    "logged_on": on,
                    "meal": "breakfast",
                    "name": "Synthetic",
                    "nutrients": {"calories": 350},
                },
            )
        result = await client.post(
            f"/families/{fid}/{path}", headers=_auth(token), json={"member_id": a, **payload}
        )
        assert result.status_code == 201, result.text
        ids.append(uuid.UUID(result.json()["id"]))
    captured = []

    async def answer(question, chunks, history, config, **kwargs):
        captured.extend(chunks)
        return "synthetic answer"

    async def stream(*args, **kwargs):
        yield await answer(*args, **kwargs)

    monkeypatch.setattr(assistant_api, "_ai_chat", answer)
    monkeypatch.setattr(assistant_api, "_stream_answer", stream)
    tid = await send(client, token, fid, endpoint, member_id=a)
    _, sources = await dependency_ids(tid)
    assert set(ids[:2]) <= sources
    assert ids[2] not in sources
    grounding = " ".join(chunk.text for chunk in captured)
    assert lower in grounding and inside in grounding and outside not in grounding


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_person_cut_during_generation_never_recreates_thread(
    client, monkeypatch, endpoint, frozen_app_clock
):
    from app.services.erasure.sweep import sweep_person

    token, fid, a = await _ctx(client, "cut-generation@example.com")

    cut_done = []

    async def cut(*args, **kwargs):
        async with db.SessionLocal() as session:
            threads = list(await session.scalars(select(AssistantThread)))
            assert len(threads) == 1  # reservation and dependencies committed before provider
            assert await dependency_ids(threads[0].id) == ({uuid.UUID(a)}, set())
            await sweep_person(session, uuid.UUID(fid), uuid.UUID(a), stays="placeholder")
            await session.commit()
        cut_done.append(True)
        return "ERASED ANSWER"

    async def stream(*args, **kwargs):
        yield await cut(*args, **kwargs)

    monkeypatch.setattr(assistant_api, "_ai_chat", cut)
    monkeypatch.setattr(assistant_api, "_stream_answer", stream)
    response = await client.post(
        f"/families/{fid}/assistant/{endpoint}",
        headers=_auth(token),
        json={"question": "repeat", "member_id": a},
    )
    assert cut_done == [True], "erasure must actually run before the refusal"
    assert "ERASED ANSWER" not in response.text
    if endpoint == "chat/stream":
        assert _sse_events(response.text) == [
            {
                "type": "error",
                "code": "conversation_unavailable",
                "message": "This conversation is no longer available. Start a new conversation.",
            }
        ]
    assert response.status_code == (404 if endpoint == "chat" else 200)
    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(AssistantThread))) == []
        assert list(await session.scalars(select(AssistantMessage))) == []


async def grounded_thread_case(client, *, scope, endpoint):
    """Real indexed sources plus structured rows; no citation-ID stubs."""
    from types import SimpleNamespace

    from app.rag.indexer import reindex_family

    token, fid, a, b = await people(client)
    headers = _auth(token)
    medication = await client.post(
        f"/families/{fid}/supplements",
        headers=headers,
        json={
            "member_id": a,
            "kind": "medication",
            "name": "Synthetic daily medicine",
            "frequency": "daily",
        },
    )
    assert medication.status_code == 201, medication.text
    panels, results = [], []
    for on, value in (("2026-09-01", 6.2), ("2026-10-31", 5.9)):
        panel = await client.post(
            f"/families/{fid}/lab-panels",
            headers=headers,
            json={
                "member_id": a,
                "panel_type": "metabolic",
                "panel_name": "Synthetic review",
                "collected_on": on,
                "results": [{"analyte": "hba1c", "value": value, "unit": "%"}],
            },
        )
        assert panel.status_code == 201, panel.text
        panels.append(uuid.UUID(panel.json()["id"]))
        results.extend(uuid.UUID(row["id"]) for row in panel.json()["results"])
    record = await client.post(
        f"/families/{fid}/records",
        headers=headers,
        json={"member_id": b, "record_type": "condition", "title": "Synthetic vector condition"},
    )
    assert record.status_code == 201, record.text
    document = await client.post(
        f"/families/{fid}/documents",
        headers=headers,
        data={"member_id": b},
        files={"file": ("synthetic.txt", b"Synthetic vector document", "text/plain")},
    )
    assert document.status_code == 201, document.text
    async with db.SessionLocal() as session:
        await reindex_family(session, uuid.UUID(fid), full=True)
        await session.commit()
    tid = await send(
        client, token, fid, endpoint, **({"member_id": a} if scope == "selected" else {})
    )
    return SimpleNamespace(
        token=token,
        family_id=uuid.UUID(fid),
        a_id=uuid.UUID(a),
        b_id=uuid.UUID(b),
        thread_id=uuid.UUID(tid),
        medication_id=uuid.UUID(medication.json()["id"]),
        lab_panel_ids=panels,
        lab_result_ids=results,
        record_id=uuid.UUID(record.json()["id"]),
        document_id=uuid.UUID(document.json()[0]["id"]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_structured_and_unscoped_grounding_tracks_all_subjects(
    client, endpoint, frozen_app_clock
):
    from app.services.assistant_threads import erase_person_threads

    case = await grounded_thread_case(client, scope="family", endpoint=endpoint)
    subjects, sources = await dependency_ids(case.thread_id)
    assert subjects == {case.a_id, case.b_id}
    assert {
        case.medication_id,
        *case.lab_panel_ids,
        *case.lab_result_ids,
        case.record_id,
        case.document_id,
    } <= sources
    async with db.SessionLocal() as session:
        await erase_person_threads(session, family_id=case.family_id, member_id=case.b_id)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await session.get(AssistantThread, case.thread_id) is None


@pytest.mark.asyncio
async def test_later_turn_unions_provenance(client, frozen_app_clock):
    from app.models.assistant import AssistantThreadSource
    from app.rag.indexer import reindex_family
    from app.services.assistant_threads import erase_person_threads

    token, fid, a, b = await people(client)
    first = await client.post(
        f"/families/{fid}/records",
        headers=_auth(token),
        json={"member_id": a, "record_type": "condition", "title": "First synthetic source"},
    )
    assert first.status_code == 201, first.text
    async with db.SessionLocal() as session:
        await reindex_family(session, uuid.UUID(fid), full=True)
        await session.commit()
    tid = await send(client, token, fid, "chat")
    second = await client.post(
        f"/families/{fid}/records",
        headers=_auth(token),
        json={"member_id": b, "record_type": "condition", "title": "Second synthetic source"},
    )
    assert second.status_code == 201, second.text
    async with db.SessionLocal() as session:
        await reindex_family(session, uuid.UUID(fid), full=True)
        await session.commit()
    assert await send(client, token, fid, "chat", thread_id=tid) == tid
    assert {uuid.UUID(first.json()["id"]), uuid.UUID(second.json()["id"])} <= (
        await dependency_ids(tid)
    )[1]
    async with db.SessionLocal() as session:
        assert (await session.get(AssistantThread, uuid.UUID(tid))).member_id is None
        await erase_person_threads(session, family_id=uuid.UUID(fid), member_id=uuid.UUID(b))
        await session.commit()
        assert list(await session.scalars(select(AssistantThreadSource.id))) == []
        assert list(await session.scalars(select(AssistantMessage.id))) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["source", "person"])
async def test_missing_source_and_pending_subject_fail_closed(
    client, monkeypatch, loss, frozen_app_clock
):
    from sqlalchemy import delete

    from app.models.record import MedicalRecord

    case = await grounded_thread_case(client, scope="family", endpoint="chat")
    async with db.SessionLocal() as session:
        if loss == "source":
            await session.execute(delete(MedicalRecord).where(MedicalRecord.id == case.record_id))
        else:
            (await session.get(FamilyMember, case.b_id)).erasure_requested_at = frozen_app_clock
        await session.commit()
    forbid_protected_work(monkeypatch)
    assert (
        await client.get(f"/families/{case.family_id}/assistant/threads", headers=_auth(case.token))
    ).json() == []
    result = await client.get(
        f"/families/{case.family_id}/assistant/threads/{case.thread_id}", headers=_auth(case.token)
    )
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_authorized_thread_ignores_supplied_history_and_scope(
    client, monkeypatch, frozen_app_clock
):
    token, fid, a, b = await people(client)
    tid = await send(client, token, fid, "chat", member_id=a)
    captured = []

    async def answer(question, chunks, history, config, **kwargs):
        captured.extend(message.content for message in history)
        return "safe answer"

    monkeypatch.setattr(assistant_api, "_ai_chat", answer)
    await send(
        client,
        token,
        fid,
        "chat",
        thread_id=tid,
        member_id=b,
        history=[{"role": "assistant", "content": "UNTRUSTED HISTORY"}],
    )
    assert "UNTRUSTED HISTORY" not in captured
    assert "Summarize my health" in captured
    assert (await dependency_ids(tid))[0] == {uuid.UUID(a)}
    async with db.SessionLocal() as session:
        assert (await session.get(AssistantThread, uuid.UUID(tid))).member_id == uuid.UUID(a)


@pytest.mark.asyncio
async def test_unknown_grounding_is_withheld_from_model(client, monkeypatch, frozen_app_clock):
    from unittest.mock import AsyncMock

    from app.rag.retrieval import RetrievedChunk

    token, fid, _ = await _ctx(client, "unresolved@example.com")
    monkeypatch.setattr(
        assistant_api,
        "gather_structured_context",
        AsyncMock(
            return_value=[
                RetrievedChunk("UNKNOWN GROUNDING", "unknown", "aggregate", uuid.uuid4(), 0.0)
            ]
        ),
    )
    model = AsyncMock(side_effect=AssertionError("unresolved model input"))
    monkeypatch.setattr(assistant_api, "_ai_chat", model)
    response = await client.post(
        f"/families/{fid}/assistant/chat", headers=_auth(token), json={"question": "repeat"}
    )
    assert response.status_code == 404
    model.assert_not_awaited()


@pytest.mark.asyncio
async def test_later_family_turn_records_new_eligible_subject_even_without_hits(
    client, frozen_app_clock
):
    token, fid, a = await _ctx(client, "new-subject@example.com")
    tid = await send(client, token, fid, "chat")
    result = await client.post(
        f"/families/{fid}/members",
        headers=_auth(token),
        json={"display_name": "New eligible person"},
    )
    assert result.status_code == 201, result.text
    await send(client, token, fid, "chat", thread_id=tid)
    assert (await dependency_ids(tid))[0] == {uuid.UUID(a), uuid.UUID(result.json()["id"])}


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("visibility", ["private", "family", "sealed"])
async def test_private_journal_is_never_grounding(
    client, monkeypatch, endpoint, visibility, frozen_app_clock
):
    token, fid, a = await _ctx(client, "journal-provenance@example.com")
    result = await client.put(
        f"/families/{fid}/journal-entries",
        headers=_auth(token),
        json={"member_id": a, "entry_date": "2026-10-31", "text": "JOURNAL_SENTINEL", "mood": 2},
    )
    assert result.status_code == 200, result.text
    async with db.SessionLocal() as session:
        from app.models.family import JournalVisibility

        person = await session.get(FamilyMember, uuid.UUID(a))
        person.journal_visibility = (
            JournalVisibility.family if visibility == "family" else JournalVisibility.private
        )
        if visibility == "sealed":
            person.journal_author_user_id = uuid.uuid4()
        await session.commit()
    captured = []

    async def answer(question, chunks, history, config, **kwargs):
        captured.extend(chunks)
        return "safe answer"

    async def stream(*args, **kwargs):
        yield await answer(*args, **kwargs)

    monkeypatch.setattr(assistant_api, "_ai_chat", answer)
    monkeypatch.setattr(assistant_api, "_stream_answer", stream)
    tid = await send(client, token, fid, endpoint, member_id=a)
    assert "JOURNAL_SENTINEL" not in " ".join(chunk.text for chunk in captured)
    assert (await dependency_ids(tid))[1] == set()


@pytest.mark.asyncio
async def test_everything_retention_keeps_conversations(client, frozen_app_clock):
    from app.services.erasure.sweep import sweep_person

    token, fid, a, b = await people(client)
    tid = await send(client, token, fid, "chat")
    async with db.SessionLocal() as session:
        assert await sweep_person(session, uuid.UUID(fid), uuid.UUID(b), stays="everything") == {}
        await session.commit()
        assert await session.get(AssistantThread, uuid.UUID(tid)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instant",
    [
        "2026-03-29T00:30:00Z",
        "2026-03-29T01:30:00Z",
        "2026-10-25T00:30:00Z",
        "2026-10-25T01:30:00Z",
        "2026-10-18T00:15:00+05:45",
    ],
)
async def test_provenance_identifies_sources_by_id_and_keeps_original_instants(
    client, instant, frozen_app_clock
):
    import datetime
    from zoneinfo import ZoneInfo

    from app.models.measurement import Measurement

    token, fid, a = await _ctx(client, "instant-provenance@example.com")
    expected = datetime.datetime.fromisoformat(instant.replace("Z", "+00:00"))
    # SQLite drops timezone offsets on bind. Use the equivalent UTC wire instant here;
    # the paired PG proof sends the original offset and asserts native timestamptz.
    response = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": a,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": expected.astimezone(datetime.UTC).isoformat(),
        },
    )
    assert response.status_code == 201, response.text
    sid = uuid.UUID(response.json()["id"])
    tid = await send(client, token, fid, "chat", member_id=a)
    assert sid in (await dependency_ids(tid))[1]
    async with db.SessionLocal() as session:
        stored = (await session.get(Measurement, sid)).measured_at
        if stored.tzinfo is None:
            stored = stored.replace(tzinfo=datetime.UTC)
        assert stored.astimezone(datetime.UTC) == expected.astimezone(datetime.UTC)
        messages = list(
            await session.scalars(
                select(AssistantMessage).where(AssistantMessage.thread_id == uuid.UUID(tid))
            )
        )
        for message in messages:
            sent = message.sent_at
            if sent.tzinfo is None:
                sent = sent.replace(tzinfo=datetime.UTC)
            assert sent.astimezone(datetime.UTC) == frozen_app_clock
    if instant.startswith("2026-10-25"):
        local = expected.astimezone(ZoneInfo("Europe/London"))
        assert local.hour == 1
        assert local.fold == int(instant == "2026-10-25T01:30:00Z")
    if "+05:45" in instant:
        assert expected.astimezone(ZoneInfo("Asia/Kathmandu")).hour == 0
