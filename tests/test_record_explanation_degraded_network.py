"""Record explanations under a degraded network.

An unanswered generation-identity probe (the AI sidecar down, black-holed or restarting
while generation IS configured) means "couldn't check", never a verdict. It must not make
cache-status tell a phone to delete its saved copy, answer a read as a 200 "failed"
artifact (phones delete on that too), make source discovery report that no explanation
exists or prefer an unreadable result over a readable one, empty the saved-questions page,
or pin a queued request to a permanent failure once the outage has exhausted its job. A
stalled Redis must not hold the family lock. Retried creates and saved-question updates
(a response lost after the commit) must not add state.
"""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select

import app.db as db
from app.models.ai_job import AiJob
from app.models.record_explanation import RecordExplanation
from app.services.record_explanations.transport import DestinationUnavailable
from tests.test_record_explanation_lifecycle import _setup
from tests.test_record_explanation_saved_questions import generated
from tests.test_record_explanations_api import create_auto, endpoint, read_out
from tests.test_record_explanations_api import model_transport as model_transport
from tests.test_scaling_backup import _auth


def sidecar_unreachable(model_transport) -> None:
    async def refuse() -> None:
        raise DestinationUnavailable()

    model_transport["probe_hook"] = refuse


async def ready_explanation(client):
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    await process_next_ai_job(db.SessionLocal)
    assert (await read_out(client, ctx, out["id"]))["state"] == "ready"
    return ctx, ref, out["id"]


async def count(model, family_id) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count()).select_from(model).where(model.family_id == UUID(family_id))
        )


async def test_cache_status_never_discards_a_ready_explanation_while_the_sidecar_is_unreachable(
    client, model_transport
):
    ctx, ref, id = await ready_explanation(client)
    url, headers = f"{endpoint(ctx)}/cache-status", _auth(ctx[0])
    sidecar_unreachable(model_transport)
    check = await client.get(url, headers=headers, params={"ids": id})
    # "discard" would make the phone delete its saved copy over an outage.
    assert check.status_code == 503, check.text
    assert check.json() == {"detail": "provider_unavailable"}
    assert "no-store" in check.headers["cache-control"]
    model_transport["probe_hook"] = None
    recovered = await client.get(url, headers=headers, params={"ids": id})
    assert recovered.json() == [{"id": id, "status": "usable"}]


async def test_cache_status_keeps_discarding_when_no_generation_service_is_configured(
    client, model_transport, monkeypatch
):
    from app.config import get_settings

    ctx, ref, id = await ready_explanation(client)
    sidecar_unreachable(model_transport)
    monkeypatch.setattr(get_settings(), "ai_service_url", "")
    check = await client.get(
        f"{endpoint(ctx)}/cache-status", headers=_auth(ctx[0]), params={"ids": id}
    )
    # Not an outage: this deployment has no generation to verify against at all.
    assert check.status_code == 200 and check.json() == [{"id": id, "status": "discard"}]


