"""Test fixtures: a real ASGI client backed by temporary SQLite.

We exercise the actual FastAPI app and real ORM/crypto code paths, swapping only
the database (SQLite instead of Postgres) via a dependency override. The pgvector
``record_chunks`` table is skipped since SQLite has no vector type; auth/creation
flows don't touch it.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import pathlib
import uuid
from collections.abc import AsyncIterator

# Must be set before app.config is imported (settings are cached).
# TEST-ONLY secrets, never used by a deployment. The key is the one fixed test key the CI
# workflows also use: base64 text that decodes to 32 bytes, chosen to read as what it is.
# Startup refuses degenerate keys (the all-zero key this suite once used) and the published
# JWT secret in every environment (Settings.validate_startup_secrets), so both are explicit.
os.environ.setdefault("DM_MASTER_KEY", "DossierMDTestOnlyMasterKeyNotARealSecret000=")
os.environ.setdefault("DM_JWT_SECRET", "dossiermd-test-only-jwt-secret-not-a-real-secret")
# Archive import is OFF by default at launch; the round-trip export/import tests need it on.
# The "disabled → 404" behaviour is exercised explicitly in test_portable.py.
os.environ.setdefault("DM_ARCHIVE_IMPORT_ENABLED", "true")
# Verify-first signup is ON in production but OFF for the suite: ~208 existing tests create
# accounts via /auth/register and expect tokens back. The verification suites opt in with the
# `verification_on` fixture.
os.environ.setdefault("DM_EMAIL_VERIFICATION", "false")
# DM_EXTENSIONS chooses the edition: empty (the default) runs the core alone; naming an
# extension package runs the core with that extension.
# Opt-in TNO test mode switch: defaults to current suite behaviour ("compat") so
# existing legacy-KMS fixtures stay green; set DM_TEST_TNO_MODE=enforce to exercise suites
# under strict Zero-Standing-Key enforcement.
os.environ["DM_TNO_MODE"] = os.environ.get(
    "DM_TEST_TNO_MODE", ""
).strip().lower() or os.environ.get("DM_TNO_MODE", "compat")

import pytest
import pytest_asyncio
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db import RestoreGuardedSession, get_session, ordinary_session
from app.deps import get_dispatcher, get_redis
from app.main import app
from app.models import Base
from app.tasks import InlineDispatcher, assert_followups_owned, commit_and_run_followups
from tests import parser_runtime_support
from tests.auth_settings import token_settings  # noqa: F401 -- shared token-policy fixture
from tests.capability_helpers import HandleStore
from tests.connection_code_support import code_pair, codes, real_codes  # noqa: F401
from tests.parser_runner_helpers import configured_parser_client as configured_parser_client
from tests.parser_runner_helpers import parser_runtime as parser_runtime
from tests.parser_runner_helpers import refusing_parser_client as refusing_parser_client
from tests.pg_races import (  # noqa: F401 -- pytest discovers these hooks/fixture here
    isolate_restore_replay_markers,
    pg_race,
    pytest_collection_modifyitems,
    pytest_collectreport,
    pytest_itemcollected,
    pytest_runtest_protocol,
    pytest_sessionstart,
)
from tests.pg_races import (
    pytest_addoption as foundation_addoption,
)
from tests.pg_races import (
    pytest_collection_finish as foundation_pytest_collection_finish,
)
from tests.pg_races import (
    pytest_configure as foundation_pytest_configure,
)
from tests.pg_races import (
    pytest_runtest_logreport as foundation_pytest_runtest_logreport,
)
from tests.pg_races import (
    pytest_sessionfinish as foundation_pytest_sessionfinish,
)


def pytest_addoption(parser):
    foundation_addoption(parser)
    parser_runtime_support.addoption(parser)
    parser.addoption(
        "--route-policy-launch",
        action="store_true",
        default=False,
        help="Reject enabled real-application route cost debt (release gate)",
    )


def pytest_configure(config):
    parser_runtime_support.configure(config)
    foundation_pytest_configure(config)


def pytest_collection_finish(session):
    parser_runtime_support.collection_finish(session)
    foundation_pytest_collection_finish(session)
    # Everything imported and collected so far lives for the whole run. Freezing it keeps
    # full (generation-2) collections from re-scanning ~1-2 million objects each time: those
    # collections stopped the whole worker for 1-5 s and pushed tests past their deadlines.
    import gc

    gc.collect()
    gc.freeze()


def pytest_runtest_logreport(report):
    parser_runtime_support.logreport(report)
    foundation_pytest_runtest_logreport(report)


def pytest_sessionfinish(session, exitstatus):
    try:
        foundation_pytest_sessionfinish(session, exitstatus)
    finally:
        parser_runtime_support.sessionfinish(session)


# Tables needed for auth/creation flows (everything except the pgvector table).
_TABLES = [
    "users",
    "email_challenges",
    "families",
    "memberships",
    "family_members",
    "family_keys",
    "invitations",
    "claim_grants",
    "unit_connections",
    "connection_codes",
    "member_links",
    "member_relationships",
    "medical_records",
    "hubs",
    "record_explanations",
    "record_explanation_sources",
    "documents",
    "document_collections",
    "record_document_links",
    "document_share_links",
    "profile_share_links",
    "report_templates",
    "report_schedules",
    "shared_records",
    "sharing_policies",
    "calendar_events",
    "notifications",
    "reminder_work_cursors",
    "measurements",
    "measurement_chunks",
    "measurement_daily_rollups",
    "measurement_rollup_state",
    "clinical_data_repair_state",
    "metric_ranges",
    "health_data_sources",
    "integrations",
    "connector_deletions",
    "food_catalog_items",
    "medical_codes",
    "cycle_logs",
    "cycle_preferences",
    "daily_checkins",
    "stand_tests",
    "sleep_entries",
    "journal_entries",
    "social_histories",
    "weight_goals",
    "pregnancies",
    "pregnancy_logs",
    "immunizations",
    "dose_logs",
    "episodes",
    "export_jobs",
    "archive_imports",
    "import_runs",
    "ai_jobs",
    "inbound_addresses",
    "trusted_senders",
    "inbound_messages",
    "care_providers",
    "care_provider_record_links",
    "insurance_policies",
    "insurance_claims",
    "medical_expenses",
    "newborn_logs",
    "genetic_variants",
    "treatment_cycles",
    "break_glass_grants",
    "break_glass_requests",
    "outward_blobs",
    "outward_sources",
    "report_schedule_runs",
    "emergency_snapshots",
    "measurement_annotations",
    "lab_panels",
    "lab_results",
    "assessments",
    "intake_submissions",
    "intake_links",
    "intake_submit_receipts",
    "supplements",
    "supplement_intakes",
    "supplement_spans",
    "supplement_stock_events",
    "supplement_catalog_items",
    "exercise_catalog_items",
    "workout_sessions",
    "workout_exercises",
    "workout_sets",
    "workout_goals",
    "workout_routines",
    "workout_plans",
    "food_entries",
    "meal_photos",
    "meal_presets",
    "nutrition_goals",
    "assistant_threads",
    "assistant_messages",
    "assistant_thread_subjects",
    "assistant_thread_sources",
    "audit_logs",
    "admin_users",
    "metric_snapshots",
    "feature_flags",
    # Operator ingestion status rows (admin surface, but family-scoped catalog reads
    # join against the same models).
    "food_source_status",
    "code_source_status",
    "supplement_source_status",
    "instance_settings",
    "webauthn_credentials",
    # RAG chunk tables now store the embedding as an encrypted blob (no pgvector type), so
    # SQLite can create them and the RAG round-trip is testable off Postgres.
    "record_chunks",
    "document_chunks",
    "weather_observations",
    "personal_access_tokens",
    "api_usage_daily",
    "user_devices",
    "browser_auth_contexts",
    "auth_sessions",
    "refresh_credentials",
    "legacy_refresh_exchanges",
    "totp_used_steps",
    # Operator-only factor/ceremony/assurance state.
    "admin_webauthn_credentials",
    "admin_enrollment_capabilities",
    "admin_webauthn_challenges",
    "admin_session_assurance",
    "admin_step_up_receipts",
    "admin_security_notices",
    "auth_security_notices",
    "password_reset_authorities",
    "account_rescue_links",
    "password_reset_holds",
    "sse_tickets",
    "person_creation_daily",
    "idempotency_keys",
    "erasure_requests",
    "erasure_side_effects",
    "erasure_ledger_entries",
    "erasure_ledger_checkpoints",
    "restore_replays",
    "secops_events",
    "secops_alerts",
    "secops_mutes",
    "secops_blocks",
    "secops_unwrap_hourly",
    # The patient MCP connector: clients, grants and tokens. Their FK
    # targets are listed above.
    "mcp_clients",
    "mcp_grants",
    "mcp_tokens",
    "family_member_keys",
    "vault_batches",
    "integration_dedup_ledger",
]


def _extension_tables() -> list[str]:
    """The tables of the loaded extensions' own models: none when the suite runs the core alone."""
    from app.extensions import extension_module_prefixes

    prefixes = extension_module_prefixes()
    if not prefixes:
        return []
    return sorted(
        {
            m.local_table.name
            for m in Base.registry.mappers
            if m.class_.__module__.startswith(prefixes)
        }
    )


