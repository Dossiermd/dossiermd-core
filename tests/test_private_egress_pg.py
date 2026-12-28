"""Real source SHARE/UPDATE and family freezes, with both release orderings.

Requires migrated PostgreSQL and the pg_race harness.
No SQLite result is evidence of these blocking edges.
"""

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models.document import Document
from app.models.record import MedicalRecord
from app.models.share import SharedRecord
from app.security.envelope import FamilyCipher
from tests.capability_client import (
    HANDLE,
    document_content,
    document_meta,
    open_capability,
    read_page,
    report_content,
    report_meta,
)
from tests.connection_code_support import current_for
from tests.policy_assertions import is_name, row_of
from tests.private_egress_helpers import prepare_egress_case
from tests.record_share_helpers import read_share
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture

# Report mints bind the validated session.
pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("enforced_mode", "patient_hsm", "hub_copies"),
]
_actor = ContextVar("private_release_racer", default=None)


@dataclass(frozen=True)
class _Public:
    """A public report/document capability (fragment token -> opened handle). A
    ``handle`` is a reader that opened the link earlier and acts later."""

    purpose: str
    token: str
    handle: str | None = None


@dataclass(frozen=True)
class _Share:
    """A record share the recipient reads through the sharing service."""

    recipient_id: uuid.UUID
    shared_id: uuid.UUID


def _public(kind: str, token: str) -> _Public:
    return _Public("report" if kind == "report" else "document", token)


async def _held(client, target):  # type: ignore[no-untyped-def]
    """Open ``target`` now for a read inside the race; a link already retired by setup
    stays unopened (its later read is a fresh open, refused with the uniform 404)."""
    if not isinstance(target, _Public):
        return target
    opened = await open_capability(client, target.purpose, target.token)
    if opened.status_code != 200:
        assert opened.status_code == 404, opened.text
        return target
    return _Public(target.purpose, target.token, opened.json()["handle"])


async def _read(client, target, headers=None, *, meta=False):  # type: ignore[no-untyped-def]
    """A session route by path, or a public capability: a held handle acts directly, else a
    fresh open then the action (the uniform 404 when the open is refused)."""
    if isinstance(target, _Share):
        return await read_share(target.recipient_id, target.shared_id)
    if not isinstance(target, _Public):
        return await client.get(target + ("/meta" if meta else ""), headers=headers)
    if target.handle is not None:
        if not meta:
            return await read_page(client, target.purpose, target.handle)
        return await client.post(
            f"/capabilities/{target.purpose}/meta", json={}, headers={HANDLE: target.handle}
        )
    if target.purpose == "report":
        return await (report_meta if meta else report_content)(client, target.token)
    return await (document_meta if meta else document_content)(client, target.token)


@dataclass
class PrivateRaceResult:
    blocking_edge_observed: bool
    status: int
    forbidden_decrypts: int
    new_links: int
    recipient_wrap_present: bool
    email_sends: int
    final_private: bool
    next_status: int


# The link mints that prove sharing between two checks (``preflight_then_prepare``).
PROVEN_TWICE = frozenset({"document_mint", "collection_mint", "report_mint"})


