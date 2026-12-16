"""Committed feature outcomes, never PHI or rolled-back work."""

from uuid import UUID

import pytest

import app.db as db
from app.deps import CurrentUser
from app.models.user import User
from app.observability.metrics import METRICS
from app.schemas.record_explanations import ExplanationCreate
from app.security.principal import Principal
from app.services.record_explanations.lifecycle import invalidate_source, request_explanation
from tests.test_record_explanation_lifecycle import _setup
from tests.test_record_explanations_api import endpoint
from tests.test_scaling_backup import _auth


def key(event, kind="record", reason=None):
    return (
        f"record_explanations.{event}|source_kind={kind}"
        + (f"|reason={reason}" if reason else "")
        + "|version=v1"
    )


@pytest.fixture(autouse=True)
def isolated_metrics(monkeypatch):
    monkeypatch.setattr(METRICS, "counters", {})
    monkeypatch.setattr(METRICS, "hists", {})


async def test_basic_post_and_replay_count_committed_outcomes_not_gets(client):
    ctx, _, ref = await _setup(client)
    url, headers = endpoint(ctx), _auth(ctx[0])
    payload = {"source": ref.model_dump(mode="json"), "mode": "basic"}
    first = await client.post(url, headers=headers, json=payload)
    assert first.status_code == 200
    again = await client.post(url, headers=headers, json=payload)
    assert again.json()["id"] == first.json()["id"]
    await client.get(f"{url}/{first.json()['id']}", headers=headers)
    assert METRICS.counters.get(key("requested")) == 2
    assert METRICS.counters.get(key("cache_hit")) == 1
    assert METRICS.counters.get(key("basic")) == 1
    assert not any(name.startswith("record_explanations.") for name in METRICS.hists)


async def test_outer_rollback_discards_basic_and_invalidation_metrics(client):
    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        current = CurrentUser(user, Principal.user(str(uid)))
        req = ExplanationCreate(source=ref, mode="basic")
        await request_explanation(session, UUID(ctx[1]), req, current)
        await session.rollback()
        assert not any(name.startswith("record_explanations.") for name in METRICS.counters)
        await session.refresh(user)
        await request_explanation(session, UUID(ctx[1]), req, current)
        await session.commit()
        await invalidate_source(session, UUID(ctx[1]), ref)
        await session.rollback()
        assert key("stale", reason="source_changed") not in METRICS.counters
        await invalidate_source(session, UUID(ctx[1]), ref)
        await session.commit()
        assert METRICS.counters.get(key("stale", reason="source_changed")) == 1


@pytest.mark.parametrize("inner", ["commit", "rollback", "close_reuse"])
async def test_root_aggregate_survives_savepoint_but_not_session_close(client, inner):
    from sqlalchemy import text

    from app.schemas.record_explanations import SourceKind
    from app.services.record_explanations.metrics import Outcome, stage

    async with db.SessionLocal() as session:
        await session.execute(text("select 1"))
        stage(session, Outcome.requested, SourceKind.record)
        if inner == "close_reuse":
            await session.close()
            await session.execute(text("select 1"))
            await session.commit()
            assert key("requested") not in METRICS.counters
        else:
            nested = await session.begin_nested()
            stage(session, Outcome.basic, SourceKind.document)  # Future nested callers are omitted.
            if inner == "commit":
                await nested.commit()
            else:
                await nested.rollback()
            assert key("requested") not in METRICS.counters
            await session.commit()
            assert METRICS.counters.get(key("requested")) == 1
            assert key("basic", "document") not in METRICS.counters


# Reuse the real source-free sidecar transport fixture; queue/crypto/transactions stay real.
from tests.test_record_explanations_api import create_auto, read_out  # noqa: E402
from tests.test_record_explanations_api import model_transport as model_transport  # noqa: E402


