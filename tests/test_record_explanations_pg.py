"""Actual PostgreSQL locks and independent transactions, never SQLite race claims."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

import app.db as db
from app.models.ai_job import AiJob
from app.models.family import FamilyMember, Membership
from app.models.feature_flag import FeatureFlag
from app.models.record import MedicalRecord
from app.models.record_explanation import RecordExplanation
from app.models.user import User
from app.schemas.record_explanations import SourceRef
from app.services.ai_queue import AiJobClaim, claim_next_ai_job, run_ai_job
from tests.lock_bounds import bounded_lock_sessions
from tests.test_record_explanation_sources import _create
from tests.test_record_explanations_api import create_auto, endpoint, read_out
from tests.test_record_explanations_api import model_transport as model_transport
from tests.test_scaling_backup import _auth, _ctx

pytestmark = pytest.mark.pg


@pytest_asyncio.fixture
async def pg_case(pg_client):
    ctx = await _ctx(pg_client, f"explain-pg-{uuid4()}@example.com")
    uid = UUID((await pg_client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    record = await _create(pg_client, ctx[:3])
    async with db.SessionLocal() as session:
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "record_explanations")
        )
        assert flag is not None  # Migration seeds disabled, never rely on absent-row defaults.
        flag.default_enabled, flag.rules = True, {}
        await session.commit()
    yield pg_client, ctx, uid, SourceRef(kind="record", id=record["id"])
    async with db.SessionLocal() as session:
        await session.execute(delete(AiJob).where(AiJob.family_id == UUID(ctx[1])))
        await session.commit()


async def claim_for(id):
    async with db.SessionLocal() as session:
        job = await session.scalar(
            select(AiJob).where(AiJob.payload["explanation_id"].as_string() == id).with_for_update()
        )
        job.status = "running"
        job.attempts += 1
        job.started_at = datetime.now(UTC)
        claim = AiJobClaim(job.id, job.attempts)
        await session.commit()
        return claim


async def execute(id, claim):
    async with db.SessionLocal() as session:
        return await run_ai_job(session, "explain_record", {"explanation_id": id}, claim=claim)


async def test_pg_simultaneous_requests_and_cap_have_one_job_per_selection(
    pg_case, model_transport
):
    client, ctx, uid, ref = pg_case
    responses = await asyncio.gather(
        *(create_auto(client, ctx, ref, refresh=True) for _ in range(4))
    )
    assert len({out["id"] for out in responses}) == 1
    others = [await _create(client, ctx[:3]) for _ in range(3)]
    results = await asyncio.gather(
        *(
            client.post(
                endpoint(ctx),
                headers=_auth(ctx[0]),
                json={"source": {"kind": "record", "id": row["id"]}},
            )
            for row in others
        )
    )
    assert sorted(r.status_code for r in results) == [202, 429, 429]
    async with db.SessionLocal() as session:
        jobs = list(
            (await session.scalars(select(AiJob).where(AiJob.family_id == UUID(ctx[1])))).all()
        )
        assert len(jobs) == 2
        # Exercise actual SKIP LOCKED claims from independent sessions.
        async with db.SessionLocal() as other:
            first, second = await asyncio.gather(
                claim_next_ai_job(session), claim_next_ai_job(other)
            )
            assert first.id != second.id
            await other.rollback()
        await session.rollback()


async def test_pg_primitive_invalidation_waits_for_owned_family_mutex(pg_case):
    from app.security.locks import acquire_family_crypto_lock
    from app.services.record_explanations.lifecycle import invalidate_source

    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref, mode="basic")
    async with db.SessionLocal() as holder:
        assert await acquire_family_crypto_lock(holder, UUID(ctx[1]), blocking=True)

        async def purge():
            async with db.SessionLocal() as session:
                await invalidate_source(session, UUID(ctx[1]), ref)
                await session.commit()

        task = asyncio.create_task(purge())
        try:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), 0.1)
            assert not task.done()
        finally:
            await holder.commit()
        await asyncio.wait_for(task, 3)
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, UUID(out["id"])) is None


@pytest.mark.parametrize(
    "mutation",
    [
        "edit",
        "private",
        "delete",
        "member_delete",
        "membership",
        "inactive",
        "flag",
        "identity",
        "settings",
        "lab_children",
        "span",
    ],
)
async def test_pg_changes_during_inference_never_save_old_content(
    pg_case, model_transport, mutation
):
    from app.models.lab import LabResult
    from app.models.supplement import Supplement

    client, ctx, uid, ref = pg_case
    if mutation in {"lab_children", "span"}:
        kind = "lab_panel" if mutation == "lab_children" else "supplement"
        created = await _create(client, ctx[:3], kind)
        ref = SourceRef(kind=kind, id=created["id"])
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause():
        entered.set()
        await release.wait()

    model_transport["hook"] = pause
    task = asyncio.create_task(execute(out["id"], claim))
    await asyncio.wait_for(entered.wait(), 5)
    try:
        async with db.SessionLocal() as session:
            # Acquiring this while inference is paused proves no family mutex spans HTTP.
            from app.security.locks import acquire_family_crypto_lock

            assert await acquire_family_crypto_lock(session, UUID(ctx[1]))
            if mutation == "edit":
                (await session.get(MedicalRecord, ref.id)).occurred_on_approximate = False
            elif mutation == "private":
                pass  # Canonical API runs after releasing our demonstration lock below.
            elif mutation == "delete":
                from app.services.records import delete_record

                await delete_record(session, await session.get(MedicalRecord, ref.id))
            elif mutation == "member_delete":
                await session.delete(await session.get(FamilyMember, UUID(ctx[2])))
            elif mutation == "membership":
                await session.delete(
                    await session.scalar(select(Membership).where(Membership.user_id == uid))
                )
            elif mutation == "inactive":
                (await session.get(User, uid)).is_active = False
            elif mutation == "flag":
                (
                    await session.scalar(
                        select(FeatureFlag).where(FeatureFlag.key == "record_explanations")
                    )
                ).default_enabled = False
            elif mutation == "identity":
                model_transport["identity"] = "b" * 64
            elif mutation == "settings":
                from app.services.instance_settings import set_setting

                await set_setting(session, "ai_chat", {"model": f"changed-{uuid4()}"})
            elif mutation == "lab_children":
                # Parent scalars untouched, but child revision is part of accepted evidence.
                child = await session.scalar(select(LabResult).where(LabResult.panel_id == ref.id))
                child.analyte = "changed-child"
            elif mutation == "span":
                from datetime import date

                from app.services.supplement import open_span

                await open_span(session, await session.get(Supplement, ref.id), date(2026, 9, 21))
            await session.commit()
        if mutation == "private":
            response = await client.patch(
                f"/families/{ctx[1]}/records/{ref.id}",
                headers=_auth(ctx[0]),
                json={"exclude_from_processing": True},
            )
            assert response.status_code == 200
    finally:
        release.set()
    await asyncio.wait_for(task, 5)
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        if mutation in {"private", "delete", "member_delete"}:
            assert row is None
        else:
            await session.refresh(row, ["payload_ciphertext"])
            assert row.state == "stale" and row.payload_ciphertext is None
            assert row.inference_attempts == 1
    assert len(model_transport["calls"]) == 1


@pytest_asyncio.fixture
async def lock_bounded_db(pg_case, monkeypatch):
    """Sessions that bound lock waits as the app's engine does; yields the unbounded factory.

    The worker's guard retries on SQLSTATE 55P03; without a lock_timeout a blocking lock the
    test's writer holds would be waited on forever instead.
    """
    original = db.SessionLocal
    async with bounded_lock_sessions(1000) as factory:
        monkeypatch.setattr(db, "SessionLocal", factory)
        yield original


@pytest.mark.parametrize("guarded", ["membership", "member", "user", "flag", "source"])
async def test_pg_nowait_final_guard_retries_whole_transaction_then_observes_revocation(
    pg_case, lock_bounded_db, model_transport, monkeypatch, guarded
):
    from app.services.record_explanations import worker

    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])
    entered, release, collision = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def pause():
        entered.set()
        await release.wait()

    model_transport["hook"] = pause
    task = asyncio.create_task(execute(out["id"], claim))
    await asyncio.wait_for(entered.wait(), 5)
    real_collision = worker.lock_collision

    def saw_collision(exc):
        answer = real_collision(exc)
        if answer:
            collision.set()
        return answer

    monkeypatch.setattr(worker, "lock_collision", saw_collision)
    async with lock_bounded_db() as writer:
        model, stmt = {
            "membership": (Membership, select(Membership).where(Membership.user_id == uid)),
            "member": (FamilyMember, select(FamilyMember).where(FamilyMember.id == UUID(ctx[2]))),
            "user": (User, select(User).where(User.id == uid)),
            "flag": (
                FeatureFlag,
                select(FeatureFlag).where(FeatureFlag.key == "record_explanations"),
            ),
            "source": (MedicalRecord, select(MedicalRecord).where(MedicalRecord.id == ref.id)),
        }[guarded]
        row = await writer.scalar(stmt.with_for_update())
        if guarded in {"membership", "member"}:
            await writer.delete(row)
        elif guarded == "user":
            row.is_active = False
        elif guarded == "flag":
            row.default_enabled = False
        else:
            row.exclude_from_processing = True
        # No flush yet: deletion cascades could wait on artifact; lock itself suffices.
        release.set()
        await asyncio.wait_for(collision.wait(), 5)
        await writer.commit()
    await asyncio.wait_for(task, 5)
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        if guarded == "member":
            assert row is None
        else:
            await session.refresh(row, ["payload_ciphertext"])
            assert row.state == "stale" and row.payload_ciphertext is None
    assert len(model_transport["calls"]) == 1


async def test_pg_stale_claim_and_generation_token_cannot_save(pg_case, model_transport):
    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause():
        entered.set()
        await release.wait()

    model_transport["hook"] = pause
    task = asyncio.create_task(execute(out["id"], claim))
    await asyncio.wait_for(entered.wait(), 5)
    async with db.SessionLocal() as session:
        job = await session.get(AiJob, claim.job_id)
        job.status = "queued"  # Sweep revokes the claim before incrementing the next one.
        await session.commit()
    release.set()
    await task
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        await session.refresh(row, ["payload_ciphertext"])
        assert row.payload_ciphertext is None and row.inference_attempts == 1
    # Next claim is valid but an in-flight generation-token change also fences it.
    claim = await claim_for(out["id"])
    entered.clear()
    release.clear()
    task = asyncio.create_task(execute(out["id"], claim))
    await asyncio.wait_for(entered.wait(), 5)
    async with db.SessionLocal() as session:
        (await session.get(RecordExplanation, UUID(out["id"]))).generation_token = uuid4()
        await session.commit()
    release.set()
    await task
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        await session.refresh(row, ["payload_ciphertext"])
        assert row.payload_ciphertext is None and row.inference_attempts == 2


async def test_pg_crash_reservation_and_exhausted_sweep_are_terminal(pg_case, model_transport):
    from app.services.ai_queue import MAX_ATTEMPTS, requeue_stale_ai_jobs

    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])

    async def crash():
        raise asyncio.CancelledError()

    model_transport["hook"] = crash
    with pytest.raises(asyncio.CancelledError):
        await execute(out["id"], claim)
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        assert row.inference_attempts == 1 and row.state == "working"
        job = await session.get(AiJob, claim.job_id)
        job.attempts = MAX_ATTEMPTS
        job.started_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await requeue_stale_ai_jobs(session) >= 1
        await session.commit()
    async with db.SessionLocal() as session:
        row = await session.get(RecordExplanation, UUID(out["id"]))
        assert row.state == "failed" and row.inference_attempts == 1


async def test_pg_save_guard_wins_then_later_revocation_blocks_reads(
    pg_case, model_transport, monkeypatch
):
    from app.services.record_explanations import lifecycle

    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])
    guarded, release = asyncio.Event(), asyncio.Event()
    original = lifecycle.store_result

    async def paused(*args):
        await original(*args)
        guarded.set()
        await release.wait()

    monkeypatch.setattr(lifecycle, "store_result", paused)
    task = asyncio.create_task(execute(out["id"], claim))
    await asyncio.wait_for(guarded.wait(), 5)

    async def revoke():
        async with db.SessionLocal() as session:
            row = await session.scalar(select(Membership).where(Membership.user_id == uid))
            await session.delete(row)
            await session.commit()

    writer = asyncio.create_task(revoke())
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(writer), 0.1)
    finally:
        release.set()
    await asyncio.wait_for(task, 5)
    await asyncio.wait_for(writer, 5)
    async with db.SessionLocal() as session:
        assert (await session.get(RecordExplanation, UUID(out["id"]))).state == "ready"
    assert (
        await client.get(f"{endpoint(ctx)}/{out['id']}", headers=_auth(ctx[0]))
    ).status_code == 403


async def test_pg_rotation_during_inference_has_closed_cipher_and_no_transaction(
    pg_case, model_transport, monkeypatch
):
    from contextlib import asynccontextmanager

    from app.security.principal import Principal
    from app.services.record_explanations import generation, lifecycle, record_source
    from tests.key_change_helpers import change_family_keys

    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])
    original = lifecycle.open_family_cipher
    ciphers = []

    @asynccontextmanager
    async def observed(*args, **kwargs):
        async with original(*args, **kwargs) as cipher:
            ciphers.append(cipher)
            yield cipher

    monkeypatch.setattr(lifecycle, "open_family_cipher", observed)
    monkeypatch.setattr(record_source, "open_family_cipher", observed)
    transport = generation.post_json
    async with db.SessionLocal() as worker_session:

        async def checked_post(*args, **kwargs):
            assert not worker_session.in_transaction()
            assert all(not any(cipher._dek) for cipher in ciphers)
            return await transport(*args, **kwargs)

        monkeypatch.setattr(generation, "post_json", checked_post)

        async def rotate():
            async with db.SessionLocal() as session:
                await change_family_keys(
                    session, UUID(ctx[1]), Principal.worker("synthetic rotation")
                )
                await session.commit()

        model_transport["hook"] = rotate
        await run_ai_job(
            worker_session, "explain_record", {"explanation_id": out["id"]}, claim=claim
        )
    assert (await read_out(client, ctx, out["id"]))["state"] == "ready"
    assert len(model_transport["calls"]) == 1
    # Crash after the saved result, before queue DONE, never starts inference again.
    replay = await claim_for(out["id"])
    await execute(out["id"], replay)
    assert len(model_transport["calls"]) == 1


async def test_pg_placeholder_moveout_purge_removes_derivatives(pg_case, model_transport):
    from app.services.erasure.sweep import sweep_person

    client, ctx, uid, ref = pg_case
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])

    async def purge():
        async with db.SessionLocal() as session:
            counts = await sweep_person(session, UUID(ctx[1]), UUID(ctx[2]), stays="placeholder")
            assert counts["record_explanations"] == 1
            await session.commit()

    model_transport["hook"] = purge
    await execute(out["id"], claim)
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, UUID(out["id"])) is None
        assert await session.get(FamilyMember, UUID(ctx[2])) is not None
    assert (
        await client.get(f"{endpoint(ctx)}/{out['id']}", headers=_auth(ctx[0]))
    ).status_code == 404


@pytest.mark.parametrize("kind", ["lab_panel", "supplement"])
async def test_pg_child_writers_share_final_save_mutex(pg_case, model_transport, monkeypatch, kind):
    from app.security.principal import Principal
    from app.services.record_explanations import lifecycle

    client, ctx, uid, _ = pg_case
    created = await _create(client, ctx[:3], kind)
    ref = SourceRef(kind=kind, id=created["id"])
    out = await create_auto(client, ctx, ref)
    claim = await claim_for(out["id"])
    guarded, release = asyncio.Event(), asyncio.Event()
    original = lifecycle.store_result

    async def paused(*args):
        await original(*args)
        guarded.set()
        await release.wait()

    monkeypatch.setattr(lifecycle, "store_result", paused)
    task = asyncio.create_task(execute(out["id"], claim))
    await asyncio.wait_for(guarded.wait(), 5)

    async def write_child():
        async with db.SessionLocal() as session:
            if kind == "lab_panel":
                from app.models.lab import LabPanel
                from app.services.lab import update_panel

                await update_panel(
                    session,
                    await session.get(LabPanel, ref.id),
                    principal=Principal.worker("synthetic"),
                    results=[],
                )
            else:
                from datetime import date

                from app.models.supplement import Supplement
                from app.services.supplement import open_span

                await open_span(session, await session.get(Supplement, ref.id), date(2026, 9, 21))
            await session.commit()

    writer = asyncio.create_task(write_child())
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(writer), 0.1)
    finally:
        release.set()
    await asyncio.wait_for(task, 5)
    await asyncio.wait_for(writer, 5)
    out = await read_out(client, ctx, out["id"])
    assert out["state"] == "stale" and out["result"] is None


async def test_pg_metrics_rollback_and_real_lock_retry_are_commit_scoped(pg_case, monkeypatch):
    from sqlalchemy import text

    from app.observability.metrics import METRICS
    from app.schemas.record_explanations import SourceKind
    from app.services.record_explanations import metrics, worker
    from app.services.record_explanations.lifecycle import invalidate_source

    monkeypatch.setattr(METRICS, "counters", {})
    client, ctx, _, ref = pg_case
    out = await create_auto(client, ctx, ref, mode="basic")
    stale = metrics.key(
        metrics.Outcome.stale, SourceKind.record, metrics.ExplanationReason.source_changed
    )
    async with db.SessionLocal() as session:
        await invalidate_source(session, UUID(ctx[1]), ref)
        await session.rollback()
        assert stale not in METRICS.counters
        assert await session.get(RecordExplanation, UUID(out["id"])) is not None
        await invalidate_source(session, UUID(ctx[1]), ref)
        await session.commit()
        assert METRICS.counters[stale] == 1

    # Stage an event before a real PostgreSQL NOWAIT collision: rollback must drop it.
    collision = asyncio.Event()
    attempts = 0
    real_collision = worker.lock_collision

    def saw_collision(exc):
        answer = real_collision(exc)
        if answer:
            collision.set()
        return answer

    monkeypatch.setattr(worker, "lock_collision", saw_collision)
    async with db.SessionLocal() as holder, db.SessionLocal() as retrying:
        await holder.scalar(
            select(MedicalRecord).where(MedicalRecord.id == ref.id).with_for_update()
        )

        async def operation():
            nonlocal attempts
            attempts += 1
            await retrying.execute(text("select 1"))
            metrics.stage(retrying, metrics.Outcome.ready, SourceKind.record)
            await retrying.scalar(
                select(MedicalRecord).where(MedicalRecord.id == ref.id).with_for_update(nowait=True)
            )

        task = asyncio.create_task(worker.guarded_phase(retrying, operation))
        await asyncio.wait_for(collision.wait(), 5)
        assert metrics.key(metrics.Outcome.ready, SourceKind.record) not in METRICS.counters
        await holder.rollback()
        await asyncio.wait_for(task, 5)
    assert attempts >= 2
    assert METRICS.counters[metrics.key(metrics.Outcome.ready, SourceKind.record)] == 1


async def test_pg_saved_question_update_waits_for_invalidation_and_cannot_resurrect(
    pg_case, model_transport
):
    from app.schemas.record_explanations import ExplanationStatement
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services.record_explanations.lifecycle import store_result
    from app.services.records import delete_record
    from tests.test_record_explanation_lifecycle import _persist, _read

    client, ctx, uid, ref = pg_case
    async with db.SessionLocal() as session:
        row, _, blocks = await _persist(session, ctx, uid, ref, state="ready")
        result = (await _read(session, ctx, uid, row.id)).result
        result = result.model_copy(
            update={
                "statements": [
                    ExplanationStatement(
                        section="questions", text="What should I ask?", evidence_ids=[blocks[0].id]
                    )
                ]
            }
        )
        await store_result(session, row, result, Principal.user(str(uid)))
        await session.commit()
        id = row.id
    async with db.SessionLocal() as holder:
        await acquire_family_crypto_lock(holder, UUID(ctx[1]), blocking=True)
        task = asyncio.create_task(
            client.put(
                f"{endpoint(ctx)}/{id}/saved-questions",
                headers=_auth(ctx[0]),
                json={"indices": [0]},
            )
        )
        try:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), 0.2)
            await delete_record(holder, await holder.get(MedicalRecord, ref.id))
            await holder.commit()
            response = await asyncio.wait_for(task, 3)
            assert response.status_code == 404
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    async with db.SessionLocal() as session:
        assert await session.get(RecordExplanation, id) is None


async def test_pg_create_gives_up_on_a_busy_family_inside_the_phones_deadline(
    pg_case, model_transport, monkeypatch
):
    from app.security.locks import acquire_family_crypto_lock
    from app.services.record_explanations import lifecycle

    # The 12 s capability probe comes first; phones stop waiting for a form at 20 s.
    assert 12 + lifecycle.CREATE_LOCK_WAIT_S < 20
    monkeypatch.setattr(lifecycle, "CREATE_LOCK_WAIT_S", 1)
    client, ctx, uid, ref = pg_case
    payload = {"source": ref.model_dump(mode="json")}
    async with db.SessionLocal() as holder:
        await acquire_family_crypto_lock(holder, UUID(ctx[1]), blocking=True)
        response = await asyncio.wait_for(
            client.post(endpoint(ctx), headers=_auth(ctx[0]), json=payload), 5
        )
        assert response.status_code == 409, response.text
        assert response.headers["retry-after"] == "1"
        await holder.rollback()
    assert (await create_auto(client, ctx, ref))["state"] == "queued"


async def test_pg_create_still_waits_out_a_row_lock_longer_than_its_family_wait(
    pg_case, model_transport, monkeypatch
):
    from app.services.record_explanations import lifecycle

    monkeypatch.setattr(lifecycle, "CREATE_LOCK_WAIT_S", 1)
    client, ctx, uid, ref = pg_case
    async with db.SessionLocal() as holder:
        await holder.execute(
            select(MedicalRecord.id).where(MedicalRecord.id == ref.id).with_for_update()
        )
        task = asyncio.create_task(create_auto(client, ctx, ref))
        await asyncio.sleep(2.5)
        assert not task.done()
        await holder.rollback()
    assert (await asyncio.wait_for(task, 5))["state"] == "queued"


@pytest.mark.parametrize("route", ["create", "save-questions", "delete"])
async def test_pg_a_row_locked_by_another_request_answers_busy(
    pg_case, model_transport, lock_bounded_db, route
):
    """The source guard never waits (NOWAIT), so a member being edited refuses it with 55P03.
    That used to be a 500."""
    client, ctx, uid, ref = pg_case
    base, headers = endpoint(ctx), _auth(ctx[0])
    payload = {"source": ref.model_dump(mode="json")}
    created = await create_auto(client, ctx, ref)

    async def send():
        if route == "create":
            return await client.post(base, headers=headers, json=payload)
        one = f"{base}/{created['id']}"
        if route == "save-questions":
            return await client.put(f"{one}/saved-questions", headers=headers, json={"indices": []})
        return await client.delete(one, headers=headers)

    held, row_id = (RecordExplanation, UUID(created["id"])) if route == "delete" else (User, uid)
    async with lock_bounded_db() as holder:
        await holder.execute(select(held.id).where(held.id == row_id).with_for_update())
        response = await asyncio.wait_for(send(), 10)
        await holder.rollback()
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {
        "code": "record_explanation_busy",
        "message": "This is busy. Please try again.",
    }
    assert response.headers["retry-after"] == "1"
    assert (await send()).status_code != 503  # nothing is left held or half-written