async def test_a_service_url_outside_the_allowlist_is_no_generation_not_an_outage(
    client, model_transport, monkeypatch
):
    from app.config import get_settings
    from app.services.record_explanations import generation, transport

    ctx, uid, ref, id = await generated(client)
    base, headers = endpoint(ctx), _auth(ctx[0])
    saved = await client.put(f"{base}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    assert saved.status_code == 200, saved.text
    # docker-compose's default and a production deployment: the URL is set, the allowlist is not,
    # so the real resolve_destination refuses before any network call, on every request.
    # Nothing is down: this deployment has no generation, and keeps master's projection.
    monkeypatch.setattr(generation, "resolve_destination", transport.resolve_destination)
    monkeypatch.setattr(get_settings(), "ai_record_explanation_allowed_origins", "")
    cache = await client.get(f"{base}/cache-status", headers=headers, params={"ids": str(id)})
    assert cache.status_code == 200, cache.text
    assert cache.json() == [{"id": str(id), "status": "discard"}]
    read = await client.get(f"{base}/{id}", headers=headers)
    assert read.status_code == 200, read.text
    assert (read.json()["state"], read.json()["reason"]) == ("failed", "provider_unavailable")
    preview = await client.get(f"{base}/sources/record/{ref.id}", headers=headers)
    assert preview.status_code == 200 and preview.json()["latest_result_id"] is None
    page = await client.get(
        f"{base}/saved-questions", headers=headers, params={"member_id": ctx[2]}
    )
    assert page.status_code == 200 and page.json()["items"] == []
    put = await client.put(f"{base}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    assert put.status_code == 422 and put.json() == {"detail": "invalid_selection"}
    assert model_transport["calls"] == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("http://10.0.0.3:8001", "http://10.0.0.3:8001"),
        ("http://10.0.0.3:8001/", "http://10.0.0.3:8001/"),
        ("http://10.0.0.3", "http://10.0.0.3:80"),
        ("http://10.0.0.3:8001", " http://127.0.0.1:9 , http://10.0.0.3:8001 "),
        ("http://10.0.0.3:8001", ""),
        ("", "http://10.0.0.3:8001"),
        ("http://10.0.0.3:8001", "http://10.0.0.3:8002"),
        ("https://10.0.0.3:8001", "http://10.0.0.3:8001"),
        ("http://10.0.0.3:8001", "http://10.0.0.3:8001/v1"),
        ("http://10.0.0.3:8001", "http://10.0.0.3:8001, ftp://10.0.0.3"),
        ("http://10.0.0.3:8001?x=1", "http://10.0.0.3:8001"),
    ],
)
async def test_generation_configured_is_resolve_destinations_static_precondition(
    monkeypatch, url, allowed
):
    from app.config import get_settings
    from app.services.record_explanations import generation, transport

    monkeypatch.setattr(get_settings(), "ai_service_url", url)
    monkeypatch.setattr(get_settings(), "ai_record_explanation_allowed_origins", allowed)
    try:
        await transport.resolve_destination(url, allowed)  # IP literals: no DNS lookup
        resolves = True
    except DestinationUnavailable:
        resolves = False
    assert generation.generation_configured() is resolves


async def test_source_discovery_still_finds_a_ready_explanation_while_the_sidecar_is_unreachable(
    client, model_transport
):
    ctx, ref, id = await ready_explanation(client)
    sidecar_unreachable(model_transport)
    preview = await client.get(f"{endpoint(ctx)}/sources/record/{ref.id}", headers=_auth(ctx[0]))
    assert preview.status_code == 200, preview.text
    # Not "no explanation yet": the reader opens it and gets a retryable 503 (phones show
    # their saved copy), with basic details still on offer from the source manifest.
    assert preview.json()["latest_result_id"] == id
    assert preview.json()["source"] is not None
    read = await client.get(f"{endpoint(ctx)}/{id}", headers=_auth(ctx[0]))
    assert read.status_code == 503 and read.json() == {"detail": "provider_unavailable"}


async def test_source_discovery_prefers_a_readable_basic_result_over_an_unchecked_newer_one(
    client, model_transport
):
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    ready = await create_auto(client, ctx, ref)
    await process_next_ai_job(db.SessionLocal)
    basic = await create_auto(client, ctx, ref, mode="basic")
    assert basic["state"] == "basic" and basic["id"] != ready["id"]
    async with db.SessionLocal() as session:
        newer = await session.get(RecordExplanation, UUID(ready["id"]))
        older = await session.get(RecordExplanation, UUID(basic["id"]))
        assert newer.state == "ready"
        newer.created_at = older.created_at + timedelta(minutes=5)
        await session.commit()
    sidecar_unreachable(model_transport)
    preview = await client.get(f"{endpoint(ctx)}/sources/record/{ref.id}", headers=_auth(ctx[0]))
    assert preview.status_code == 200, preview.text
    # The basic result reads now; the newer generated one can't be checked. Content wins.
    assert preview.json()["latest_result_id"] == basic["id"]
    read = await read_out(client, ctx, basic["id"])
    assert read["state"] == "basic" and read["result"] is not None


async def test_reading_a_ready_explanation_while_the_sidecar_is_unreachable_is_503_not_failed(
    client, model_transport
):
    ctx, ref, id = await ready_explanation(client)
    url, headers = f"{endpoint(ctx)}/{id}", _auth(ctx[0])
    sidecar_unreachable(model_transport)
    read = await client.get(url, headers=headers)
    # A 200 "failed" is an answer about the artifact: phones delete the saved copy on it.
    # "Couldn't check" is 503, which they answer from the saved copy instead.
    assert read.status_code == 503, read.text
    assert read.json() == {"detail": "provider_unavailable"}
    assert "no-store" in read.headers["cache-control"]
    model_transport["probe_hook"] = None
    recovered = await client.get(url, headers=headers)
    assert recovered.status_code == 200 and recovered.json()["state"] == "ready"


