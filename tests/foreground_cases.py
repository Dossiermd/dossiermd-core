"""Real-store helpers for foreground preparation races (PG + Redis).

Imported explicitly by ``tests/test_document_preparation_pg.py``; pytest does not discover
this module. Every counter here counts actual calls of the real seams, never a preset flag.
The PG variants use ``pg_client`` (real migrated engine, independent request sessions) and
``pg_race`` (independent participants, blocker observer, five-second watchdog).
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text, update

from app.models.ai_job import AiJob
from app.models.document import Document
from tests.capability_client import document_content, intake_catalog, report_content
from tests.edition import MODULE_PREFIXES
from tests.report_review_cases import (
    mint_report_link,
    reviewed_template,
)
from tests.test_documents import _auth, _ctx, _upload_bytes

#: Fixed synthetic instant for change markers (plan "Global constraints").
FIXED_NOW = datetime.datetime(2026, 10, 16, 12, 0, 0, tzinfo=datetime.UTC)
CHANGES = ("replace", "private", "pending_scan", "delete", "erasing")


@dataclass
class PreparationCase:
    client: Any
    harness: Any
    monkeypatch: Any
    token: str
    family_id: str
    document_id: uuid.UUID
    parser_starts: int = 0
    lock_pids: list[int] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"/families/{self.family_id}/documents/{self.document_id}"

    async def reparse(self):
        return await self.client.post(f"{self.url}/reparse", headers=_auth(self.token))

    async def jobs(self) -> list[AiJob]:
        """Keyed parse jobs other than the upload's own version-1 row."""
        upload_key = f"parse_document:{self.document_id}:1"
        async with self.harness.observer() as session:
            rows = await session.scalars(
                select(AiJob).where(
                    AiJob.dedup_key.is_not(None),
                    AiJob.dedup_key.like(f"parse_document:{self.document_id}:%"),
                    AiJob.dedup_key != upload_key,
                )
            )
            loaded = list(rows)
            # Closing the observer rolls back and would expire these rows; hand out detached,
            # fully loaded copies.
            session.expunge_all()
            return loaded

    async def version(self) -> int:
        async with self.harness.observer() as session:
            return await session.scalar(
                select(Document.content_version).where(Document.id == self.document_id)
            )

    async def run_one(self) -> bool:
        import app.db as _appdb
        from app.services.ai_queue import process_next_ai_job

        # This document's queued job only: the PG lane's queue is shared with earlier tests.
        queued = [job.id for job in await self.jobs() if job.status == "queued"]
        if not queued:
            return False
        return await process_next_ai_job(_appdb.SessionLocal, job_id=queued[0])

    async def change(self, change: str) -> None:
        """Commit one source change from an independent participant under the family lock."""
        from app.models.document import ScanStatus
        from app.models.family import Family
        from app.security.locks import acquire_family_crypto_lock

        if change == "delete":
            response = await self.client.delete(self.url, headers=_auth(self.token))
            assert response.status_code == 204, response.text
            return
        async with self.harness.participant(f"change-{change}") as actor:
            await acquire_family_crypto_lock(
                actor.session, uuid.UUID(self.family_id), blocking=True
            )
            if change == "erasing":
                await actor.session.execute(
                    update(Family)
                    .where(Family.id == uuid.UUID(self.family_id))
                    .values(erasure_requested_at=FIXED_NOW)
                )
            else:
                values = {
                    "replace": {"content_version": Document.content_version + 1},
                    "private": {"exclude_from_processing": True},
                    "pending_scan": {"scan_status": ScanStatus.pending},
                }[change]
                await actor.session.execute(
                    update(Document).where(Document.id == self.document_id).values(**values)
                )
            await actor.session.commit()

    async def race_reparse(
        self, *, first: str, witness: Callable[[int, int], Awaitable[None]]
    ) -> list[Any]:
        """Park the ``first`` request's real enqueue after its family/document lock and before
        commit; start the other from an independent request session; witness that it waits
        on the holder's backend, then release. Returns [left, right] responses."""
        from app.api import documents as document_api

        real_lock = document_api.lock_source_egress_families
        real_enqueue = document_api.enqueue_document_parse
        holder_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        waiter_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        parked = asyncio.Event()
        release = asyncio.Event()
        order: list[str] = []

        async def observed_lock(session, *args, **kwargs):
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            self.lock_pids.append(pid)
            if holder_pid.done() and not waiter_pid.done() and pid != holder_pid.result():
                waiter_pid.set_result(pid)
            return await real_lock(session, *args, **kwargs)

        async def parked_enqueue(session, document):
            if not holder_pid.done():
                holder_pid.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
                parked.set()
                await release.wait()
            order.append("enqueue")
            return await real_enqueue(session, document)

        self.monkeypatch.setattr(document_api, "lock_source_egress_families", observed_lock)
        self.monkeypatch.setattr(document_api, "enqueue_document_parse", parked_enqueue)
        tasks: dict[str, asyncio.Task] = {}
        second = "right" if first == "left" else "left"
        try:
            async with asyncio.timeout(self.harness.watchdog_seconds):
                tasks[first] = asyncio.create_task(self.reparse())
                await parked.wait()
                tasks[second] = asyncio.create_task(self.reparse())
                await witness(await waiter_pid, holder_pid.result())
                release.set()
                responses = {name: await task for name, task in tasks.items()}
        finally:
            release.set()
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        assert order == ["enqueue", "enqueue"]
        return [responses["left"], responses["right"]]


