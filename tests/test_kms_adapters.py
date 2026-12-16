"""The remaining adapters keep durable work on a key-service refusal.

Each test runs the real API/service/worker entrypoint and injects ONLY the remote refusal
(``tests.kms_cases.ArmedKMS``, or a typed ``KMSBusy`` at the worker seam). A refusal is never
a connector "error" status (a reconnect prompt), never a duplicate connect, never a scan
verdict, never an assistant "done", and never a session end.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from arq import Retry
from sqlalchemy import func, select

import app.db as _db
from app.models.integration import Integration
from app.security.kms import KMSBusy
from app.security.principal import Principal
from app.services import oauth_health as oh
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_oauth_sync import _creator_user_id, _make_integration, _register


@pytest.mark.asyncio
async def test_oauth_sync_busy_writes_no_error_status_and_keeps_the_cursor(
    client, monkeypatch, armed_kms
):
    _, unit, member = await _register(client, "kms-oauth@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT"},
        connected_by_user_id=await _creator_user_id(unit),
    )
    last = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        integration.last_synced_at = last
        await session.commit()

    async def fresh(_client, _provider, bundle):
        # ONE refusal (the persist phase after the vendor pull), then the key service has
        # room again: the old catch-all would then have written an "error" status.
        armed_kms.armed, armed_kms.times = True, 1
        return bundle

    async def fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        with pytest.raises(KMSBusy):
            await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        await session.rollback()
    assert armed_kms.refused == 1
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert integration.status == "active"  # no reconnect prompt
        assert integration.last_error is None
        assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == last
        bundle = await oh._load_bundle(session, integration, Principal.worker("test"))
        assert bundle == {"access_token": "AT", "refresh_token": "RT"}  # the grant stays
    assert oh._retry_sleep_left.get() is None


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def libreview_on(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "libreview_enabled", True)


@pytest.mark.asyncio
async def test_libreview_connect_survives_a_busy_first_pull_and_sync_now_is_503(
    client, monkeypatch, armed_kms, libreview_on
):
    import app.services.libreview as libreview
    from app.services.libreview import GlucoseReading

    token, unit, self_id = await _register(client, "kms-llu@example.com")
    reading_at = datetime.datetime(2024, 3, 1, 9, tzinfo=datetime.UTC)

    async def fetch(email, password, region=None, *, patient_id=None, before_request=None):
        armed_kms.armed = True  # refused when the pull locks the grant to store readings
        return [GlucoseReading(reading_at, 90.0)], (region or "eu"), (patient_id or "pat-1")

    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    resp = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    # The connect committed before its optional first pull: it is a success, never a failed
    # answer the person repeats (a second connect would add a second row).
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "active"
    assert body["reading_count"] == 0
    assert armed_kms.refused >= 1
    async with _db.SessionLocal() as session:
        rows = await session.scalar(select(func.count()).select_from(Integration))
        integration = await session.scalar(select(Integration))
        assert rows == 1
        assert integration.last_attempt_at is None  # due on the next scheduled sweep
        assert integration.last_error is None

    armed_kms.armed = False
    sync = await client.post(
        f"/families/{unit}/integrations/{integration.id}/sync", headers=_auth(token)
    )
    assert sync.status_code == 503, sync.text  # refused again during the manual pull
    assert sync.json()["detail"]["code"] == "kms_busy"
    assert sync.headers["retry-after"] == "7"
    assert sync.headers["cache-control"].startswith("no-store")
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration.id)
        assert integration.status == "active"
        assert integration.last_error is None
    # The session survives (a 503, never a 401/403) and a later pull succeeds.
    armed_kms.armed = False

    async def fetch_ok(email, password, region=None, *, patient_id=None, before_request=None):
        return [GlucoseReading(reading_at, 90.0)], (region or "eu"), (patient_id or "pat-1")

    monkeypatch.setattr(libreview, "fetch_glucose", fetch_ok)
    again = await client.post(
        f"/families/{unit}/integrations/{integration.id}/sync", headers=_auth(token)
    )
    assert again.status_code == 200, again.text
    assert again.json()["reading_count"] == 1


@pytest.mark.asyncio
async def test_scan_job_busy_retries_the_same_job_after_the_servers_wait(monkeypatch):
    from app.services import file_scan
    from app.worker import main as worker

    async def busy(*_args, **_kwargs):
        raise KMSBusy(90)

    monkeypatch.setattr(file_scan, "scan_stored_file", busy)
    with pytest.raises(Retry) as retry:
        await worker.scan_file_job({"job_try": 1, "redis": None}, "document", str(uuid.uuid4()))
    assert retry.value.defer_score == 90_000  # never a verdict; the row stays pending
    with pytest.raises(Retry) as retry:
        await worker.scan_file_job({"job_try": 9, "redis": None}, "document", str(uuid.uuid4()))
    assert retry.value.defer_score == 270_000  # the existing backoff when it is longer


@pytest.mark.asyncio
async def test_reindex_job_busy_retries_then_the_nightly_sweep_is_the_backstop(monkeypatch):
    from app.worker import main as worker

    async def busy(*_args, **_kwargs):
        raise KMSBusy(45)

    monkeypatch.setattr(worker, "reindex_family", busy)
    with pytest.raises(Retry) as retry:
        await worker.reindex_family_job({"job_try": 1}, str(uuid.uuid4()))
    assert retry.value.defer_score == 45_000
    with pytest.raises(KMSBusy):
        await worker.reindex_family_job({"job_try": worker._REINDEX_MAX_TRIES}, str(uuid.uuid4()))

    seen: list[uuid.UUID] = []
    families = [uuid.uuid4(), uuid.uuid4()]

    async def with_work(_session):
        return families

    async def one_busy(_session, fid):
        seen.append(fid)
        if fid == families[0]:
            raise KMSBusy(45)
        return 3

    monkeypatch.setattr(worker, "families_with_index_work", with_work)
    monkeypatch.setattr(worker, "reindex_family", one_busy)
    assert await worker.nightly_reindex({}) == 3  # family B still indexed
    assert seen == families


@pytest.mark.asyncio
async def test_reminder_tick_isolates_a_busy_family(monkeypatch):
    from app.worker import main as worker

    busy_family, other = uuid.uuid4(), uuid.uuid4()

    async def batches(_session, *, today, now):
        yield [busy_family, other]

    async def tick(_ctx, fid, _today, _now, _retry):
        if fid == busy_family:
            raise KMSBusy(30)
        return 2

    async def none_due(_session, *, since, now):
        return []

    monkeypatch.setattr(worker, "iter_reminder_family_batches", batches)
    monkeypatch.setattr(worker, "_reminder_family_tick", tick)
    monkeypatch.setattr(worker, "families_with_newly_due_reminders", none_due)
    assert await worker.tick_reminders({}) == 2


async def _assistant_ctx(client, email: str):
    from tests.test_assistant import _ctx

    return await _ctx(client, email)


@pytest.mark.asyncio
async def test_assistant_stream_initial_busy_is_a_503_before_headers(client, armed_kms):
    from app.models.assistant import AssistantMessage, AssistantThread

    token, unit, me = await _assistant_ctx(client, "kms-stream-initial@example.com")
    armed_kms.armed = True
    resp = await client.post(
        f"/families/{unit}/assistant/chat/stream",
        json={"question": "How am I doing?", "member_id": me},
        headers=_auth(token),
    )
    assert resp.status_code == 503, resp.text
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["detail"]["code"] == "kms_busy"
    assert resp.headers["retry-after"] == "7"
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AssistantThread)) == 0
        assert await session.scalar(select(func.count()).select_from(AssistantMessage)) == 0
    armed_kms.armed = False
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_assistant_stream_late_busy_is_one_typed_event_and_saves_nothing(
    client, monkeypatch, armed_kms
):
    import app.api.assistant as assistant
    from app.models.assistant import AssistantMessage, AssistantThread
    from tests.test_assistant import _sse_events

    token, unit, me = await _assistant_ctx(client, "kms-stream-late@example.com")

    async def stream(*_args, **_kwargs):
        yield "partial "
        armed_kms.armed = True  # persisting the answer is refused after tokens went out

    monkeypatch.setattr(assistant, "_stream_answer", stream)
    resp = await client.post(
        f"/families/{unit}/assistant/chat/stream",
        json={"question": "How am I doing?", "member_id": me},
        headers=_auth(token),
    )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    assert events[0] == {"type": "token", "text": "partial "}
    assert events[-1] == {
        "type": "error",
        "code": "kms_busy",
        "message": "This is busy.",
        "retry_after": 7,
    }
    assert not any(event["type"] == "done" for event in events)
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AssistantMessage)) == 0
        # The new conversation's reservation is dropped with its unsaved exchange.
        assert await session.scalar(select(func.count()).select_from(AssistantThread)) == 0


async def _oauth_with_refresh(client, monkeypatch, email):
    _, unit, member = await _register(client, email)
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT"},
        connected_by_user_id=await _creator_user_id(unit),
    )

    async def fresh(_client, _provider, _bundle):
        return {"access_token": "AT2", "refresh_token": "RT2"}  # the vendor rotated them

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    return integration_id


async def _stored_bundle(integration_id):
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        return await oh._load_bundle(session, integration, Principal.worker("test"))


@pytest.mark.asyncio
async def test_rotated_tokens_survive_a_backfill_that_exhausts_the_family_budget(
    client, monkeypatch, armed_kms
):
    """The refreshed bundle is sealed and committed BEFORE the pull: a pull whose persistence
    then exhausts the family's key budget can no longer lose single-use rotated tokens."""
    integration_id = await _oauth_with_refresh(client, monkeypatch, "kms-rotate@example.com")

    async def fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        armed_kms.armed = True  # the backfill spends the family's window: every unwrap refused
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        with pytest.raises(KMSBusy):
            await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        await session.rollback()
    armed_kms.armed = False
    assert await _stored_bundle(integration_id) == {"access_token": "AT2", "refresh_token": "RT2"}