async def test_worker_ready_counts_one_reservation_and_actual_inference(client, model_transport):
    from app.services.ai_queue import process_next_ai_job

    ctx, _, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    await create_auto(client, ctx, ref)  # Active deduplication is not a result cache hit.
    assert await process_next_ai_job(db.SessionLocal)
    assert (await read_out(client, ctx, out["id"]))["state"] == "ready"
    assert METRICS.counters.get(key("requested")) == 2
    assert key("cache_hit") not in METRICS.counters
    assert METRICS.counters.get(key("ready")) == 1
    assert METRICS.hists[key("queue_ms")].count == 1
    assert METRICS.hists[key("inference_ms")].count == 1


async def test_two_attempts_one_queue_sample_one_failure_and_replay(client, model_transport):
    from datetime import UTC, datetime, timedelta

    from app.services.ai_queue import process_next_ai_job

    ctx, _, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)
    model_transport["error"] = RuntimeError("SENSITIVE_SENTINEL")
    for i in range(4):
        await process_next_ai_job(db.SessionLocal, now=datetime.now(UTC) + timedelta(hours=i))
    assert (await read_out(client, ctx, out["id"]))["state"] == "failed"
    await create_auto(client, ctx, ref)
    assert METRICS.hists[key("queue_ms")].count == 1
    assert METRICS.hists[key("inference_ms")].count == 2
    assert METRICS.counters.get(key("failed", reason="provider_unavailable")) == 1
    assert key("cache_hit") not in METRICS.counters
    feature_names = [
        name
        for name in [*METRICS.counters, *METRICS.hists]
        if name.startswith("record_explanations.")
    ]
    assert all(
        "SENSITIVE_SENTINEL" not in name and str(ref.id) not in name and ctx[2] not in name
        for name in feature_names
    )


@pytest.mark.parametrize("during_inference", [False, True])
async def test_obsolete_source_counts_stale_without_ready(
    client, model_transport, during_inference
):
    from app.models.record import MedicalRecord
    from app.services.ai_queue import process_next_ai_job

    ctx, _, ref = await _setup(client)
    out = await create_auto(client, ctx, ref)

    async def change():
        async with db.SessionLocal() as session:
            (await session.get(MedicalRecord, ref.id)).occurred_on_approximate = False
            await session.commit()

    if during_inference:
        model_transport["hook"] = change
    else:
        await change()
    await process_next_ai_job(db.SessionLocal)
    assert (await read_out(client, ctx, out["id"]))["state"] == "stale"
    assert METRICS.counters.get(key("stale", reason="source_changed")) == 1
    assert key("ready") not in METRICS.counters
    assert (key("inference_ms") in METRICS.hists) is during_inference
    assert (key("queue_ms") in METRICS.hists) is during_inference


async def test_related_invalidation_counts_primary_kind_only_for_live_rows(client):
    from sqlalchemy import select

    from app.models.record_explanation import RecordExplanation
    from app.schemas.record_explanations import SourceRef
    from tests.test_record_explanation_lifecycle import _persist
    from tests.test_record_explanation_sources import _create

    ctx, uid, primary = await _setup(client, kind="lab_panel")
    related = SourceRef(kind="record", id=(await _create(client, ctx[:3]))["id"])
    async with db.SessionLocal() as session:
        for state in ["queued", "working", "ready", "basic", "failed", "stale", "historical"]:
            await _persist(session, ctx, uid, primary, related=[related], state=state)
        await invalidate_source(session, UUID(ctx[1]), related)
        await session.commit()
        assert list((await session.scalars(select(RecordExplanation))).all()) == []
    assert METRICS.counters.get(key("stale", "lab_panel", "source_changed")) == 4
    assert key("stale", "record", "source_changed") not in METRICS.counters


async def test_exhausted_queue_failure_fence_counts_only_first_transition(client):
    from app.services.ai_queue import _fail_explanation
    from tests.test_record_explanation_lifecycle import _persist

    ctx, uid, ref = await _setup(client)
    async with db.SessionLocal() as session:
        row, _, _ = await _persist(session, ctx, uid, ref, state="working")
        for _ in range(2):
            await _fail_explanation(
                session, UUID(ctx[1]), {"explanation_id": str(row.id)}, "provider_unavailable"
            )
            await session.commit()
    assert METRICS.counters.get(key("failed", reason="provider_unavailable")) == 1