def _is_closed_family_read(request) -> bool:
    """The combined record → documents reverse read admits through a closed store (GET only), as does the
    per-series newest and index reads."""
    return request.method == "GET" and (
        request.url.path.endswith(
            ("/document-links", "/measurements/latest", "/measurements/index")
        )
        or ("/inbox/" in request.url.path and "/parts/" in request.url.path)
        # One questionnaire's answers (``/intake-submissions/{id}``).
        or "/intake-submissions/" in request.url.path
        # A finished export's download opens the sealed artifact.
        or ("/exports/" in request.url.path and request.url.path.endswith("/download"))
    )


def _is_supply_stock(request) -> bool:
    """A medication's stock history read, refill/count and entry removal charge the closed
    per-family supply budget (``…/supplements/{id}/stock[/{event_id}]``)."""
    path = request.url.path
    return "/supplements/" in path and (path.endswith("/stock") or "/stock/" in path)


def _is_report_work(request) -> bool:
    """A review preview, a reviewed mint and a template review charge the closed
    per-family report-work budget."""
    path = request.url.path
    return (
        request.method == "POST"
        and path.endswith(
            (
                "/report-preview",
                "/report-links",
                # ADR-0061: the sealed prepares assemble the same report.
                "/report-links/prepare",
                "/runs/prepare",
                "/snapshot/prepare",
            )
        )
    ) or (request.method in ("POST", "PATCH") and "/report-templates" in path)


def _is_outward_admission(request) -> bool:
    """ADR-0061: every sealed outward operation charges a closed per-login budget (prepare,
    upload, activate, the pending poll and an emergency contact's key)."""
    path = request.url.path
    return (
        "/outward-blobs/" in path
        or path.endswith(
            (
                "/report-links/prepare",
                "/share-links/prepare",
                "/runs/prepare",
                "/snapshot/prepare",
                "/snapshot/activate",
                "/activate",
                "/outward/pending",
            )
        )
        or ("/break-glass-contacts/" in path and path.endswith("/key"))
    )


