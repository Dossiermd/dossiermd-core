"""API and worker exchange JSON only, including ARQ result records."""

from __future__ import annotations

import asyncio
import datetime
import inspect
import json
import pickle  # noqa: S403 — benign legacy payloads for rejection tests
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from arq.connections import ArqRedis
from arq.jobs import (
    DeserializationError,
    SerializationError,
    deserialize_job_raw,
    deserialize_result,
    serialize_job,
    serialize_result,
)
from arq.worker import create_worker

from app import main
from app.config import get_settings
from app.tasks import ArqDispatcher
from app.worker.main import WorkerSettings

_ID = "00000000-0000-0000-0000-000000000001"
_ARGUMENTS = {
    "reindex_family_job": ((_ID,), {}),
    "propagate_record_job": ((_ID, _ID, _ID), {}),
    "refresh_record_shares_job": ((_ID, _ID), {}),
    "parse_document_job": ((_ID,), {}),
    "scan_file_job": (("document", _ID), {}),
    "sync_one_integration": ((_ID,), {}),
    "bulk_food_import_job": (("off", "https://catalog.example/data", 10, True), {}),
    "bulk_code_import_job": (("icd10", "https://catalog.example/data", None), {}),
    "bulk_supplement_import_job": (("https://catalog.example/data", 10), {}),
    "build_export_job": ((_ID,), {}),
    "change_family_keys": ((_ID, _ID), {}),
    "demo_seed_job": ((), {"days": 7}),
}


def _registered_jobs():
    jobs = {}
    for job in [*WorkerSettings.functions, *WorkerSettings.cron_jobs]:
        fn = getattr(job, "coroutine", job)
        jobs[getattr(job, "name", fn.__name__)] = fn
    return jobs


async def test_api_pool_and_worker_share_non_pickle_codec(monkeypatch):
    # Exercise the real pool factory; only the connection probe needs Redis.
    monkeypatch.setattr(ArqRedis, "ping", AsyncMock(return_value=True))
    pool = await main.open_redis(get_settings(), conn_retries=0)
    try:
        assert pool.job_serializer is not None
        assert pool.job_deserializer is not None
        assert pool.job_serializer is WorkerSettings.job_serializer
        assert pool.job_deserializer is WorkerSettings.job_deserializer
        assert json.loads(pool.job_serializer({"f": "ai_queue_wake"})) == {"f": "ai_queue_wake"}
        worker = create_worker(WorkerSettings, handle_signals=False, redis_pool=pool)
        assert worker.job_serializer is pool.job_serializer
        assert worker.job_deserializer is pool.job_deserializer
    finally:
        await pool.aclose()


@pytest.mark.parametrize("name,fn", list(_registered_jobs().items()), ids=list(_registered_jobs()))
def test_each_job_and_cron_arguments_round_trip_as_json(name, fn):
    args, kwargs = _ARGUMENTS.get(fn.__name__, ((), {}))
    inspect.signature(fn).bind({}, *args, **kwargs)
    serializer = getattr(WorkerSettings, "job_serializer", None)
    deserializer = getattr(WorkerSettings, "job_deserializer", None)
    payload = serialize_job(name, args, kwargs, 1, 1000, serializer=serializer)
    assert json.loads(payload) == {"f": name, "a": list(args), "k": kwargs, "t": 1, "et": 1000}
    decoded_name, decoded_args, decoded_kwargs, job_try, enqueued = deserialize_job_raw(
        payload, deserializer=deserializer
    )
    assert (decoded_name, tuple(decoded_args), decoded_kwargs, job_try, enqueued) == (
        name,
        args,
        kwargs,
        1,
        1000,
    )


@pytest.mark.parametrize("value", [uuid.UUID(_ID), datetime.date(2026, 10, 12), b"bytes", object()])
def test_non_json_job_arguments_are_refused(value):
    with pytest.raises(SerializationError):
        serialize_job(
            "parse_document_job",
            (value,),
            {},
            1,
            1000,
            serializer=getattr(WorkerSettings, "job_serializer", None),
        )