async def make_preparation_case(pg_client, pg_race, foreground_redis, monkeypatch):
    """One synthetic owner/family/document whose stored extraction is NULL, created through
    the real HTTP upload API on the migrated PG engine. Wakes ride a real ARQ pool."""
    from app.deps import get_dispatcher
    from app.main import app
    from app.services import documents
    from app.tasks import ArqDispatcher

    token, family_id, member_id = await _ctx(pg_client, f"prep-{uuid.uuid4().hex}@example.com")
    uploaded = await _upload_bytes(
        pg_client, token, family_id, member_id, "synthetic.txt", b"Weight 70 kg", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uuid.UUID(uploaded.json()[0]["id"])
    async with pg_race.observer() as session:
        # ``jobs()`` treats the upload's own ``:1`` row as setup, which holds only when the
        # upload's inline parse applied and moved the version past 1. When that parse is slow
        # or fails (a loaded runner), the version stays 1 and the reparse legitimately REUSES
        # the upload's ``:1`` row, so ``jobs()`` saw nothing. Pin the version the tests assume.
        await session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(
                text_ciphertext=None, content_version=func.greatest(Document.content_version, 2)
            )
        )
        await session.commit()
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(foreground_redis)
    case = PreparationCase(pg_client, pg_race, monkeypatch, token, family_id, document_id)
    real_prepare = documents.prepare_document_parse

    async def counted(*args, **kwargs):
        case.parser_starts += 1
        return await real_prepare(*args, **kwargs)

    monkeypatch.setattr(documents, "prepare_document_parse", counted)
    return case


# --- The mint/KDF inventory ------------------------------------------------

#: The exact inventory. Entries without a driver here are covered by the callsite
#: inventory test and their owning stream's suites (see ``MINT_DRIVEN``).
MINT_ENTRIES = (
    "document",
    "collection",
    "report",
    "hub_report",
    "intake",
    "schedule_create",
    "schedule_recipient",
    "schedule_password",
    "schedule_cron",
    "breakglass_release",
    "breakglass_reissue",
    "public_document_verify",
    "public_report_verify",
    "public_intake_verify",
    "admin_create",
    "admin_update",
    "admin_bootstrap",
    "cli_admin",
    "demo_login",
    "demo_share",
    "demo_schedule",
    "recovery_prepare",
    "archive_wrap",
    "archive_unwrap",
    "signup",
    "password_reset",
    "password_change",
    "account_recover",
    "invite_registration",
)


@dataclass
class MintObservation:
    kdf_calls: int = 0
    expected_kdf_calls: int = 0
    hasher_threads: list[int] = field(default_factory=list)
    loop_thread: int = 0
    default_executor_submissions: int = 0
    kdf_under_domain_lock: int = 0
    family_keys: list[uuid.UUID | None] = field(default_factory=list)
    expected_family_keys: list[uuid.UUID | None] = field(default_factory=list)
    status: int | None = None
    retry_after: str | None = None
    new_rows: int = 0