def _enforce_sqlite_fks(engine) -> None:
    """SQLite ships with foreign keys OFF, which let a parent/child flush-ordering bug in
    the archive importer pass the whole suite while violating FKs on Postgres. Enforce them
    so the SQLite lane fails exactly where production would."""

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_conn, _record):  # pragma: no cover - trivial
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def _add_sqlite_translate(engine) -> None:  # noqa: ANN001
    """PostgreSQL's ``translate``, which SQLite lacks: map characters one to one and delete
    those with no counterpart. The exercise search folds names with it."""

    def translate(value: str | None, chars: str, replacements: str) -> str | None:
        n = len(replacements)
        return value and value.translate(str.maketrans(chars[:n], replacements, chars[n:]))

    @event.listens_for(engine.sync_engine, "connect")
    def _translate(dbapi_conn, _record):  # pragma: no cover - trivial
        dbapi_conn.create_function("translate", 3, translate, deterministic=True)


_INVITATION_PATHS = frozenset(
    {
        "/invitations/lookup",
        "/invitations/accept",
        "/invitations/accept/start",
        "/auth/register-and-accept",
        "/auth/register-and-graduate",
        "/auth/invitations/verify",
        "/auth/opaque/invitations/start",
        "/auth/opaque/invitations/finish",
    }
)


async def _override_session():
    """The `get_session` override for `client` / `pg_client`, opening the test's sessionmaker,
    which both fixtures install as `app.db.SessionLocal`.

    It is ONE module-level function on purpose. FastAPI caches what it learns about each
    dependency callable, keyed by the callable itself, up to 4096 entries per cache. A closure
    made per test held that test's sessionmaker, so the cache kept every test's engine alive —
    with its compiled-SQL and type caches, about 1 MB a test. That was gigabytes over the suite
    and per pytest-xdist worker."""
    import app.db as _appdb
    from app.services.blob_mutation import mark_settle_owner, settle_blob_writes

    async with _appdb.SessionLocal() as session:
        ordinary_session(session)
        mark_settle_owner(session)
        try:
            yield session
            assert_followups_owned(session)
            await session.commit()
            # Mirrors app.db.get_session: released old / abandoned new blob refs.
            await settle_blob_writes(session)
        except Exception:
            await session.rollback()
            await settle_blob_writes(session)
            raise


def _inline_dispatcher() -> InlineDispatcher:
    # Background tasks run inline (no Redis/worker in tests), so flows stay synchronous.
    # Module-level for the same reason as _override_session.
    return InlineDispatcher()


def _release_dialect_caches() -> None:
    """Drop the ORM's per-dialect statement caches once a test's engine is disposed.

    Each test builds its own engine, so each test has its own dialect, and every mapper keeps
    up to 100 compiled INSERT/UPDATE statements keyed by dialect. Across 131 mappers those
    entries kept hundreds of finished tests' dialects reachable — each with its own copy of
    every column type and their DDL listeners — about 0.4 MB a test. `_compiled_cache` is a
    memoized SQLAlchemy attribute, rebuilt on first use; tests/test_fixture_memory.py fails if
    engines start piling up again (say, a SQLAlchemy upgrade renames it)."""
    for mapper in Base.registry.mappers:
        mapper.__dict__.pop("_compiled_cache", None)