async def run_private_release_race(
    pg_race,
    pg_client,
    monkeypatch,
    *,
    operation,
    mutation,
    privacy_first,
    source_kind="medical_records",
):
    family = (
        "connected"
        if operation.startswith("connected")
        else "collection"
        if operation.startswith("collection")
        else "document"
        if operation.startswith("document")
        else "report"
    )
    case = await prepare_egress_case(pg_client, operation=family + "_mint", state="public")
    case.body.pop("recipient_email", None)
    if family != "connected":
        case.body["password_protect"] = False
    source_model = Document if family in {"document", "collection"} else MedicalRecord
    assert source_kind == source_model.__tablename__
    source_id = case.source_id
    if family == "collection":
        async with db.SessionLocal() as session:
            source_id = await session.scalar(
                select(Document.id)
                .where(Document.collection_id == case.source_id)
                .order_by(Document.id)
            )
    # Every read/dispatch races an already committed capability. Mint races create a new one.
    created = await case.invoke()
    assert created.status_code == 201, created.text
    payload = created.json()
    shared_id = uuid.UUID(payload["id"])
    if family == "connected":
        url = _Share(case.recipient_id, shared_id)
        read_headers = {"Authorization": f"Bearer {case.recipient_token}"}
        if operation == "connected_mint":
            # Retire only this setup copy; manual deliberate reshare is permitted.
            await pg_client.post(
                f"/families/{case.family_id}/shares/{shared_id}/revoke",
                headers={"Authorization": f"Bearer {case.token}"},
            )
    else:
        url = _public(family, payload["token"])
        read_headers = {}
    held = await _held(pg_client, url)
    before = await case.snapshot()
    live_before = await case.live_capabilities()
    first = "mutation" if privacy_first else "operation"
    release, locked = asyncio.Event(), asyncio.Event()
    started = {key: asyncio.Event() for key in ("operation", "mutation")}
    pids, decrypts = {}, []
    originals = {name: getattr(AsyncSession, name) for name in ("scalar", "execute")}

    def traced(name):
        async def call(session, statement, *args, **kwargs):
            actor = _actor.get()
            if actor:
                # Every call: a request may end its pre-check transaction (the report mint does,
                # before its Redis admission) and resume on another pooled backend, so the pid is
                # the backend issuing THIS statement — the one that waits or holds below.
                pids[actor] = await originals["scalar"](session, text("SELECT pg_backend_pid()"))
                started[actor].set()
            value = await originals[name](session, statement, *args, **kwargs)
            lock = getattr(statement, "_for_update_arg", None)
            if (
                actor == first
                and lock is not None
                and any(
                    getattr(table, "name", None) == source_model.__tablename__
                    for table in statement.get_final_froms()
                )
                and not locked.is_set()
            ):
                locked.set()
                await release.wait()
            return value

        return call

    for name in originals:
        monkeypatch.setattr(AsyncSession, name, traced(name))
    # Application metadata writers serialize at the complete family freeze even when they
    # do not issue a separate source-row SELECT FOR UPDATE. Raw writers use the source edge.
    import sys

    from app.services import private_egress

    freeze = private_egress.lock_source_egress_families

    async def frozen(session, **kwargs):
        result = await freeze(session, **kwargs)
        if (
            _actor.get() == "mutation"
            and first == "mutation"
            and mutation != "raw_private"
            and not locked.is_set()
        ):
            pids["mutation"] = await originals["scalar"](session, text("SELECT pg_backend_pid()"))
            locked.set()
            await release.wait()
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "lock_source_egress_families", None) is freeze
        ):
            monkeypatch.setattr(module, "lock_source_egress_families", frozen)
    decrypt = FamilyCipher.decrypt

    def counted(cipher, *args, **kwargs):
        if _actor.get() == "operation" and not is_name(kwargs.get("context")):
            decrypts.append(kwargs.get("context"))
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", counted)

    async def operate():
        if first != "operation":
            await locked.wait()
        token = _actor.set("operation")
        try:
            if operation.endswith("mint"):
                return await case.invoke()
            if operation == "report_print":
                return await pg_client.get(
                    f"/families/{case.family_id}/members/{case.member_id}/report",
                    params={"sections": "records"},
                    headers={"Authorization": f"Bearer {case.token}"},
                )
            if operation == "connected_history":
                return await pg_client.get(
                    f"/families/{case.recipient_id}/family-history", headers=read_headers
                )
            return await _read(pg_client, held, read_headers, meta=operation.endswith("meta"))
        finally:
            _actor.reset(token)

    async def mutate():
        if first != "mutation":
            await locked.wait()
        token = _actor.set("mutation")
        try:
            if mutation == "delete" or (
                source_model is MedicalRecord and mutation in {"private", "hereditary_off"}
            ):
                path = f"/families/{case.family_id}/{'documents' if source_model is Document else 'records'}/{source_id}"
                headers = {"Authorization": f"Bearer {case.token}"}
                if mutation == "delete":
                    response = await pg_client.delete(path, headers=headers)
                    assert response.status_code == 204, response.text
                else:
                    response = await pg_client.patch(
                        path,
                        headers=headers,
                        json={"is_hereditary": False}
                        if mutation == "hereditary_off"
                        else {"exclude_from_processing": True},
                    )
                    assert response.status_code == 200, response.text
            else:
                async with pg_race.participant("raw-source") as participant:
                    session = participant.session
                    await session.execute(
                        select(source_model.id)
                        .where(source_model.id == source_id)
                        .with_for_update()
                    )
                    await session.execute(
                        update(source_model)
                        .where(source_model.id == source_id)
                        .values(exclude_from_processing=True)
                    )
                    await session.commit()
        finally:
            _actor.reset(token)

    async def witness():
        await locked.wait()
        other = "operation" if privacy_first else "mutation"
        await started[other].wait()
        await pg_race.assert_blocked(lambda: pids[other], lambda: pids[first])
        release.set()

    response, _, _ = await pg_race.run(operate, mutate, witness)
    after = await case.snapshot()
    old_read = await _read(pg_client, url, read_headers)
    assert old_read.status_code == 404
    if isinstance(held, _Public):
        # The handle opened before the change is retired too.
        assert (await _read(pg_client, held)).status_code == 404
    deliberate_after_change = privacy_first and (
        (operation == "connected_mint" and mutation == "hereditary_off")
        or (operation == "collection_mint" and mutation == "delete")
    )
    # A link mint checks, releases its locks for the sharing proof, then checks again
    # (``preflight_then_prepare``). A change queued behind its first check can land before
    # the second, and the mint then answers as if the change came first. Deleting a PUBLIC
    # collection child is not a privacy bit, so that order may leave a deliberate fresh link.
    may_land_between = not privacy_first and operation in PROVEN_TWICE
    fresh_between = (
        may_land_between
        and operation == "collection_mint"
        and mutation == "delete"
        and response.status_code == 201
    )
    if operation.endswith("mint") and response.status_code == 201:
        minted = response.json()
        shared_id = uuid.UUID(minted["id"])
        url = (
            _Share(case.recipient_id, shared_id)
            if family == "connected"
            else _public(family, minted["token"])
        )
    next_read = await _read(pg_client, url, read_headers)
    async with pg_race.observer() as session:
        row = await session.get(source_model, source_id)
        share = await session.get(SharedRecord, shared_id) if family == "connected" else None
        private = (
            row is None
            or row.exclude_from_processing
            or (mutation == "hereditary_off" and not row.is_hereditary)
        )
        wrap = share is not None and share.cek_wrapped_recipient is not None
    if fresh_between:
        assert private and next_read.status_code in (200, 404)
    else:
        assert private and next_read.status_code == (200 if deliberate_after_change else 404)
    if privacy_first:
        if operation == "report_print":
            assert response.status_code == 200 and response.json()["records"] == []
        elif operation == "connected_history":
            assert response.status_code == 200 and response.json()["entries"] == []
        elif operation == "connected_mint" and mutation == "hereditary_off":
            assert response.status_code == 201, response.text
        elif operation == "collection_mint" and mutation == "delete":
            # The old capability is retired. A deliberate new capability contains only
            # the remaining public child; deleting a public original is not a privacy bit.
            assert response.status_code == 201, response.text
        else:
            assert response.status_code == (
                409 if operation.endswith("mint") and mutation != "delete" else 404
            ), response.text
        if not deliberate_after_change:
            assert not decrypts
    elif operation.endswith("mint"):
        # The mint commits, then its notification re-checks the source under a fresh egress
        # fence. A privacy change queued behind the mint lands between the two: the capability
        # is retired and the mint answers the uniform 404 (never a link to private data).
        # A change landing between the mint's two checks refuses it outright (409).
        allowed = (201, 404, 409) if may_land_between and mutation != "delete" else (201, 404)
        assert response.status_code in allowed, response.text
        if response.status_code == 409:
            assert response.json()["detail"]["code"] == "private_source"
            assert await case.live_capabilities() <= live_before
        if response.status_code == 404:
            # The 404 is only honest if the capability the mint committed was retired.
            assert await case.live_capabilities() <= live_before
    else:
        assert response.status_code == 200, response.text
    return PrivateRaceResult(
        True,
        response.status_code,
        len(decrypts),
        after[0] + after[1] - before[0] - before[1],
        wrap,
        0,
        bool(private),
        next_read.status_code,
    )


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("mutation", ["private", "raw_private", "delete"])
@pytest.mark.parametrize(
    "operation,source_kind",
    [
        ("document_mint", "documents"),
        ("document_read", "documents"),
        ("document_meta", "documents"),
        ("collection_mint", "documents"),
        ("collection_read", "documents"),
        ("collection_meta", "documents"),
        ("report_mint", "medical_records"),
        ("report_read", "medical_records"),
        ("report_meta", "medical_records"),
        ("report_print", "medical_records"),
    ],
)
async def test_public_release_serializes(
    pg_race,
    pg_client,
    monkeypatch,
    frozen_app_clock,
    operation,
    source_kind,
    mutation,
    privacy_first,
):
    result = await run_private_release_race(
        pg_race,
        pg_client,
        monkeypatch,
        operation=operation,
        source_kind=source_kind,
        mutation=mutation,
        privacy_first=privacy_first,
    )
    fresh = operation == "collection_mint" and mutation == "delete"
    # Mint first, the delete can still land between the mint's two checks (PROVEN_TWICE).
    expected = {200} if privacy_first and fresh else {200, 404} if fresh else {404}
    assert result.blocking_edge_observed and result.next_status in expected


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("mutation", ["private", "hereditary_off", "raw_private"])
@pytest.mark.parametrize("operation", ["connected_read", "connected_history", "connected_mint"])
async def test_connected_release_serializes(
    pg_race, pg_client, monkeypatch, frozen_app_clock, operation, mutation, privacy_first
):
    result = await run_private_release_race(
        pg_race,
        pg_client,
        monkeypatch,
        operation=operation,
        mutation=mutation,
        privacy_first=privacy_first,
    )
    deliberate = privacy_first and operation == "connected_mint" and mutation == "hereditary_off"
    assert result.blocking_edge_observed
    assert result.recipient_wrap_present is deliberate
    assert result.next_status == (200 if deliberate else 404)


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("kind", ["document", "report"])
@pytest.mark.parametrize("mutation", ["private", "delete"])
async def test_dispatch_guard_holds_source_lock_through_transport(
    pg_race, pg_client, monkeypatch, mail, frozen_app_clock, privacy_first, kind, mutation
):
    """An admitted send uses a fresh transaction; no creation/request session survives."""
    from app.services import email
    from app.services.private_egress import capability_egress_guard

    case = await prepare_egress_case(pg_client, operation=kind + "_mint", state="public")
    case.body.pop("recipient_email", None)
    case.body["password_protect"] = False
    response = await case.invoke()
    assert response.status_code == 201
    payload = response.json()
    model = Document if kind == "document" else MedicalRecord
    first = "mutation" if privacy_first else "operation"
    entered, release = asyncio.Event(), asyncio.Event()
    started = {key: asyncio.Event() for key in ("operation", "mutation")}
    pids = {}
    calls = []
    originals = {name: getattr(AsyncSession, name) for name in ("execute", "scalar")}

    def traced(name):
        async def call(session, statement, *args, **kwargs):
            actor = _actor.get()
            if actor:
                # Every call: a request may end its pre-check transaction (the report mint does,
                # before its Redis admission) and resume on another pooled backend, so the pid is
                # the backend issuing THIS statement — the one that waits or holds below.
                pids[actor] = await originals["scalar"](session, text("SELECT pg_backend_pid()"))
                started[actor].set()
            result = await originals[name](session, statement, *args, **kwargs)
            if (
                actor == first == "mutation"
                and getattr(statement, "_for_update_arg", None) is not None
                and any(
                    getattr(table, "name", None) == model.__tablename__
                    for table in statement.get_final_froms()
                )
                and not entered.is_set()
            ):
                entered.set()
                await release.wait()
            return result

        return call

    for name in originals:
        monkeypatch.setattr(AsyncSession, name, traced(name))
    mark = email.mark_email_body

    async def body(reservation):
        calls.append(True)
        if not privacy_first:
            entered.set()
            await release.wait()
        return await mark(reservation)

    monkeypatch.setattr(email, "mark_email_body", body)

    async def send():
        if privacy_first:
            await entered.wait()
        token = _actor.set("operation")
        try:
            return await email.send_link_email(
                to="recipient@example.com",
                subject="Shared item",
                intro="Open your shared item",
                url=payload["url"],
                password_protected=False,
                family_id=case.family_id,
                user_id=case.user_id,
                egress_guard=capability_egress_guard(
                    kind=kind,
                    link_id=uuid.UUID(payload["id"]),
                    family_id=case.family_id,
                    creator_id=case.user_id,
                ),
            )
        finally:
            _actor.reset(token)

    async def mutate():
        if not privacy_first:
            await entered.wait()
        token = _actor.set("mutation")
        try:
            async with pg_race.participant("dispatch-source") as participant:
                await participant.session.execute(
                    select(model.id).where(model.id == case.source_id).with_for_update()
                )
                if mutation == "delete":
                    from sqlalchemy import delete

                    await participant.session.execute(
                        delete(model).where(model.id == case.source_id)
                    )
                else:
                    await participant.session.execute(
                        update(model)
                        .where(model.id == case.source_id)
                        .values(exclude_from_processing=True)
                    )
                await participant.session.commit()
        finally:
            _actor.reset(token)

    async def witness():
        await entered.wait()
        other = "operation" if privacy_first else "mutation"
        await started[other].wait()
        await pg_race.assert_blocked(lambda: pids[other], lambda: pids[first])
        release.set()

    sent, _, _ = await pg_race.run(send, mutate, witness)
    assert sent is (not privacy_first)
    assert len(calls) == int(not privacy_first)
    await mail.flush()
    assert len(mail.to("recipient@example.com")) == int(not privacy_first)
    # Started-before-revocation mail may finish; it does not authorize a future read.
    assert (await _read(pg_client, _public(kind, payload["token"]), meta=True)).status_code == 404


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize(
    "source_kind",
    ["cycle_logs", "supplements", "lab_panels", "treatment_cycles", "calendar_events"],
)
async def test_derived_report_source_release_serializes(
    pg_race, pg_client, monkeypatch, frozen_app_clock, privacy_first, source_kind
):
    """Each real report/hub reader competes with its own mutation API (retained event: raw marker)."""
    from app.models import Base
    from app.services import report_share
    from tests.private_egress_helpers import prepare_report_source_case

    monkeypatch.setattr(report_share, "_now", lambda: frozen_app_clock)
    case = await prepare_report_source_case(
        pg_client, kind=source_kind, state="public", today=frozen_app_clock.date()
    )
    table = Base.metadata.tables[
        source_kind
    ]  # closed test fixture branch, never a production request
    first = "mutation" if privacy_first else "operation"
    entered, release = asyncio.Event(), asyncio.Event()
    started = {key: asyncio.Event() for key in ("operation", "mutation")}
    pids, contexts = {}, []
    originals = {name: getattr(AsyncSession, name) for name in ("scalar", "execute", "commit")}

    def traced(name):
        async def call(session, statement, *args, **kwargs):
            actor = _actor.get()
            if actor:
                # Every call: a request may end its pre-check transaction (the report mint does,
                # before its Redis admission) and resume on another pooled backend, so the pid is
                # the backend issuing THIS statement — the one that waits or holds below.
                pids[actor] = await originals["scalar"](session, text("SELECT pg_backend_pid()"))
                started[actor].set()
            value = await originals[name](session, statement, *args, **kwargs)
            if (
                actor == first == "operation"
                and not entered.is_set()
                and getattr(statement, "_for_update_arg", None) is not None
            ):
                params = statement.compile().params.values()
                if case.ids[0] in params and any(
                    getattr(source, "name", None) == source_kind
                    for source in statement.get_final_froms()
                ):
                    entered.set()
                    await release.wait()
            return value

        return call

    for name in ("scalar", "execute"):
        monkeypatch.setattr(AsyncSession, name, traced(name))
    import sys

    from app.services import private_egress

    freeze = private_egress.lock_source_egress_families

    async def frozen(session, **kwargs):
        # The complete family freeze is the reader's lock edge now: rendezvous there
        # as well as on a source-row lock.
        result = await freeze(session, **kwargs)
        if _actor.get() == first == "operation" and not entered.is_set():
            entered.set()
            await release.wait()
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "lock_source_egress_families", None) is freeze
        ):
            monkeypatch.setattr(module, "lock_source_egress_families", frozen)

    async def committing(session):
        if first == _actor.get() == "mutation" and not entered.is_set():
            await session.flush()
            if await originals["scalar"](
                session, select(table.c.exclude_from_processing).where(table.c.id == case.ids[0])
            ):
                pids["mutation"] = await originals["scalar"](
                    session, text("SELECT pg_backend_pid()")
                )
                entered.set()
                await release.wait()
        return await originals["commit"](session)

    monkeypatch.setattr(AsyncSession, "commit", committing)
    decrypt = FamilyCipher.decrypt

    def counted(cipher, *args, **kwargs):
        if _actor.get() == "operation":
            contexts.append(row_of(kwargs.get("context")))
        return decrypt(cipher, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", counted)

    async def read():
        if privacy_first:
            await entered.wait()
        token = _actor.set("operation")
        try:
            return await case.read()
        finally:
            _actor.reset(token)

    async def mutate():
        if not privacy_first:
            await entered.wait()
        token = _actor.set("mutation")
        try:
            await case.privatize()
        finally:
            _actor.reset(token)

    async def witness():
        await entered.wait()
        other = "operation" if privacy_first else "mutation"
        await started[other].wait()
        await pg_race.assert_blocked(lambda: pids[other], lambda: pids[first])
        release.set()

    response, _, _ = await pg_race.run(read, mutate, witness)
    if source_kind == "calendar_events" and response.status_code == 409:
        # The hub copy is reviewed first and then sealed; a change between the two refuses it.
        assert not privacy_first
        assert response.json()["detail"]["code"] == "report_changed"
    else:
        assert response.status_code == 200, response.text
        assert (case.contexts[0] in contexts) is (not privacy_first)
        assert case.contexts[1] in contexts
    contexts.clear()
    token = _actor.set("operation")
    try:
        assert (await case.read()).status_code == 200
    finally:
        _actor.reset(token)
    assert case.contexts[0] not in contexts and case.contexts[1] in contexts


async def _race_complete_freeze(
    pg_race, monkeypatch, *, first, operation, mutation, raw_insert=False
):
    """Exercise actual caller freezes, observing the losing backend in pg_blocking_pids."""
    import sys

    from app.services import private_egress

    entered, release = asyncio.Event(), asyncio.Event()
    started = {key: asyncio.Event() for key in ("operation", "mutation")}
    pids = {}
    freeze = private_egress.lock_source_egress_families
    if raw_insert:
        execute = AsyncSession.execute

        async def inserting(session, statement, *args, **kwargs):
            if _actor.get() == "mutation" and getattr(statement, "is_insert", False):
                pids["mutation"] = await session.scalar(text("SELECT pg_backend_pid()"))
                started["mutation"].set()
                result = await execute(session, statement, *args, **kwargs)
                if first == "mutation" and not entered.is_set():
                    entered.set()
                    await release.wait()
                return result
            return await execute(session, statement, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "execute", inserting)

    async def observed(session, **kwargs):
        actor = _actor.get()
        if actor and actor not in pids:
            pids[actor] = await session.scalar(text("SELECT pg_backend_pid()"))
            started[actor].set()
        result = await freeze(session, **kwargs)
        if actor == first and not entered.is_set():
            entered.set()
            await release.wait()
        return result

    for module in tuple(sys.modules.values()):
        if (
            module is not None
            and getattr(module, "__name__", "").startswith("app.")
            and getattr(module, "lock_source_egress_families", None) is freeze
        ):
            monkeypatch.setattr(module, "lock_source_egress_families", observed)

    async def run(name, fn):
        if name != first:
            await entered.wait()
        token = _actor.set(name)
        try:
            return await fn()
        finally:
            _actor.reset(token)

    async def witness():
        await entered.wait()
        other = "mutation" if first == "operation" else "operation"
        await started[other].wait()
        await pg_race.assert_blocked(lambda: pids[other], lambda: pids[first])
        release.set()

    result, _, _ = await pg_race.run(
        lambda: run("operation", operation), lambda: run("mutation", mutation), witness
    )
    return result


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("operation", ["mint", "read", "meta"])
@pytest.mark.parametrize(
    "mutation", ["insert", "raw_insert", "link", "raw_link", "unlink", "delete"]
)
async def test_collection_membership_serializes(
    pg_race, pg_client, monkeypatch, frozen_app_clock, privacy_first, operation, mutation
):
    from app.models.document import DocumentType, RecordDocumentLink, ScanStatus
    from app.security.principal import Principal
    from app.services.documents import UploadedFile, store_documents
    from tests.private_egress_helpers import source_row

    case = await prepare_egress_case(pg_client, operation="collection_mint", state="public")
    case.body.pop("recipient_email")
    case.body["password_protect"] = False
    initial = await case.invoke()
    assert initial.status_code == 201
    url = _Public("document", initial.json()["token"])
    held = await _held(pg_client, url)
    headers = {"Authorization": f"Bearer {case.token}"}
    async with db.SessionLocal() as session:
        parent = await source_row(
            session, "medical_records", case.family_id, case.member_id, exclude_from_processing=True
        )
        child = await session.scalar(
            select(Document.id)
            .where(Document.collection_id == case.source_id)
            .order_by(Document.id)
        )
        if mutation == "unlink":
            session.add(
                RecordDocumentLink(
                    family_id=case.family_id, record_id=parent, collection_id=case.source_id
                )
            )
        if mutation == "delete":
            await session.execute(
                update(Document).where(Document.id == child).values(exclude_from_processing=True)
            )
        await session.commit()

    async def read():
        return (
            await case.invoke()
            if operation == "mint"
            else await _read(pg_client, held, meta=operation == "meta")
        )

    async def change():
        if mutation == "insert":
            async with db.SessionLocal() as session:
                await store_documents(
                    session,
                    family_id=case.family_id,
                    member_id=case.member_id,
                    files=[UploadedFile("private.txt", "text/plain", b"private child")],
                    document_type=DocumentType.other,
                    document_date=None,
                    exclude_from_processing=True,
                    principal=Principal.user(str(case.user_id)),
                    scan_status=ScanStatus.clean,
                    collection_id=case.source_id,
                )
                await session.commit()
        elif mutation in {"raw_insert", "raw_link"}:
            async with db.SessionLocal() as session:
                if mutation == "raw_insert":
                    await source_row(
                        session,
                        "documents",
                        case.family_id,
                        case.member_id,
                        collection_id=case.source_id,
                        exclude_from_processing=True,
                    )
                else:
                    await session.execute(
                        RecordDocumentLink.__table__.insert().values(
                            id=uuid.uuid4(),
                            family_id=case.family_id,
                            record_id=parent,
                            collection_id=case.source_id,
                        )
                    )
                await session.commit()
        elif mutation == "link":
            response = await pg_client.post(
                f"/families/{case.family_id}/collections/{case.source_id}/links",
                headers=headers,
                json={"record_id": str(parent)},
            )
            assert response.status_code == 201, response.text
        else:
            path = (
                f"collections/{case.source_id}/links/{parent}"
                if mutation == "unlink"
                else f"documents/{child}"
            )
            response = await pg_client.delete(f"/families/{case.family_id}/{path}", headers=headers)
            assert response.status_code == 204, response.text

    if mutation in {"unlink", "delete"} and operation != "mint":
        # The setup privacy trigger already retired this token. Public resolution
        # rejects it before locking; no fictitious blocking edge is claimed here.
        if privacy_first:
            await change()
        assert (await read()).status_code == 404
        if not privacy_first:
            await change()
        assert (await _read(pg_client, url, meta=True)).status_code == 404
        return
    live_before = await case.live_capabilities()
    response = await _race_complete_freeze(
        pg_race,
        monkeypatch,
        first="mutation" if privacy_first else "operation",
        operation=read,
        mutation=change,
        raw_insert=mutation in {"raw_insert", "raw_link"},
    )
    denied_before = mutation in {"unlink", "delete"}
    # Removing a private child can permit a deliberate fresh link, never restore the old one.
    fresh_after_delete = mutation == "delete" and operation == "mint"
    expected = (
        201
        if fresh_after_delete
        else (409 if operation == "mint" else 404)
        if privacy_first or denied_before
        else 201
        if operation == "mint"
        else 200
    )
    if expected == 201 and not fresh_after_delete:
        # Operation first: the mint commits, then its notification re-checks the source under a
        # fresh fence. A queued privacy change landing between the two retires the new
        # capability and the mint answers the uniform 404 (never a link to private data).
        # The mint also checks twice around its sharing proof; a change landing between the
        # checks refuses it outright (409), exactly as when the change comes first.
        assert response.status_code in (201, 404, 409), response.text
        if response.status_code == 409:
            assert response.json()["detail"]["code"] == "private_source"
            assert await case.live_capabilities() <= live_before
        if response.status_code == 404:
            # The 404 is only honest if the capability the mint committed was retired.
            assert await case.live_capabilities() <= live_before
    elif response.status_code == 409 and fresh_after_delete:
        # The mint is several requests: with the private child still there at the first it is
        # refused, and with it gone before the check the link is a fresh one.
        assert not privacy_first
        assert response.json()["detail"]["code"] == "private_source"
    else:
        assert response.status_code == expected, response.text
    assert (await _read(pg_client, url, meta=True)).status_code == 404
    if operation == "mint" and response.status_code == 201 and not fresh_after_delete:
        minted = _Public("document", response.json()["token"])
        assert (await _read(pg_client, minted, meta=True)).status_code == 404


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("mutation", ["private", "hereditary_off"])
async def test_auto_propagation_serializes(
    pg_race, pg_client, monkeypatch, frozen_app_clock, privacy_first, mutation
):
    from app.security.principal import Principal
    from app.services.propagation import propagate_record
    from tests.test_propagation import _member

    case = await prepare_egress_case(pg_client, operation="connected_mint", state="public")
    headers = {"Authorization": f"Bearer {case.token}"}
    policy_url = f"/families/{case.family_id}/sharing-policy"
    assert (
        await pg_client.put(policy_url, headers=headers, json={"enabled": False})
    ).status_code == 200
    child = await _member(pg_client, case.token, str(case.family_id), "Child")
    relation = await pg_client.post(
        f"/families/{case.family_id}/relationships",
        headers=headers,
        json={
            "from_member_id": str(case.member_id),
            "to_member_id": child,
            "relation_type": "parent",
        },
    )
    assert relation.status_code == 201, relation.text
    made = await pg_client.post(
        f"/families/{case.family_id}/records",
        headers=headers,
        json={
            "member_id": child,
            "record_type": "condition",
            "title": "Private propagation source",
            "is_hereditary": True,
        },
    )
    assert made.status_code == 201, made.text
    source = uuid.UUID(made.json()["id"])
    assert (
        await pg_client.put(policy_url, headers=headers, json={"enabled": True})
    ).status_code == 200

    async def propagate():
        async with db.SessionLocal() as session:
            record = await session.get(MedicalRecord, source)
            created = await propagate_record(
                session, record, Principal.worker("propagation"), shared_by_user_id=case.user_id
            )
            ids = [row.id for row in created]
            await session.commit()
            return ids

    async def mutate():
        response = await pg_client.patch(
            f"/families/{case.family_id}/records/{source}",
            headers=headers,
            json={"exclude_from_processing": True}
            if mutation == "private"
            else {"is_hereditary": False},
        )
        assert response.status_code == 200, response.text

    created = await _race_complete_freeze(
        pg_race,
        monkeypatch,
        first="mutation" if privacy_first else "operation",
        operation=propagate,
        mutation=mutate,
    )
    assert len(created) == int(not privacy_first)
    async with pg_race.observer() as session:
        rows = list(
            await session.scalars(
                select(SharedRecord).where(SharedRecord.source_record_id == source)
            )
        )
        assert all(row.cek_wrapped_recipient is None for row in rows)
    # Automatic retries never recreate a recipient wrap after a restrictive transition.
    assert await propagate() == []


@pytest.mark.parametrize("privacy_first", [False, True])
@pytest.mark.parametrize("mutation", ["private", "delete"])
async def test_a_prepared_report_is_not_sent_once_its_source_is_private(
    pg_race, pg_client, monkeypatch, mail, frozen_app_clock, privacy_first, mutation
):
    import datetime

    from app.models.report import ProfileShareLink, ReportSchedule
    from app.services import report_schedule
    from tests.schedule_helpers import ready_to_send
    from tests.test_share_password_email import _schedule

    case = await prepare_egress_case(pg_client, operation="report_mint", state="public")
    made = await _schedule(pg_client, case.token, str(case.family_id), str(case.member_id))
    now = datetime.datetime(1999, 1, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        # The sweep takes every due schedule, and an earlier test's would be raced instead.
        await session.execute(update(ReportSchedule).values(active=False))
        await session.commit()
        schedule = await session.get(ReportSchedule, uuid.UUID(made["id"]))
        schedule.active, schedule.next_run_at = True, now
        await session.commit()
    await ready_to_send(
        pg_client, {"Authorization": f"Bearer {case.token}"}, str(case.family_id), made["id"]
    )

    async def send():
        async with db.SessionLocal() as session:
            return await report_schedule.send_due_report_schedules(session, now=now)

    async def mutate():
        path = f"/families/{case.family_id}/records/{case.source_id}"
        headers = {"Authorization": f"Bearer {case.token}"}
        response = (
            await pg_client.delete(path, headers=headers)
            if mutation == "delete"
            else await pg_client.patch(
                path, headers=headers, json={"exclude_from_processing": True}
            )
        )
        assert response.status_code == (204 if mutation == "delete" else 200), response.text

    sent = await _race_complete_freeze(
        pg_race,
        monkeypatch,
        first="mutation" if privacy_first else "operation",
        operation=send,
        mutation=mutate,
    )
    # The sweep claims the schedule under one freeze and checks the prepared copy under the next,
    # so a change that waited on the first stops the send too.
    assert sent == 0
    await mail.flush()
    async with db.SessionLocal() as session:
        links = await session.scalars(
            select(ProfileShareLink.id).where(ProfileShareLink.family_id == case.family_id)
        )
        assert list(links) == []


@pytest.mark.parametrize("privacy_first", [False, True])
async def test_delayed_breakglass_release_rechecks_committed_grant_revocation(
    pg_race, pg_client, monkeypatch, frozen_app_clock, patient_hsm, privacy_first
):
    import datetime

    from app.models.breakglass import BreakGlassRequest
    from app.models.report import ProfileShareLink
    from app.services.breakglass import resolve_request
    from tests.test_breakglass import _setup

    owner, family, member, recipient, other, connection = await _setup(pg_client, uuid.uuid4().hex)
    headers = {"Authorization": f"Bearer {owner}"}
    grant = await pg_client.post(
        f"/families/{family}/break-glass-grants",
        headers=headers,
        json={
            "member_id": member,
            "connection_id": connection,
            "sections": ["records"],
            "delay_hours": 0,
        },
    )
    assert grant.status_code == 201, grant.text
    request = await pg_client.post(
        f"/connections/{connection}/break-glass?family_id={other}",
        headers={"Authorization": f"Bearer {recipient}"},
        json={"member_id": member},
    )
    assert request.status_code == 201, request.text
    request_id = uuid.UUID(request.json()["id"])
    async with db.SessionLocal() as session:
        row = await session.get(BreakGlassRequest, request_id)
        row.veto_deadline = datetime.datetime(1999, 1, 1, tzinfo=datetime.UTC)
        await session.commit()

    async def release():
        async with db.SessionLocal() as session:
            row = await session.get(BreakGlassRequest, request_id)
            released = {}
            current = await resolve_request(
                session,
                req=row,
                current=await current_for(session, row.requested_by_user_id),
                released=released,
            )
            link_id = current.released_link_id
            await session.commit()
            return released[request_id].snapshot.token, link_id

    async def revoke():
        response = await pg_client.delete(
            f"/families/{family}/break-glass-grants/{grant.json()['id']}", headers=headers
        )
        assert response.status_code == 204, response.text

    # Grant configuration does not use the source family freeze. Exercise the
    # committed-before-recheck ordering, without claiming an advisory blocking edge.
    if privacy_first:
        async with db.SessionLocal() as session:
            stale = await session.get(BreakGlassRequest, request_id)
            await session.commit()
            await revoke()
            released = {}
            await resolve_request(
                session,
                req=stale,
                current=await current_for(session, stale.requested_by_user_id),
                released=released,
            )
            await session.commit()
            assert released == {}
            token = link_id = None
    else:
        token, link_id = await release()
        await revoke()
    assert bool(token) is (not privacy_first)
    if token:
        assert (await _read(pg_client, _Public("report", token), meta=True)).status_code == 404
        async with pg_race.observer() as session:
            assert (await session.get(ProfileShareLink, link_id)).revoked_at is not None


@pytest.mark.parametrize("privacy_first", [False, True])
async def test_raw_collection_insert_serializes_parent_privacy_and_latches(
    pg_race, pg_client, privacy_first
):
    from app.models.document import RecordDocumentLink
    from tests.private_egress_helpers import source_row

    case = await prepare_egress_case(pg_client, operation="collection_mint", state="public")
    async with db.SessionLocal() as session:
        parent_id = await source_row(
            session,
            "medical_records",
            case.family_id,
            case.member_id,
            exclude_from_processing=False,
        )
        session.add(
            RecordDocumentLink(
                family_id=case.family_id,
                record_id=parent_id,
                collection_id=case.source_id,
            )
        )
        await session.commit()
    first = "privacy" if privacy_first else "insert"
    held, release = asyncio.Event(), asyncio.Event()
    started = {name: asyncio.Event() for name in ("privacy", "insert")}
    pids = {}
    inserted = []

    async def run(name):
        if name != first:
            await held.wait()
        async with db.SessionLocal() as session:
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            started[name].set()
            if name == "privacy":
                # Raw parent update takes no family advisory lock; this must conflict
                # with the INSERT trigger's parent SHARE lock itself.
                await session.execute(
                    update(MedicalRecord)
                    .where(MedicalRecord.id == parent_id)
                    .values(exclude_from_processing=True)
                )
            else:
                inserted.append(
                    await source_row(
                        session,
                        "documents",
                        case.family_id,
                        case.member_id,
                        collection_id=case.source_id,
                        exclude_from_processing=False,
                        scan_status="clean",
                    )
                )
            if name == first:
                held.set()
                await release.wait()
            await session.commit()

    async def witness():
        await held.wait()
        other = "insert" if privacy_first else "privacy"
        await started[other].wait()
        await pg_race.assert_blocked(lambda: pids[other], lambda: pids[first])
        release.set()

    await pg_race.run(lambda: run("privacy"), lambda: run("insert"), witness)
    async with db.SessionLocal() as session:
        row = await session.get(Document, inserted[0])
        assert row.exclude_from_processing
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == parent_id)
            .values(exclude_from_processing=False)
        )
        await session.commit()
    case.body.pop("recipient_email", None)
    response = await case.invoke()
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "private_source"