class AdmittingLeaseEngine:
    """The explicitly named process-only SQLite adapter: PostgreSQL-shaped, it admits every
    family lease and records the key, so the real family path runs without a PG store.
    Real exclusion is proven only by the PG counterparts."""

    class _Dialect:
        name = "postgresql"

    def __init__(self, observation: MintObservation) -> None:
        self.dialect = self._Dialect()
        self.observation = observation

    async def connect(self):
        observation = self.observation

        class Transaction:
            is_active = True

            async def rollback(self):
                return None

        class Connection:
            invalidated = False

            async def begin(self):
                return Transaction()

            async def scalar(self, statement, parameters):
                key = parameters["key"]
                if key.startswith("dm_kdf:"):
                    observation.family_keys.append(uuid.UUID(key.split(":", 1)[1]))
                return True

            async def execute(self, statement):
                return None

            async def close(self):
                return None

            async def invalidate(self):
                self.invalidated = True

        return Connection()


class MintCases:
    """Drives the actual entry and observes the real seams: ``_owned_kdf`` entries, the
    synchronous hash/verify/derive primitives' threads, default-executor use, family keys
    and whether any session held a family crypto lock while KDF work was admitted."""

    def __init__(self, client, monkeypatch) -> None:
        self.client, self.monkeypatch = client, monkeypatch

    def _install(self, observation: MintObservation) -> None:
        import sys
        import threading

        from sqlalchemy import event
        from sqlalchemy.orm import Session

        from app.export import archive_crypto
        from app.security import locks, passwords
        from app.services import cost_admission

        patch = self.monkeypatch
        observation.loop_thread = threading.get_ident()
        locked: set[Any] = set()

        def alias(original, replacement):
            for name, module in tuple(sys.modules.items()):
                if name.startswith(MODULE_PREFIXES) and module is not None:
                    for key, value in tuple(vars(module).items()):
                        if value is original:
                            patch.setattr(module, key, replacement)

        engine = AdmittingLeaseEngine(observation)
        real_engine = cost_admission.family_kdf_engine
        alias(real_engine, lambda session: engine)

        real_lock = locks.acquire_family_crypto_lock

        async def tracked_lock(session, family_id, **kwargs):
            got = await real_lock(session, family_id, **kwargs)
            if got:
                locked.add(session.sync_session)
            return got

        alias(real_lock, tracked_lock)

        def ended(session, transaction):
            if transaction.parent is None:
                locked.discard(session)

        event.listen(Session, "after_transaction_end", ended)
        self._cleanup = lambda: event.remove(Session, "after_transaction_end", ended)

        real_owned = cost_admission._owned_kdf

        async def owned(operation, family_id, engine_, reservation):
            observation.kdf_calls += 1
            if locked:
                observation.kdf_under_domain_lock += 1
            return await real_owned(operation, family_id, engine_, reservation)

        patch.setattr(cost_admission, "_owned_kdf", owned)

        def primitive(fn):
            def observed(*args, **kwargs):
                ident = threading.get_ident()
                observation.hasher_threads.append(ident)
                if (
                    ident != observation.loop_thread
                    and not threading.current_thread().name.startswith("security-kdf")
                ):
                    observation.default_executor_submissions += 1
                return fn(*args, **kwargs)

            return observed

        # Patched at every alias (share_link imports them as _hash_secret/_verify_secret).
        from app.security import recovery

        for fn in (
            passwords.hash_password,
            passwords.verify_password,
            archive_crypto._derive,
            recovery._derive_key,
        ):
            alias(fn, primitive(fn))

    async def _rows(self) -> int:
        from sqlalchemy import func

        import app.db as _appdb
        from app.models.audit import AuditLog
        from app.models.document import DocumentShareLink
        from app.models.intake import IntakeLink
        from app.models.report import ProfileShareLink, ReportSchedule

        async with _appdb.SessionLocal() as session:
            total = 0
            for model in (
                DocumentShareLink,
                ProfileShareLink,
                IntakeLink,
                ReportSchedule,
                AuditLog,
            ):
                total += await session.scalar(select(func.count()).select_from(model))
            return total

    async def run(self, entry: str, *, saturated: bool) -> MintObservation:
        import contextlib
        import threading

        from app.services import cost_admission

        driver = MINT_DRIVEN[entry]
        client = self.client
        token, family_id, member_id = await _ctx(client, f"mint-{entry}-{saturated}@example.com")
        setup = await driver.setup(client, token, family_id, member_id)
        observation = MintObservation()
        family = uuid.UUID(family_id)
        observation.expected_kdf_calls = driver.kdf_calls
        observation.expected_family_keys = [
            None if driver.process_only else family
        ] * driver.kdf_calls
        if driver.process_only:
            observation.expected_family_keys = []
        self._install(observation)
        before = await self._rows()
        held: list[Any] = []
        stop = threading.Event()
        try:
            if saturated:
                loop = asyncio.get_running_loop()
                for _ in range(2):
                    entered = asyncio.Event()

                    def hold(entered=entered):
                        loop.call_soon_threadsafe(entered.set)
                        stop.wait(30)

                    held.append(asyncio.create_task(cost_admission.run_kdf(hold)))
                    await asyncio.wait_for(entered.wait(), 10)
                observation.kdf_calls -= 2  # the two holders are not the entry's own work
            response = await driver.act(client, token, family_id, member_id, setup)
            if response is not None:
                observation.status = response.status_code
                observation.retry_after = response.headers.get("retry-after")
        finally:
            stop.set()
            with contextlib.suppress(Exception):
                await asyncio.gather(*held)
            getattr(self, "_cleanup", lambda: None)()
        observation.new_rows = await self._rows() - before
        return observation