async def _sqlite_engine(db_file=None):
    """A fresh SQLite database (in memory unless `db_file` is given) with the suite's tables.
    The `client` fixture passes a file: timeout cancellation can invalidate a connection, and
    the schema and data must survive the reconnection so outage tests and the prepare-session
    teardown share one DB."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file if db_file is not None else ':memory:'}",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _enforce_sqlite_fks(engine)
    _add_sqlite_translate(engine)
    if db_file is not None:
        # create_all runs each CREATE as its own autocommit, so a file database fsyncs ~530
        # times per test (1.4 s idle, 4 s on a busy disk; 0.2 s in memory). These files are
        # disposable test fixtures, so durability buys nothing.
        @event.listens_for(engine.sync_engine, "connect")
        def _no_fsync(dbapi_conn, _record):  # pragma: no cover - trivial
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA synchronous=OFF")
            cursor.close()

    tables = [Base.metadata.tables[name] for name in _TABLES]
    tables += [Base.metadata.tables[name] for name in _extension_tables()]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    return engine


# The functional client's per-test admission stores, read by ONE module-level dependency (see
# `_override_session`: a closure per test would be cached by FastAPI for the life of the suite).
_functional_stores: dict[str, object] = {}


class FunctionalHandleStore(HandleStore):
    """The capability handle store plus the admitted-script behaviour invitation paths had
    (``ScriptClient``): the anonymous admission script runs for real, any other admitted
    decision script answers "admitted". ``deny = True`` refuses every script and saturates every
    counter (``rate_limit``/``network_rate_limit`` are real fixed windows here), so a functional
    test can prove a route refuses on denied admission
    (tests/test_capability_retirement.py::test_default_client_honours_denied_capability_admission).
    Exact limiter semantics are proven against real Redis by
    tests/test_capability_policy.py::test_real_redis_capability_route_enforcement and
    tests/test_capability_pg.py."""

    deny = False

    async def incr(self, key):  # type: ignore[no-untyped-def]
        # Denied: every fixed-window counter reads as far past its ceiling.
        return 10**9 if self.deny else await super().incr(key)

    async def eval(self, script, numkeys, *keys_and_args):  # type: ignore[no-untyped-def]
        from app.services.cost_admission import _ANONYMOUS_ADMIT

        if self.deny:
            return 0
        if script == _ANONYMOUS_ADMIT:
            return await super().eval(script, numkeys, *keys_and_args)
        return 1


def _functional_invitation_store(request: Request):
    supplied = get_redis(request)
    if supplied is not None:
        return supplied
    # Every mailed/copied link is opened into a handle (the old token transports
    # answer 410), so the functional client keeps one handle store per test for the open
    # and every handle-carrying route.
    if request.url.path.startswith("/capabilities/") or request.url.path in _INVITATION_PATHS:
        return _functional_stores["capability"]
    if (
        request.url.path.endswith(("/claim-grants", "/claim-self"))
        or request.url.path == "/auth/close-account"
    ):
        return _functional_stores["mutation"]
    if (
        request.url.path in _INVITATION_PATHS
        or _is_closed_family_read(request)
        or _is_report_work(request)
        or _is_supply_stock(request)
        or _is_outward_admission(request)
    ):
        return _functional_stores["invitation"]
    # Operator ceremonies use the same admitted script store (closed admission).
    if (
        request.url.path.startswith(("/admin/auth/", "/admin/secops/"))
        or request.url.path == "/admin/mcp"
        # The patient connector's closed per-login budget (Settings → AI assistants).
        or request.url.path == "/me/mcp"
        or request.url.path.startswith("/me/mcp/")
        or (
            request.url.path.startswith("/admin/admins/")
            and request.url.path.endswith("/factor-reset")
        )
        or request.url.path in ("/admin/ownerless-families", "/admin/observability/email-in")
        or request.url.path.startswith("/admin/families/")
    ):
        return _functional_stores["invitation"]
    return get_redis(request)


_PREPARE_GUARDED_FILES = {
    "test_session_prepare.py",
    "test_auth_flow.py",
    "test_email_verification.py",
    "test_twofa.py",
    "test_passkeys.py",
    "test_auth_step_up.py",
    "test_devices.py",
    "test_auth_session_end.py",
    "test_demo_mode.py",
    "test_invitation_proof.py",
}


@contextlib.asynccontextmanager
async def _sqlite_client(
    monkeypatch=None, *, test_file: str = "", db_file=None
) -> AsyncIterator[AsyncClient]:
    """The `client` fixture, as a context manager tests/test_fixture_memory.py can run in a loop.
    The fixture passes its own `monkeypatch` (so a test's nested patches unwind before this
    one's), the test file's name (which files guard the prepare issuers) and a database file."""
    with contextlib.ExitStack() as stack:
        if monkeypatch is None:
            monkeypatch = stack.enter_context(pytest.MonkeyPatch.context())
        engine = await _sqlite_engine(db_file)
        # The production guarded session class: HTTP and service sessions pass the
        # restore/replay fence exactly as in production.
        sessionmaker = async_sessionmaker(
            engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
        )
        from app.models.instance_setting import InstanceSetting

        async with sessionmaker() as seed:
            for key in (
                "authority_repair_actors_v1",
                "authority_repair_bridges_v1",
                "authority_repair_assistant_v1",
            ):
                seed.add(
                    InstanceSetting(
                        key=key,
                        value={
                            "state": "complete",
                            "stage": "complete",
                            "cursor": None,
                            "scanned": 0,
                            "invalidated": 0,
                        },
                    )
                )
            await seed.commit()

        app.dependency_overrides[get_session] = _override_session
        # Functional SQLite requests use the real decision sites with an admitted store.
        # PG/store/concurrency lanes keep their own real dependencies.
        from tests.test_auth_step_up import MemoryRedis
        from tests.test_cost_admission import ScriptClient

        _functional_stores["invitation"] = ScriptClient()
        _functional_stores["capability"] = FunctionalHandleStore()
        _functional_stores["mutation"] = MemoryRedis()
        app.dependency_overrides[get_redis] = _functional_invitation_store
        import app.api.auth as auth_api
        from app.services.cost_admission import run_kdf

        async def process_only_kdf(operation, *, family_id, engine):
            return await run_kdf(operation)

        monkeypatch.setattr(auth_api, "_invitation_kdf", process_only_kdf)
        app.dependency_overrides[get_dispatcher] = _inline_dispatcher
        # Requests (through _override_session) and endpoints that open their own session (e.g. SSE
        # auth) use the test DB.
        import app.db as _appdb

        # Nested overrides must unwind before this one; manual restoration lets
        # monkeypatch teardown resurrect the disposed in-memory database.
        monkeypatch.setattr(_appdb, "SessionLocal", sessionmaker)
        # Exercise real passkey/invitation/TOTP authority while proving every existing
        # prepare issuer remains JWT-only; no shadow-session writes.
        guard_prepare = test_file in _PREPARE_GUARDED_FILES
        if guard_prepare:
            from app.services import sessions

            async def forbidden_session(*args, **kwargs):
                raise AssertionError("prepare HTTP must not issue opaque sessions")

            monkeypatch.setattr(sessions, "create_session", forbidden_session)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
            if guard_prepare:
                from sqlalchemy import func, select

                from app.models.auth_session import AuthSession, RefreshCredential

                # Patient prepare issuers stay JWT-only. Operator sessions are always
                # opaque and UV-assured, whatever the patient mode, so they are not counted.
                async with sessionmaker() as session:
                    patient = select(AuthSession.id).where(AuthSession.realm == "user")
                    assert (
                        await session.scalar(select(func.count()).select_from(patient.subquery()))
                        == 0
                    )
                    assert (
                        await session.scalar(
                            select(func.count())
                            .select_from(RefreshCredential)
                            .where(RefreshCredential.session_id.in_(patient))
                        )
                        == 0
                    )
        app.dependency_overrides.clear()
        _functional_stores.clear()
        await engine.dispose()
        _release_dialect_caches()
        if db_file is not None:
            # pytest keeps every test's tmp_path until the run ends, and each schema is ~3 MB: the
            # suite left tens of GB behind and filled the CI runner's disk mid-run.
            for suffix in ("", "-wal", "-shm", "-journal"):
                pathlib.Path(f"{db_file}{suffix}").unlink(missing_ok=True)


@pytest_asyncio.fixture
async def client(configured_parser_client, monkeypatch, request, memory_auth_policy, tmp_path):
    async with _sqlite_client(
        monkeypatch, test_file=request.path.name, db_file=tmp_path / "client.db"
    ) as c:
        yield c


@pytest.fixture
def tick_reminders():
    """Returns an async callable that runs the reminder roll-forward + due-notification
    generation — the work the worker's `tick_reminders` cron owns now that GET /notifications
    is a pure read. Tests call it to make reminders appear. Goes through the module attribute
    `app.db.SessionLocal` (which the `client` fixture rebinds), since worker.main captured its
    own `SessionLocal` reference at import time. Pass `now` (UTC-aware) to run the tick at an
    injected instant — timed reminders live by their zone's clock."""

    import datetime

    async def _tick(now: datetime.datetime | None = None) -> None:
        from sqlalchemy import select

        import app.db as _db
        from app.models.family import Family
        from app.security.principal import Principal
        from app.services.schedule import (
            SELF_LOG_REMINDER_TYPES,
            advance_due_reminders,
            generate_due_reminders,
            generate_teen_handover_nudges,
        )

        now = now or datetime.datetime.now(datetime.UTC)
        today = now.date()
        async with _db.SessionLocal() as session:
            family_ids = list((await session.execute(select(Family.id))).scalars())
        for fid in family_ids:
            async with _db.SessionLocal() as session:
                await advance_due_reminders(session, fid, today, SELF_LOG_REMINDER_TYPES, now=now)
                await generate_due_reminders(
                    session, fid, today, Principal.worker("reminders"), now=now
                )
                await generate_teen_handover_nudges(
                    session, fid, today, Principal.worker("reminders")
                )
                await commit_and_run_followups(session)

    return _tick


@pytest_asyncio.fixture
async def pg_client(configured_parser_client, memory_auth_policy):
    """ASGI client backed by a REAL Postgres (pgvector + pg_trgm + native enums), for
    ``@pytest.mark.pg`` tests that exercise behaviour SQLite can't model. Opt-in: SKIPPED
    unless ``DM_TEST_DATABASE_URL`` (or ``DM_DATABASE_URL``) points at a Postgres already
    migrated to head. In CI this runs inside the smoke job after ``alembic upgrade head``;
    locally it's a no-op unless you point it at a Postgres. Additive, unique-per-test data —
    no schema teardown (the schema is owned by migrations, not the test)."""
    url = os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL/DM_DATABASE_URL) — pg lane skipped")

    engine = create_async_engine(url)
    sessionmaker = async_sessionmaker(
        engine, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    )

    app.dependency_overrides[get_session] = _override_session
    # Ordinary PG lock tests can run without Redis; keep admission capped in that
    # lane too. Store/strict suites separately require explicit real scratch URLs.
    from redis.asyncio import Redis

    from tests.test_auth_step_up import MemoryRedis

    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    invitation_store = Redis.from_url(redis_url) if redis_url else MemoryRedis()

    handle_store = FunctionalHandleStore()

    def pg_invitation_store(request: Request):
        # Without a real Redis, opened capability handles live in one per-test
        # handle store shared by the open and every handle-carrying request.
        if not redis_url and (
            request.url.path.startswith("/capabilities/")
            or "x-capability-handle" in request.headers
        ):
            return handle_store
        # Strict Redis scenarios exercise auth admission during account setup too.
        if (
            redis_url
            or request.url.path in _INVITATION_PATHS
            or _is_closed_family_read(request)
            or _is_report_work(request)
            or _is_supply_stock(request)
            or _is_outward_admission(request)
            or request.url.path.endswith(("/claim-grants", "/claim-self"))
            or request.url.path == "/auth/close-account"
            or request.url.path.startswith("/admin/secops/")
        ):
            return invitation_store
        return get_redis(request)

    app.dependency_overrides[get_redis] = pg_invitation_store
    app.dependency_overrides[get_dispatcher] = _inline_dispatcher
    import app.db as _appdb

    _orig_sessionmaker = _appdb.SessionLocal
    _appdb.SessionLocal = sessionmaker
    # Each scenario is an independent network; a shared 127.0.0.1 peer otherwise
    # spends the whole file's 60/minute invitation budget during fixture setup.
    transport = ASGITransport(app=app, client=(str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345))
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.clear()
        _appdb.SessionLocal = _orig_sessionmaker
        try:
            if redis_url:
                await invitation_store.aclose()
        finally:
            await engine.dispose()
            _release_dialect_caches()