@pytest.mark.parametrize(
    "result",
    [None, 3, "parsed", {"status": "seeded", "family_ids": [_ID], "counts": {"records": 2}}],
)
def test_successful_job_results_round_trip_without_arq_fallback(result):
    payload = serialize_result(
        "parse_document_job",
        (_ID,),
        {},
        1,
        1000,
        True,
        result,
        1100,
        1200,
        "test",
        "arq:queue",
        "job",
        serializer=getattr(WorkerSettings, "job_serializer", None),
    )
    assert json.loads(payload)["r"] == result
    decoded = deserialize_result(
        payload, deserializer=getattr(WorkerSettings, "job_deserializer", None)
    )
    assert decoded.success and decoded.result == result


@pytest.mark.parametrize(
    "error", [RuntimeError("private detail"), asyncio.CancelledError("private detail")]
)
def test_failed_job_results_store_only_error_class(error):
    payload = serialize_result(
        "parse_document_job",
        (_ID,),
        {},
        1,
        1000,
        False,
        error,
        1100,
        1200,
        "test",
        "arq:queue",
        "job",
        serializer=getattr(WorkerSettings, "job_serializer", None),
    )
    assert json.loads(payload)["r"] == {"error": type(error).__name__}
    assert b"private detail" not in payload
    decoded = deserialize_result(
        payload, deserializer=getattr(WorkerSettings, "job_deserializer", None)
    )
    assert not decoded.success


async def test_worker_refuses_pickled_job_without_unpickling(monkeypatch):
    payload = pickle.dumps({"f": "ai_queue_wake", "a": (), "k": {}, "t": 1, "et": 1000})
    loads = Mock(side_effect=AssertionError("pickle must never be read"))
    monkeypatch.setattr(pickle, "loads", loads)
    pipe = SimpleNamespace(
        get=Mock(), incr=Mock(), expire=Mock(), execute=AsyncMock(return_value=[payload, 1, True])
    )

    class Pipeline:
        async def __aenter__(self):
            return pipe

        async def __aexit__(self, *args):
            pass

    worker = create_worker(
        WorkerSettings,
        handle_signals=False,
        redis_pool=SimpleNamespace(pipeline=lambda **kwargs: Pipeline()),
    )
    finish = AsyncMock()
    monkeypatch.setattr(worker, "finish_failed_job", finish)
    await worker.run_job("legacy-job", 1000)
    assert worker.jobs_failed == 1 and worker.jobs_complete == 0
    loads.assert_not_called()
    finish.assert_awaited_once()
    result_payload = finish.call_args.args[1]
    assert json.loads(result_payload)["r"] == {"error": "DeserializationError"}
    with pytest.raises(DeserializationError):
        deserialize_job_raw(payload, deserializer=worker.job_deserializer)


async def test_dispatcher_uuid_arguments_round_trip_at_enqueue(db_session):
    from app.services.malware import NoopScanner
    from app.tasks import commit_and_run_followups

    queued = []

    async def enqueue(name, *args, **kwargs):
        # ARQ's scheduling options are consumed before the job serializer is called.
        job_kwargs = {k: v for k, v in kwargs.items() if not k.startswith("_")}
        payload = serialize_job(
            name, args, job_kwargs, 1, 1000, serializer=WorkerSettings.job_serializer
        )
        queued.append(deserialize_job_raw(payload, deserializer=WorkerSettings.job_deserializer))

    dispatcher = ArqDispatcher(SimpleNamespace(enqueue_job=enqueue))
    record = SimpleNamespace(id=uuid.UUID(_ID), family_id=uuid.UUID(_ID))
    await dispatcher.propagate(db_session, record, uuid.UUID(_ID))
    await dispatcher.run_export(db_session, uuid.UUID(_ID))
    await dispatcher.scan_file(db_session, "document", uuid.UUID(_ID), scanner=NoopScanner())
    # Serialization/enqueue happens only after the producer commit.
    assert queued == []
    await commit_and_run_followups(db_session)
    await dispatcher.wake_erasure()
    assert [(name, list(args)) for name, args, _, _, _ in queued] == [
        ("propagate_record_job", [_ID, _ID, _ID]),
        ("build_export_job", [_ID]),
        ("scan_file_job", ["document", _ID]),
        ("erasure_wake", []),
    ]