@dataclass(frozen=True)
class MintDriver:
    setup: Callable[..., Awaitable[Any]]
    act: Callable[..., Awaitable[Any]]
    kdf_calls: int
    #: Process-only admission (the family does not exist yet / is not known to the caller).
    process_only: bool = False


async def _no_setup(client, token, family_id, member_id):
    return None


async def _upload_document(client, token, family_id, member_id):
    response = await _upload_bytes(
        client, token, family_id, member_id, "synthetic.txt", b"Weight 70 kg", "text/plain"
    )
    assert response.status_code == 201, response.text
    return response.json()[0]["id"]


async def _make_collection(client, token, family_id, member_id):
    response = await client.post(
        f"/families/{family_id}/collections",
        files={"files": ("synthetic.txt", b"Weight 70 kg", "text/plain")},
        data={"member_id": member_id, "name": "Synthetic collection"},
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _document_link(client, token, family_id, member_id, document_id):
    return await client.post(
        f"/families/{family_id}/documents/{document_id}/share-links",
        json={"expires_in_days": 1, "password_protect": True},
        headers=_auth(token),
    )


async def _collection_link(client, token, family_id, member_id, collection_id):
    return await client.post(
        f"/families/{family_id}/collections/{collection_id}/share-links",
        json={"expires_in_days": 1, "password_protect": True},
        headers=_auth(token),
    )


async def _report_link(client, token, family_id, member_id, _setup):
    return await mint_report_link(
        client,
        family_id,
        member_id,
        {"sections": ["profile"], "password_protect": True},
        _auth(token),
    )


async def _intake_link(client, token, family_id, member_id, _setup):
    return await client.post(
        f"/families/{family_id}/members/{member_id}/intake-links",
        json={"expires_in_days": 1, "password_protect": True},
        headers=_auth(token),
    )


async def _template(client, token, family_id, member_id):
    response = await reviewed_template(
        client,
        family_id,
        {"member_id": member_id, "name": "Weekly summary", "sections": ["profile"]},
        _auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _schedule_create(client, token, family_id, member_id, template_id):
    return await client.post(
        f"/families/{family_id}/report-schedules",
        json={
            "template_id": template_id,
            "recipient_email": "recipient@example.com",
            "cadence": "weekly",
            "shows_password": True,
        },
        headers=_auth(token),
    )


async def _existing_schedule(client, token, family_id, member_id):
    template_id = await _template(client, token, family_id, member_id)
    created = await _schedule_create(client, token, family_id, member_id, template_id)
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _schedule_password(client, token, family_id, member_id, schedule_id):
    return await client.post(
        f"/families/{family_id}/report-schedules/{schedule_id}/password", headers=_auth(token)
    )


async def _schedule_cron(client, token, family_id, member_id, schedule_id):
    import app.db as _appdb
    from app.models.report import ReportSchedule
    from app.services.report_schedule import send_due_report_schedules

    async with _appdb.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        schedule.next_run_at = FIXED_NOW - datetime.timedelta(days=30)
        await session.commit()
        await send_due_report_schedules(session)
        await session.commit()
    return None


async def _protected_document_link(client, token, family_id, member_id):
    document_id = await _upload_document(client, token, family_id, member_id)
    link = await _document_link(client, token, family_id, member_id, document_id)
    assert link.status_code == 201, link.text
    return link.json()


async def _protected_report_link(client, token, family_id, member_id):
    link = await _report_link(client, token, family_id, member_id, None)
    assert link.status_code == 201, link.text
    return link.json()


async def _protected_intake_link(client, token, family_id, member_id):
    link = await _intake_link(client, token, family_id, member_id, None)
    assert link.status_code == 201, link.text
    return link.json()


def _raw(url: str) -> str:
    from tests.capability_helpers import link_token

    return link_token(url)


async def _verify_document(client, token, family_id, member_id, link):
    return await document_content(client, _raw(link["url"]), password=link["password"])


async def _verify_report(client, token, family_id, member_id, link):
    return await report_content(client, _raw(link["url"]), password=link["password"])


async def _verify_intake(client, token, family_id, member_id, link):
    return await intake_catalog(client, _raw(link["url"]), password=link["password"])


async def _archive_proof(client, token, family_id, member_id):
    # Recent-auth proof is its own password verification, so it is set up BEFORE the observer.
    from tests.recent_auth_cases import proof_headers

    return await proof_headers(client, _auth(token), family_id)


async def _archive_wrap(client, token, family_id, member_id, proof):
    """The real archive route with a passphrase: the one admitted derive, then the ZIP build."""
    return await client.get(
        f"/families/{family_id}/archive",
        headers={**proof, "X-Archive-Passphrase": "archive-phrase-1"},
    )


async def _wrapped_archive(client, token, family_id, member_id):
    import io

    from app.export import archive_crypto

    wrapped = io.BytesIO()
    archive_crypto.wrap_stream(io.BytesIO(b"PK synthetic"), wrapped, "passphrase")  # sync utility
    return wrapped.getvalue()


async def _archive_unwrap(client, token, family_id, member_id, wrapped):
    import io

    import app.db as _appdb
    from app.api import data

    plain = io.BytesIO()
    async with _appdb.SessionLocal() as session:
        await data._unwrap_admitted(
            session, uuid.UUID(family_id), io.BytesIO(wrapped), plain, "passphrase"
        )
    assert plain.getvalue() == b"PK synthetic"
    return None


async def _signup(client, token, family_id, member_id, _setup):
    from tests.account_acceptance import valid_acceptance

    return await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": f"mint-signup-{uuid.uuid4().hex}@example.com",
            "password": "correct horse battery staple",
            "display_name": "Synthetic",
            "family_name": "Synthetic unit",
            "country": "GB",
        },
    )