@pytest.fixture
def lease_client(request):
    """The client for regressions that must execute a PostgreSQL family-lease admission
    (``zip.family`` / ``kdf.family``): ``family_kdf_engine`` returns no engine for SQLite, so
    only a real PostgreSQL records that decision. Strict security lane (PG and Redis
    required): ``pg_client``. Ordinary runs keep the in-memory SQLite ``client``."""
    from tests import pg_races

    return request.getfixturevalue("client" if pg_races._state is None else "pg_client")


@contextlib.asynccontextmanager
async def _sqlite_session() -> AsyncIterator[AsyncSession]:
    """The `db_session` fixture, as a context manager tests/test_fixture_memory.py can loop."""
    engine = await _sqlite_engine()
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker() as session:
        yield session
    await engine.dispose()
    _release_dialect_caches()


@pytest_asyncio.fixture
async def db_session():
    """A bare AsyncSession over the in-memory schema, for unit-testing services directly
    (no HTTP layer)."""
    async with _sqlite_session() as session:
        yield session


class MailCapture:
    """A drop-in EmailSender that records every send. Await `flush()` before
    asserting: request paths `spawn_email` and never await the send."""

    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        self.sent.append({"to": to, "subject": subject, "text": text})

    async def flush(self) -> None:
        from app.services.email import drain_spawned_emails

        # The capture's send is instant, so this returns as soon as the spawned task has run. The
        # bound only matters on a starved event loop (a loaded CI runner took >5 s to schedule it):
        # asyncio.wait() returns silently on timeout, the capture stayed empty and callers fell
        # back to a code that cannot match ("code_invalid" in test_leave_family).
        await drain_spawned_emails(timeout=60)

    def to(self, addr: str) -> list[dict[str, str]]:
        return [m for m in self.sent if m["to"] == addr]

    def last_code(self, addr: str) -> str:
        import re

        for m in reversed(self.to(addr)):
            hit = re.search(r"code: (\d{6})\b", m["subject"])
            if hit:
                return hit.group(1)
        raise AssertionError(f"no code mail to {addr}: {self.sent!r}")

    def last_link_token(self, addr: str) -> str:
        import re

        for m in reversed(self.to(addr)):
            hit = re.search(r"/verify-email#token=([A-Za-z0-9_\-]+)", m["text"])
            if hit:
                return hit.group(1)
        raise AssertionError(f"no link mail to {addr}: {self.sent!r}")