async def test_a_job_that_completes_during_the_read_is_read_not_an_outage(
    client, model_transport, monkeypatch
):
    from app.services.ai_queue import process_next_ai_job
    from app.services.record_explanations import lifecycle

    ctx, uid, ref = await _setup(client)
    queued = await create_auto(client, ctx, ref)
    assert queued["state"] == "queued"
    real, raced = lifecycle.read_explanation, []

    async def worker_commits_first(*args, **kwargs):
        if not raced:
            raced.append(True)
            # The route saw "queued" and skipped the identity probe; the worker commits
            # "ready" before the read reloads the row.
            assert await process_next_ai_job(db.SessionLocal)
        return await real(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "read_explanation", worker_commits_first)
    read = await client.get(f"{endpoint(ctx)}/{queued['id']}", headers=_auth(ctx[0]))
    assert raced
    # Nothing is down, so no 503 (the web stops polling on it and shows a read error).
    assert read.status_code == 200, read.text
    assert read.json()["state"] == "ready" and read.json()["result"] is not None


class StalledRedis:
    """Redis that took the connection and went silent (half-open or black-holed): the
    rate limiter's round trips never answer. The post-commit wake/publish are not the
    point here, so they return."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def incr(self, key: str) -> int:
        self.asked.append(key)
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def expire(self, key: str, ttl: int, *, nx: bool = False) -> bool:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def enqueue_job(self, *args, **kwargs) -> None:
        return None

    async def publish(self, *args, **kwargs) -> int:
        return 0


async def test_a_stalled_redis_does_not_hold_the_explanation_request_under_the_family_lock(
    client, model_transport
):
    from app.deps import get_redis
    from app.main import app

    ctx, uid, ref = await _setup(client)
    redis = StalledRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        # The AI rate limit runs with the family crypto lock held: a stall there used to
        # hold every family write until TCP or the idle-transaction reaper gave up.
        response = await asyncio.wait_for(
            client.post(
                endpoint(ctx),
                headers=_auth(ctx[0]),
                json={"source": ref.model_dump(mode="json")},
            ),
            timeout=5,
        )
    finally:
        app.dependency_overrides.pop(get_redis, None)
    assert redis.asked, "the limiter was consulted"
    assert response.status_code == 202, response.text
    assert response.json()["state"] == "queued"
    assert await count(AiJob, ctx[1]) == 1  # committed, so the lock was released


async def test_the_rate_limiter_fails_open_on_a_stalled_redis():
    from app.services.ratelimit import rate_limit

    redis = StalledRedis()
    started = time.monotonic()
    await asyncio.wait_for(rate_limit(redis, "k", limit=1, window_seconds=60), timeout=5)
    assert redis.asked and time.monotonic() - started < 3


class SilentAfterCommitRedis(StalledRedis):
    """Answers the rate limiter, then goes silent for the post-commit wake and publish."""

    async def incr(self, key: str) -> int:
        self.asked.append(key)
        return 1

    async def expire(self, key: str, ttl: int, *, nx: bool = False) -> bool:
        return True

    async def enqueue_job(self, *args, **kwargs) -> None:
        self.asked.append("enqueue_job")
        await asyncio.Event().wait()

    async def publish(self, *args, **kwargs) -> int:
        self.asked.append("publish")
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def test_a_redis_that_goes_silent_after_the_commit_does_not_hold_the_write_response(
    client, model_transport
):
    from app.deps import get_redis
    from app.main import app

    ctx, uid, ref, id = await generated(client)
    base, headers = endpoint(ctx), _auth(ctx[0])
    redis = SilentAfterCommitRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        # Each write has committed before these calls; the answer must not wait on them.
        put = await asyncio.wait_for(
            client.put(f"{base}/{id}/saved-questions", headers=headers, json={"indices": [1]}),
            timeout=5,
        )
        created = await asyncio.wait_for(
            client.post(
                base,
                headers=headers,
                json={"source": ref.model_dump(mode="json"), "refresh": True},
            ),
            timeout=5,
        )
        deleted = await asyncio.wait_for(client.delete(f"{base}/{id}", headers=headers), timeout=5)
    finally:
        app.dependency_overrides.pop(get_redis, None)
    assert {"enqueue_job", "publish"} <= set(redis.asked)
    assert put.status_code == 200, put.text
    assert created.status_code == 202 and created.json()["state"] == "queued"
    assert deleted.status_code == 204


async def test_saved_questions_page_is_not_emptied_by_an_unreachable_sidecar(
    client, model_transport
):
    ctx, uid, ref, id = await generated(client)
    url, headers = f"/families/{ctx[1]}/record-explanations", _auth(ctx[0])
    saved = await client.put(f"{url}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    assert saved.status_code == 200, saved.text
    params = {"member_id": ctx[2]}
    sidecar_unreachable(model_transport)
    page = await client.get(f"{url}/saved-questions", headers=headers, params=params)
    # An empty page would read as "no saved questions"; this is "couldn't check".
    assert page.status_code == 503, page.text
    assert page.json() == {"detail": "provider_unavailable"}
    model_transport["probe_hook"] = None
    page = await client.get(f"{url}/saved-questions", headers=headers, params=params)
    assert [item["id"] for item in page.json()["items"]] == [str(id)]


async def test_saving_a_question_while_the_sidecar_is_unreachable_is_unavailable_not_invalid(
    client, model_transport
):
    ctx, uid, ref, id = await generated(client)
    url, headers = f"/families/{ctx[1]}/record-explanations/{id}/saved-questions", _auth(ctx[0])
    sidecar_unreachable(model_transport)
    blocked = await client.put(url, headers=headers, json={"indices": [1]})
    # 422 invalid_selection would say the request was wrong; nothing about it was.
    assert blocked.status_code == 503, blocked.text
    assert blocked.json() == {"detail": "provider_unavailable"}
    model_transport["probe_hook"] = None
    saved = await client.put(url, headers=headers, json={"indices": [1]})
    assert saved.status_code == 200 and saved.json()["result"]["saved_question_indices"] == [1]


async def test_an_outage_that_exhausts_the_job_does_not_pin_the_selection_to_a_failure(
    client, model_transport
):
    from app.services.ai_queue import MAX_ATTEMPTS, process_next_ai_job

    ctx, uid, ref = await _setup(client)
    first = await create_auto(client, ctx, ref)
    assert first["state"] == "queued"
    sidecar_unreachable(model_transport)
    for attempt in range(MAX_ATTEMPTS):
        # The drain survives every attempt (no crash loop) and the job's budget is finite.
        assert await process_next_ai_job(
            db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=attempt)
        )
    assert model_transport["calls"] == []
    async with db.SessionLocal() as session:
        job = await session.scalar(select(AiJob).where(AiJob.family_id == UUID(ctx[1])))
        assert job.status == "failed" and job.attempts == MAX_ATTEMPTS
        row = await session.get(RecordExplanation, UUID(first["id"]))
        assert row.state == "failed" and row.inference_attempts == 0
    model_transport["probe_hook"] = None
    # No inference was ever dispatched, so there is no attempt budget to retain: asking
    # again once the sidecar is back must not return the outage's failure forever.
    again = await create_auto(client, ctx, ref)
    assert again["id"] != first["id"] and again["state"] == "queued"
    await process_next_ai_job(
        db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=MAX_ATTEMPTS)
    )
    assert (await read_out(client, ctx, again["id"]))["state"] == "ready"


async def test_a_database_blip_mid_job_is_retried_not_a_crash_or_a_verdict(
    client, model_transport, monkeypatch
):
    from sqlalchemy.exc import OperationalError

    from app.services.ai_queue import process_next_ai_job
    from app.services.record_explanations import lifecycle

    ctx, uid, ref = await _setup(client)
    first = await create_auto(client, ctx, ref)

    async def database_down(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, ConnectionRefusedError("database down"))

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "resolve_operation_context", database_down)
        assert await process_next_ai_job(db.SessionLocal)  # the drain survives the job
    async with db.SessionLocal() as session:
        job = await session.scalar(select(AiJob).where(AiJob.family_id == UUID(ctx[1])))
        assert job.status == "queued" and job.attempts == 1  # scheduled with backoff
    assert (await read_out(client, ctx, first["id"]))["state"] == "queued"
    await process_next_ai_job(db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=1))
    assert (await read_out(client, ctx, first["id"]))["state"] == "ready"


async def test_a_retried_create_returns_the_same_artifact_without_a_second_job(
    client, model_transport
):
    from app.services.ai_queue import process_next_ai_job

    ctx, uid, ref = await _setup(client)
    first = await create_auto(client, ctx, ref)
    # The response was lost while the job was still queued.
    assert await create_auto(client, ctx, ref) == first
    await process_next_ai_job(db.SessionLocal)
    # ... or after the job had already finished.
    done = await create_auto(client, ctx, ref)
    assert done["id"] == first["id"] and done["state"] == "ready"
    basic = await create_auto(client, ctx, ref, mode="basic")
    assert await create_auto(client, ctx, ref, mode="basic") == basic
    assert await count(RecordExplanation, ctx[1]) == 2
    assert await count(AiJob, ctx[1]) == 1
    assert len(model_transport["calls"]) == 1


async def test_a_retried_saved_questions_update_leaves_one_selection(client, model_transport):
    ctx, uid, ref, id = await generated(client)
    base, headers = f"/families/{ctx[1]}/record-explanations", _auth(ctx[0])
    first = await client.put(f"{base}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    retry = await client.put(f"{base}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    assert first.status_code == retry.status_code == 200, retry.text
    assert retry.json() == first.json()
    assert await count(RecordExplanation, ctx[1]) == 1
    page = await client.get(
        f"{base}/saved-questions", headers=headers, params={"member_id": ctx[2]}
    )
    assert [(i["id"], i["result"]["saved_question_indices"]) for i in page.json()["items"]] == [
        (str(id), [1])
    ]


async def test_reads_never_wait_for_a_provider_that_is_slow_to_prepare(client, model_transport):
    ctx, uid, ref, id = await generated(client)
    base, headers = endpoint(ctx), _auth(ctx[0])
    probes = []

    async def slow_provider() -> None:
        probes.append(True)
        await asyncio.sleep(15)

    model_transport["capability_hook"] = slow_provider
    started = time.monotonic()
    saved = await client.put(f"{base}/{id}/saved-questions", headers=headers, json={"indices": [1]})
    assert saved.status_code == 200, saved.text
    read = await client.get(f"{base}/{id}", headers=headers)
    assert read.status_code == 200 and read.json()["state"] == "ready"
    preview = await client.get(f"{base}/sources/record/{ref.id}", headers=headers)
    assert preview.status_code == 200 and preview.json()["latest_result_id"] == str(id)
    cache = await client.get(f"{base}/cache-status", headers=headers, params={"ids": str(id)})
    assert cache.status_code == 200 and cache.json() == [{"id": str(id), "status": "usable"}]
    page = await client.get(f"{base}/saved-questions", headers=headers)
    assert page.status_code == 200 and [i["id"] for i in page.json()["items"]] == [str(id)]
    assert probes == [] and time.monotonic() - started < 10


async def test_a_read_waits_for_a_busy_ai_service_to_name_its_configuration(
    client, model_transport
):
    ctx, ref, id = await ready_explanation(client)

    async def busy() -> None:
        await asyncio.sleep(3)

    model_transport["probe_hook"] = busy
    read = await client.get(f"{endpoint(ctx)}/{id}", headers=_auth(ctx[0]))
    assert read.status_code == 200 and read.json()["state"] == "ready"


async def test_the_probe_outlasts_the_ai_services_own_limit_on_its_provider(monkeypatch):
    from app.services.record_explanations import generation

    async def resolve(*args) -> object:
        return object()

    async def gave_up_on_the_provider(*args, timeout, **kwargs):
        # The AI service gives its provider 10 s, then says "unavailable" and names the
        # configuration, which finds the explanation already saved. Stopping at 10 s lost it.
        assert timeout > 10
        return {"configuration_id": "a" * 64, "available": False, "reason": "provider_unavailable"}

    monkeypatch.setattr(generation, "resolve_destination", resolve)
    monkeypatch.setattr(generation, "post_json", gave_up_on_the_provider)
    context = await generation.resolve_generation_context({})
    assert context.configuration_id == "a" * 64 and context.available is False


async def test_create_and_capability_still_run_the_full_probe(client, model_transport):
    ctx, uid, ref = await _setup(client)
    probes = []

    async def probed() -> None:
        probes.append(True)

    model_transport["capability_hook"] = probed
    assert (await create_auto(client, ctx, ref))["state"] == "queued"
    assert len(probes) == 1
    capability = await client.get(f"{endpoint(ctx)}/capability", headers=_auth(ctx[0]))
    assert capability.status_code == 200 and capability.json()["available"] is True
    assert len(probes) == 2