@pytest.mark.asyncio
async def test_a_refused_token_seal_waits_once_with_nothing_held_then_retries(
    client, monkeypatch, armed_kms
):
    integration_id = await _oauth_with_refresh(client, monkeypatch, "kms-seal@example.com")
    pulls: list[bool] = []

    async def fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        pulls.append(True)
        return oh.FetchResult([], [])

    waits: list[tuple[float, bool]] = []
    real_fresh = oh.ensure_fresh

    async def fresh(*args):
        armed_kms.armed, armed_kms.times = True, 1  # the seal right after refresh is refused
        return await real_fresh(*args)

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    armed_kms.retry_after = 9
    async with _db.SessionLocal() as session:

        async def wait(seconds):
            waits.append((seconds, session.in_transaction()))

        monkeypatch.setattr(oh, "_kms_seal_wait", wait)
        integration = await session.get(Integration, integration_id)
        await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        await session.commit()
    assert waits == [(9, False)]  # ONE wait, the server's seconds, no transaction held
    assert pulls == [True]
    assert await _stored_bundle(integration_id) == {"access_token": "AT2", "refresh_token": "RT2"}


@pytest.mark.asyncio
async def test_a_twice_refused_token_seal_stops_before_the_pull(client, monkeypatch, armed_kms):
    integration_id = await _oauth_with_refresh(client, monkeypatch, "kms-seal2@example.com")
    pulls: list[bool] = []

    async def fetch(*_args, **_kwargs):
        pulls.append(True)
        return oh.FetchResult([], [])

    real_fresh = oh.ensure_fresh

    async def fresh(*args):
        armed_kms.armed = True
        return await real_fresh(*args)

    async def wait(seconds):
        assert seconds <= 60

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(oh, "_kms_seal_wait", wait)
    armed_kms.retry_after = 600  # a long server wait is capped at 60 s
    async with _db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        with pytest.raises(KMSBusy):
            await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        await session.rollback()
    assert pulls == []  # no vendor pull with tokens that could not be kept