@pytest.fixture
def mail(monkeypatch):
    """Capture every producer through the canonical transport seam."""

    cap = MailCapture()
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: cap)
    monkeypatch.setattr("app.services.units.email_delivery_configured", lambda: True)
    monkeypatch.setattr("app.api.units.email_delivery_configured", lambda: True)
    return cap


@pytest.fixture(autouse=True)
def secops_clean():
    """The collector, threat ranges and block set are process singletons: nothing is inherited."""
    from app.services.secops import blocks, collector, flusher, threat_ranges

    collector.reset()
    threat_ranges.clear()
    blocks.clear_active()
    flusher._chores_ran.clear()
    yield
    collector.reset()
    threat_ranges.clear()
    blocks.clear_active()
    flusher._chores_ran.clear()


@pytest.fixture(autouse=True)
def no_process_wide_exec_hook(monkeypatch):
    """Audit hooks cannot be removed, so a lifespan under test must not add one to this process.
    tests/test_exec_guard.py proves the real hook in its own interpreters."""
    from app.security import exec_guard

    monkeypatch.setattr(exec_guard, "install", lambda role: None)


@pytest.fixture
def secops_on(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "secops_enabled", True)


async def _wipe_secops_pg(url: str, redis_url: str | None) -> None:
    from app.extensions import decoys

    engine = create_async_engine(url)
    tables = [name for name in Base.metadata.tables if name.startswith("secops_")]
    registered = decoys()
    if registered is not None:
        tables.append(registered.table)
    try:
        async with engine.begin() as conn:
            for table in tables:
                await conn.execute(text(f'DELETE FROM "{table}"'))  # noqa: S608 - model names
            await conn.execute(text("DELETE FROM instance_settings WHERE key LIKE 'secops\\_%'"))
            # A sensor test compares pg_stat counters, so they must not lag behind these deletes.
            await conn.execute(text("SELECT pg_stat_force_next_flush()"))
    finally:
        await engine.dispose()
    if redis_url:
        from redis.asyncio import Redis

        from app.services.secops.constants import TICK_LOCK_KEY

        redis = Redis.from_url(redis_url)
        try:
            await redis.delete(TICK_LOCK_KEY)
        finally:
            await redis.aclose()


@pytest_asyncio.fixture
async def secops_pg_clean():
    """`pg_client` data is additive; secops state is global, so each test starts from nothing."""
    url = os.environ.get("DM_TEST_DATABASE_URL") or os.environ.get("DM_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL/DM_DATABASE_URL) — pg lane skipped")
    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    await _wipe_secops_pg(url, redis_url)
    yield
    await _wipe_secops_pg(url, redis_url)


@pytest.fixture
def verification_on(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "email_verification", True)


_MAIN_APP_STATE_KEY = pytest.StashKey[dict]()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item):
    """A test that boots the real lifespan must not leave its dispatcher on the shared app.

    A hook rather than a fixture on purpose: it runs outside every fixture, so it restores AFTER
    every ``monkeypatch`` undo whatever the fixture set-up order. A fixture torn down earlier
    removed a dispatcher that a harness had patched in with ``raising=False``, and that harness's
    own undo then deleted it a second time (KeyError at teardown).
    """
    from tests.main_app_state import snapshot

    item.stash[_MAIN_APP_STATE_KEY] = snapshot()
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item):
    from tests.main_app_state import restore

    yield
    before = item.stash.get(_MAIN_APP_STATE_KEY, None)
    if before is not None:
        restore(before)
    _freeze_survivors()


_FULL_COLLECTION_EVERY = 200
_tests_since_full_collection = 0