MINT_DRIVEN: dict[str, MintDriver] = {
    "document": MintDriver(_upload_document, _document_link, 1),
    "collection": MintDriver(_make_collection, _collection_link, 1),
    "report": MintDriver(_no_setup, _report_link, 1),
    "intake": MintDriver(_no_setup, _intake_link, 1),
    "schedule_create": MintDriver(_template, _schedule_create, 1),
    "schedule_password": MintDriver(_existing_schedule, _schedule_password, 1),
    "schedule_cron": MintDriver(_existing_schedule, _schedule_cron, 0),
    "public_document_verify": MintDriver(_protected_document_link, _verify_document, 1),
    "public_report_verify": MintDriver(_protected_report_link, _verify_report, 1),
    "public_intake_verify": MintDriver(_protected_intake_link, _verify_intake, 1),
    "archive_wrap": MintDriver(_archive_proof, _archive_wrap, 1),
    "archive_unwrap": MintDriver(_wrapped_archive, _archive_unwrap, 1),
    # The account password hash plus the recovery-wrap derivation for the new family.
    "signup": MintDriver(_no_setup, _signup, 2, process_only=True),
}

#: Entries whose hashing is owned by another stream's accepted wrapper (auth,
#: recovery, operators, demo seed) or that are passwordless by design; they stay in
#: MINT_ENTRIES and are held by the callsite inventory plus their own suites.
MINT_INVENTORY_ONLY = tuple(entry for entry in MINT_ENTRIES if entry not in MINT_DRIVEN)


#: Entries that create a stored row on success (saturation must create none).
MINT_EFFECT_ENTRIES = (
    "document",
    "collection",
    "report",
    "intake",
    "schedule_create",
    "schedule_password",
)
