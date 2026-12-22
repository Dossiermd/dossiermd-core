"""The ARQ worker's `on_startup` gate.

`app/main.py`'s `lifespan` refuses to start the API on an insecure production config
(`Settings.validate_for_production`), but until now nothing gated the worker the same way:
a worker started with the same env drift that would refuse an API boot ran fine and failed
per-job instead (weekly digest, caregiver digest, report-schedule sends, gift-card/referral
emails — all of which build links through `web_base_url()`, see `tests/test_email.py`). This
pins that `WorkerSettings.on_startup` runs the same check, is a no-op in the dev loop, and
does raise on an insecure production/staging config — mirroring the `_prod_settings`-style
Settings-mutation pattern used in `tests/test_security_hardening.py` /
`tests/test_security_invariants.py`.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.worker.main import WorkerSettings, on_startup


@pytest.mark.security_foundation
@pytest.mark.parametrize("code", ["parser_busy", "parser_unavailable"])
async def test_legacy_document_job_retries_candidate_refusal(client, monkeypatch, code):
    import uuid

    from arq.worker import Retry

    import app.db as db
    from app.models.document import Document, ParseStatus
    from app.services import parser_algorithms
    from app.worker import main
    from parser_runner.contract import ParserCode, ParserFailure
    from tests.test_ai_queue import _register, _upload_txt

    token, unit_id = await _register(client, "legacy-candidate-retry@example.com")
    doc_id = await _upload_txt(client, token, unit_id)
    monkeypatch.setattr(main, "SessionLocal", db.SessionLocal)
    original = parser_algorithms.extract_candidates_isolated

    async def busy(*args, **kwargs):
        raise ParserFailure(ParserCode(code))

    monkeypatch.setattr(parser_algorithms, "extract_candidates_isolated", busy)
    with pytest.raises(Retry):
        await main.parse_document_job({"job_try": 1}, doc_id)
    monkeypatch.setattr(parser_algorithms, "extract_candidates_isolated", original)
    assert await main.parse_document_job({"job_try": 2}, doc_id) == "parsed"
    async with db.SessionLocal() as session:
        assert (await session.get(Document, uuid.UUID(doc_id))).parse_status == ParseStatus.parsed


def test_on_startup_is_registered_on_the_worker(monkeypatch) -> None:
    from app.worker import main as worker

    calls: list[str] = []

    class Redis:
        async def delete(self, key):
            calls.append("delete")

        async def set(self, key, value, ex):
            calls.append("beat")

    async def fake_on_startup(ctx):
        calls.append("on_startup")

    monkeypatch.setattr(worker, "on_startup", fake_on_startup)

    async def run() -> None:
        ctx = {"redis": Redis()}
        await WorkerSettings.on_startup(ctx)
        await asyncio.sleep(0)
        ctx["heartbeat"].cancel()

    asyncio.run(run())
    # The last run's beat goes first; the new one starts only after on_startup.
    assert calls == ["delete", "on_startup", "beat"]


async def test_on_startup_does_not_break_the_dev_worker(client, monkeypatch) -> None:
    """DM_ENVIRONMENT=development is the .env.example default — the worker must still start."""
    s = get_settings()
    monkeypatch.setattr(s, "environment", "development", raising=False)
    await on_startup({})  # must not raise


@pytest.mark.parametrize(
    "setting,value,message",
    [
        ("jwt_secret", SecretStr("dev-only-change-me"), "DM_JWT_SECRET"),
        (
            "master_key",
            SecretStr("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="),
            "DM_MASTER_KEY is a degenerate key",
        ),
    ],
)
async def test_on_startup_refuses_published_secrets_in_development(
    monkeypatch, setting, value, message
) -> None:
    """The always-on secret checks hold for the worker too, not only in production."""
    s = get_settings()
    monkeypatch.setattr(s, "environment", "development", raising=False)
    monkeypatch.setattr(s, setting, value, raising=False)
    with pytest.raises(RuntimeError, match=message):
        await on_startup({})


async def test_on_startup_refuses_an_insecure_production_config(monkeypatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "environment", "production", raising=False)
    monkeypatch.setattr(s, "jwt_secret", SecretStr(""), raising=False)
    monkeypatch.setattr(s, "web_base_url", "", raising=False)
    monkeypatch.setattr(s, "public_base_url", "", raising=False)
    with pytest.raises(RuntimeError, match="DM_JWT_SECRET"):
        await on_startup({})


async def test_audit_prune_worker_owns_session_and_ignores_queued_identity(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from app.security.principal import Principal
    from app.worker import main

    session = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    prune = AsyncMock(return_value=7)
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(main, "prune_audit_log", prune)
    assert (
        await main.prune_audit_log_job({"actor_id": "forged", "principal": "admin", "days": 1}) == 7
    )
    prune.assert_awaited_once_with(session, principal=Principal.worker("audit-retention"))
    session.commit.assert_not_awaited()


async def test_audit_prune_worker_failure_exposes_only_fixed_domain_error(
    db_session, monkeypatch, caplog
):
    import traceback
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import DBAPIError

    from app.services.audit_retention import AuditPruneError
    from app.worker import main

    @asynccontextmanager
    async def session_scope():
        yield db_session

    async def fail(*args, **kwargs):
        raise DBAPIError("PHI_SENTINEL SQL", {"secret": "PHI_SENTINEL"}, Exception("PHI_SENTINEL"))

    monkeypatch.setattr(main, "SessionLocal", session_scope)
    monkeypatch.setattr(db_session, "execute", fail)
    with pytest.raises(AuditPruneError, match="^audit_prune_retryable$") as caught:
        await main.prune_audit_log_job({})
    assert "PHI_SENTINEL" not in "".join(traceback.format_exception(caught.value))
    assert "PHI_SENTINEL" not in caplog.text


async def test_audit_prune_worker_session_close_failure_is_sanitized(monkeypatch):
    import traceback
    from unittest.mock import AsyncMock, MagicMock

    from sqlalchemy.exc import DBAPIError

    from app.services.audit_retention import AuditPruneError
    from app.worker import main

    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock()
    factory.return_value.__aexit__ = AsyncMock(
        side_effect=DBAPIError("PHI_SENTINEL SQL", {}, Exception("PHI_SENTINEL"))
    )
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(main, "prune_audit_log", AsyncMock(return_value=0))
    with pytest.raises(AuditPruneError, match="^audit_prune_retryable$") as caught:
        await main.prune_audit_log_job({})
    assert "PHI_SENTINEL" not in "".join(traceback.format_exception(caught.value))


async def test_audit_repair_worker_session_close_failure_is_fixed(monkeypatch, caplog):
    from unittest.mock import AsyncMock, MagicMock

    from app.services import audit_repair
    from app.worker import main

    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock()
    factory.return_value.__aexit__ = AsyncMock(side_effect=RuntimeError("PATIENT_PHI_SENTINEL"))
    monkeypatch.setattr(main, "SessionLocal", factory)
    monkeypatch.setattr(
        audit_repair,
        "repair_audit_batch",
        AsyncMock(return_value=audit_repair.AuditRepairBatch(processed=1)),
    )
    assert await main.repair_audit_log_job({}) == 0
    assert "audit_repair_failed processed=0" in caplog.text
    assert "PATIENT_PHI_SENTINEL" not in caplog.text


async def test_startup_enqueues_canonical_after_erasure_reapply(client, monkeypatch, caplog):
    import uuid

    from app.services import authority_repair
    from app.services.erasure import ledger, ledger_index
    from app.worker import main as worker

    calls = []
    check_authority = authority_repair.assert_authority_repairs_complete
    real_pass = ledger_index.run_ledger_verification_pass
    real_reapply = ledger.reapply_erasures

    async def authority(session):
        await check_authority(session)
        calls.append("authority")

    async def verification(*args, **kwargs):
        if "check" not in calls:
            calls.append("check")
        return await real_pass(*args, **kwargs)

    async def reapply(**kwargs):
        calls.append("reapply")
        return await real_reapply(**kwargs)

    async def enqueue(_ctx):
        calls.append("canonical")
        raise RuntimeError("PHI SQL secret")

    # History the database lacks: startup verifies, fences and replays it first.
    await ledger.write_mirror(
        {
            "request_id": str(uuid.uuid4()),
            "scope": "family",
            "target_family_id": str(uuid.uuid4()),
            "target_member_id": None,
            "target_user_id": None,
            "accepted_at": "2026-10-04T00:00:00+00:00",
        }
    )
    monkeypatch.setattr(authority_repair, "assert_authority_repairs_complete", authority)
    monkeypatch.setattr(ledger_index, "run_ledger_verification_pass", verification)
    monkeypatch.setattr(ledger, "reapply_erasures", reapply)
    monkeypatch.setattr(worker, "enqueue_measurement_canonical_backfill", enqueue, raising=False)
    await on_startup({})
    assert calls == ["authority", "check", "reapply", "canonical"]
    assert "startup measurement canonical backfill failed" in caplog.text
    assert "PHI SQL secret" not in caplog.text


async def test_startup_enqueues_sleep_repair_with_its_single_flight_id(client, monkeypatch):
    from app import db
    from app.worker import main as worker

    class Queue:
        def __init__(self):
            self.calls = []

        async def enqueue_job(self, name, **kwargs):
            self.calls.append((name, kwargs))

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(get_settings(), "environment", "development")
    queue = Queue()
    await on_startup({"redis": queue})
    assert ("sleep_semantics_backfill", {"_job_id": "repair:sleep_semantics_v1"}) in queue.calls