def _freeze_survivors() -> None:
    """Keep full collections out of tests: freeze after each one, collect fully between them.

    Tests keep warming process-wide caches (compiled SQL, FastAPI dependants, route-policy
    markers), ~8k objects a test that live for the rest of the run. Left in the collector,
    every automatic full collection re-scanned all of them, and ~700 tests into a serial
    security shard one pass stopped the process for 2.5 s locally — longer on a hosted
    runner, where it outlasted /auth/register's store deadline (1 s, and the roomy 5 s) and
    the route answered 503 during a test's setup. Frozen, a collection during a test scans
    only that test's objects. Runs after every fixture's teardown and collects first, which
    scans only what the finished test created: garbage it left (a leaked session's pooled
    connection, still idle in transaction) is freed now, never frozen — freezing it kept the
    connection open into later tests, which assert there is none. An object frozen while
    alive that later becomes cyclic garbage stays until every ``_FULL_COLLECTION_EVERY``
    tests, when everything is unfrozen and collected here, between two tests, where no
    deadline is running."""
    import gc

    global _tests_since_full_collection
    _tests_since_full_collection += 1
    if _tests_since_full_collection >= _FULL_COLLECTION_EVERY:
        _tests_since_full_collection = 0
        gc.unfreeze()
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def fresh_console_mail_budgets(monkeypatch, request):
    from app.services import email_budgets

    store = email_budgets.MemoryBudgetStore()
    monkeypatch.setattr(email_budgets, "_console_store", store)
    if request.node.name.startswith("test_real_redis_"):
        return

    async def evaluate(keys, args):
        return store.evaluate(keys, args)

    # All four Lua transitions use the same deterministic storage seam. The real
    # Redis gates retain the actual adapter; outage tests override it explicitly.
    monkeypatch.setattr(email_budgets, "_eval", evaluate)


# Explicitly selected by data-path suites, including strict PG/Redis selection.
# Runtime acceptance never requests this in-process transport.
from tests.restore_helpers import host_restore_runner  # noqa: E402, F401
from tests.restore_prerequisites import restore_runtime  # noqa: E402, F401


@pytest.fixture(autouse=True)
def isolated_erasure_ledger(tmp_path_factory, monkeypatch):
    """Every test gets a genuinely empty, writable erasure ledger directory: the
    indexed ledger fails closed on unreadable history, so the shared default path must
    never leak between tests. Tests with their own ``ledger_dir`` fixture override it."""
    from app.config import get_settings

    monkeypatch.setattr(
        get_settings(), "erasure_ledger_dir", str(tmp_path_factory.mktemp("erasure-ledger"))
    )


async def pair_shared_pg_ledger(url: str) -> None:
    """PG lane: one additive database outlives every test's own (empty) ledger directory.
    Production never pairs a database with a different ledger, so the database-local index
    state is dropped and rebuilt by the REAL one-shot conversion into the directory the
    current test configured."""
    from sqlalchemy.pool import NullPool

    from tests.ledger_index_cases import reindex_shared_history

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        await reindex_shared_history(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def _index_shared_pg_history(url: str) -> None:
    """Before each PG test body (see :func:`pair_shared_pg_ledger`)."""
    import asyncio

    asyncio.run(pair_shared_pg_ledger(url))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if "postgresql" in url and {"pg_race", "pg_client"} & set(getattr(item, "fixturenames", ())):
        _index_shared_pg_history(url)
    yield


@pytest.fixture(autouse=True)
def sqlite_offline_recovery_gate(monkeypatch):
    """The test-only in-process gate of the restore/replay fence: SQLite restore/replay
    refuses without it. Single-flight still holds; refusal tests unset it explicitly."""
    from app.services.erasure import restore

    monkeypatch.setattr(restore, "_sqlite_offline_test_gate", True)
    monkeypatch.setattr(restore, "_active_lease", None)


@pytest.fixture(autouse=True)
def share_link_clock_follows_report_clock(monkeypatch):
    """Tests freeze ``report_share._now`` at a fixture date, which is when a report link is
    minted (its ``expires_at``); ``share_link`` then judged servability on the real clock, so
    every such link expired once the fixture date + 14 days passed (2026-10-30). The link
    clock follows the report clock; a test that sets ``share_link._now`` itself still wins.
    A link is read through ``POST /capabilities/open``, which bounds the handle by
    the link's ``expires_at`` on ``capabilities._now``, so that clock follows the link clock."""
    from app.services import capabilities, report_share, share_link

    monkeypatch.setattr(share_link, "_now", lambda: report_share._now())
    monkeypatch.setattr(capabilities, "_now", lambda: share_link._now())


class SharingProof:
    """Creating an outward share needs a fresh proof. That proof is the
    subject of tests/test_sharing_step_up.py and only setup everywhere else, so by default each
    request is handed a correctly bound grant: the lock guard, the purpose check and the credential
    recheck still run, and production holds no bypass. A test of the proof calls ``enforce()``
    once its setup is done, and a request carrying its own token always takes the real path."""

    seeded = True

    def enforce(self) -> None:
        self.seeded = False


@pytest.fixture(autouse=True)
def sharing_proof(monkeypatch):
    from datetime import timedelta

    from app import db
    from app.models.user import User
    from app.services import recent_auth

    proof = SharingProof()
    real = recent_auth.require_recent_auth

    async def seeded_receipt(redis, current, request, family_id, *, token, purpose="bulk_egress"):
        if purpose != "sharing" or token is not None or not proof.seeded:
            return await real(redis, current, request, family_id, token=token, purpose=purpose)
        async with db.SessionLocal() as session:
            user = await session.get(User, current.user_id)
            fingerprint = await recent_auth.credential_fingerprint(session, user)
        return recent_auth.RecentAuthGrant(
            recent_auth.binding_for(current, request, credential_fingerprint=fingerprint),
            family_id,
            "sharing",
            recent_auth._now() + timedelta(seconds=300),
            uuid.uuid4(),
        )

    monkeypatch.setattr(recent_auth, "require_recent_auth", seeded_receipt)
    return proof


@pytest.fixture(autouse=True)
def staged_operator_restore_image(monkeypatch):
    image = os.environ.get("DM_TEST_RESTORE_RUNNER_IMAGE")
    if image:
        monkeypatch.setenv("DM_RESTORE_RUNNER_IMAGE", image)


@pytest.fixture
def memory_auth_policy(monkeypatch, request):
    from app.services import ratelimit
    from tests.auth_admission_support import MemoryAuthPolicy

    if request.node.get_closest_marker("foundation_redis"):
        return None
    policy = MemoryAuthPolicy()

    async def evaluate(redis, script, keys, args):
        return policy.evaluate(script, keys, args)

    async def admit_global(redis):
        await policy.admit_global()

    monkeypatch.setattr(ratelimit, "_auth_eval", evaluate)
    monkeypatch.setattr(ratelimit, "_admit_global", admit_global)
    return policy


@pytest_asyncio.fixture
async def foreground_redis():
    """A REAL ARQ pool on the explicit disposable ``DM_TEST_REDIS_URL`` with the
    app's own JSON-only job codec (app/services/redis_pool.py ``open_redis``). Only the ARQ queue keys this
    test enqueues are touched; they are deleted on teardown. Skips without the URL."""
    from arq import create_pool
    from arq.connections import RedisSettings

    from app.job_serialization import deserialize_job, serialize_job

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    queue = f"crypto-queue:{uuid.uuid4().hex}:queue"
    pool = await create_pool(
        RedisSettings.from_dsn(url),
        job_serializer=serialize_job,
        job_deserializer=deserialize_job,
        default_queue_name=queue,
    )
    try:
        await pool.ping()
        yield pool
    finally:
        try:
            await pool.delete(queue)
        finally:
            await pool.aclose()


@pytest_asyncio.fixture
async def real_auth_redis(monkeypatch):
    from redis.asyncio import Redis

    from app.services import cost_admission

    url = os.environ.get("DM_TEST_REDIS_URL")
    if not url:
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    import uuid

    global_key = f"auth-test:{uuid.uuid4().hex}:global"
    monkeypatch.setattr(cost_admission, "ANONYMOUS_KEY", global_key)
    owned = {global_key}

    class TrackedRedis:
        def __init__(self, redis):
            self.redis = redis

        async def eval(self, script, numkeys, *keys_and_args):
            owned.update(k for k in keys_and_args[:numkeys] if k != "auth:v1:passkey_live:global")
            return await self.redis.eval(script, numkeys, *keys_and_args)

        async def incr(self, key):
            owned.add(key)
            return await self.redis.incr(key)

        async def set(self, key, *args, **kwargs):
            owned.add(key)
            return await self.redis.set(key, *args, **kwargs)

        async def hset(self, key, *args, **kwargs):
            owned.add(key)
            return await self.redis.hset(key, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.redis, name)

    async with Redis.from_url(url) as redis:
        await redis.ping()  # A supplied but unreachable store fails, never skips.
        try:
            yield TrackedRedis(redis)
        finally:
            # Only keys supplied by this test's transactions; no FLUSHDB or broad scan.
            await redis.zrem("auth:v1:passkey_live:global", *sorted(owned))
            await redis.delete(*sorted(owned))


@pytest.fixture
def frozen_app_clock(monkeypatch):
    """Freeze only application clock bindings; PG/asyncio deadlines keep real time."""
    import datetime as std_datetime
    import importlib
    from types import SimpleNamespace

    # FastAPI resolves postponed route annotations lazily; resolve before clock proxies.
    app.openapi()
    reference = std_datetime.datetime(2026, 11, 1, 12, tzinfo=std_datetime.UTC)

    class DatetimeMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, std_datetime.datetime)

    class DateMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, std_datetime.date)

    class FrozenDatetime(std_datetime.datetime, metaclass=DatetimeMeta):
        @classmethod
        def now(cls, tz=None):
            return reference.astimezone(tz) if tz is not None else reference.replace(tzinfo=None)

    class FrozenDate(std_datetime.date, metaclass=DateMeta):
        @classmethod
        def today(cls):
            return reference.date()

    proxy = SimpleNamespace(**{name: getattr(std_datetime, name) for name in dir(std_datetime)})
    proxy.datetime = FrozenDatetime
    proxy.date = FrozenDate
    for name in (
        "app.schemas",
        "app.api.measurement",
        "app.services.measurement_import",
        "app.api.assistant",
        "app.rag.structured",
        "app.services.oauth_health",
        "app.services.libreview",
        "app.services.sleep",
        # The shared-hub reader defaults `now` to the real clock; left unfrozen, an event dated
        # on the frozen day fell outside "upcoming" the day after the fixture's date.
        "app.services.hubs.share",
    ):
        monkeypatch.setattr(importlib.import_module(name), "datetime", proxy)
    return reference


@pytest.fixture
def armed_kms(monkeypatch):
    """The configured KMS, refusing every family unwrap with ``KMSBusy`` while armed."""
    from tests.kms_cases import install_armed_kms

    return install_armed_kms(monkeypatch)
