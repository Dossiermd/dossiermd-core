"""Real family-lock witnesses for intake reads, staged builds and artifact release."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import undefer

from app import db, deps
from app.api import intake as intake_api
from app.export import portable
from app.main import app
from app.models.export_job import ExportJob
from app.models.family import Membership
from app.security import locks
from app.services import export_jobs
from tests.test_intake import _auth
from tests.test_intake_egress_policy import intake_egress_case, queue_case_export, unpack_archive

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.security_foundation,
    pytest.mark.asyncio,
]
_name = ContextVar("intake_race_participant", default=None)
_session = ContextVar("intake_race_session", default=None)


@dataclass
class IntakeRaceResult:
    blocking_edge_observed: bool
    answer_decrypts: int
    released_answer_rows: int
    status: int
    final_role: str | None


async def run_intake_authority_race(
    pg_race, pg_client, monkeypatch, *, authority_change_first, operation, removal=False
):
    case = await intake_egress_case(pg_client, "member")
    job_id = None
    if operation == "archive_download":
        response = await pg_client.post(
            f"/families/{case.family_id}/exports",
            headers=case.egress_headers,
            json={"kind": "archive"},
        )
        assert response.status_code == 202, response.text
        assert response.json()["status"] == "ready", response.text
        import uuid

        job_id = uuid.UUID(response.json()["id"])
    elif operation == "archive_build":
        job_id = await queue_case_export(case, monkeypatch)

    winner, loser = ("change", "operation") if authority_change_first else ("operation", "change")
    checkpoint = pg_race.checkpoint("intake-first-family-lock")
    checkpoint.start.set()
    arriving = asyncio.Event()
    pids = {}
    real_lock = locks.acquire_family_crypto_lock
    real_read_lock = locks.acquire_family_crypto_read_lock
    witnessed = False
    status = None
    released = 0

    async def lock(session, family_id, *, archive_reader=False, _lock=real_lock, **kwargs):
        name = _name.get()
        if name == "operation" and not authority_change_first:
            if operation == "archive_build" and not archive_reader:
                # Admission and the collector both use independent sessions.
                # Identify the archive read by its call site, not session identity.
                return await real_lock(session, family_id, **kwargs)
            if operation == "archive_download" and session is _session.get():
                # Witness final publication, after metadata and receipt admission.
                return await real_lock(session, family_id, **kwargs)
        if name and family_id == case.family_id:
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            if name == loser:
                arriving.set()
        result = await _lock(session, family_id, **kwargs)
        if name == winner and family_id == case.family_id and not checkpoint.arrived.is_set():
            await checkpoint.pause()
        return result

    from app.api import data as data_api

    for module in (deps, intake_api, export_jobs, data_api, locks):
        monkeypatch.setattr(module, "acquire_family_crypto_lock", lock)

    async def read_lock(session, family_id):
        await lock(session, family_id, _lock=real_read_lock)

    monkeypatch.setattr(intake_api, "acquire_family_crypto_read_lock", read_lock)

    async def archive_lock(session, family_id, **kwargs):
        return await lock(session, family_id, archive_reader=True, **kwargs)

    monkeypatch.setattr(portable, "acquire_family_crypto_lock", archive_lock)

    async def session_override():
        session = _session.get()
        assert session is not None
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise

    monkeypatch.setitem(app.dependency_overrides, db.get_session, session_override)

    async def participant(name):
        nonlocal status, released
        if name == loser:
            await checkpoint.arrived.wait()
        async with pg_race.participant(name) as node:
            name_token = _name.set(name)
            session_token = _session.set(node.session)
            try:
                if name == "change":
                    path = f"/families/{case.family_id}/memberships/{case.user_id}"
                    if removal:
                        response = await pg_client.delete(path, headers=_auth(case.owner_token))
                        assert response.status_code == 204, response.text
                    else:
                        response = await pg_client.patch(
                            path, headers=_auth(case.owner_token), json={"role": "viewer"}
                        )
                        assert response.status_code == 200, response.text
                elif operation == "live_read":
                    response = await case.read_live()
                    status = response.status_code
                    released = len(response.json()) if status == 200 else 0
                elif operation == "archive_download":
                    response = await pg_client.get(
                        f"/families/{case.family_id}/exports/{job_id}/download",
                        headers=case.egress_headers,
                    )
                    status = response.status_code
                    released = (
                        len(unpack_archive(response.content)["intake_submissions"])
                        if status == 200
                        else 0
                    )
                else:
                    await export_jobs.run_export_job(node.session, job_id)
                    job = await node.session.get(
                        ExportJob,
                        job_id,
                        populate_existing=True,
                        options=[undefer(ExportJob.artifact_bytes)],
                    )
                    if job.status == "ready":
                        status = 200
                        with await export_jobs.open_artifact(
                            job, await export_jobs.load_artifact(job)
                        ) as opened:
                            released = len(unpack_archive(opened.read())["intake_submissions"])
                    else:
                        assert job.error in {"policy_denied", "export_authorization_changed"}, (
                            job.error
                        )
                        status = 404 if job.error == "policy_denied" else 409
            finally:
                _session.reset(session_token)
                _name.reset(name_token)

    async def witness():
        nonlocal witnessed
        await checkpoint.arrived.wait()
        await arriving.wait()
        assert pids[winner] != pids[loser]
        await pg_race.assert_blocked(pids[loser], pids[winner])
        witnessed = True
        checkpoint.release.set()

    with case.read_answer_decrypts(monkeypatch) as opened:
        await pg_race.run(lambda: participant(winner), lambda: participant(loser), witness)
    async with pg_race.observer() as session:
        role = await session.scalar(
            select(Membership.role).where(
                Membership.family_id == case.family_id, Membership.user_id == case.user_id
            )
        )
    return IntakeRaceResult(witnessed, opened.count, released, status, role.value if role else None)


@pytest.mark.parametrize("authority_change_first", [False, True])
@pytest.mark.parametrize("operation", ["live_read", "archive_build", "archive_download"])
@pytest.mark.parametrize("removal", [False, True])
async def test_current_role_serializes_with_intake_release(
    pg_race, pg_client, monkeypatch, authority_change_first, operation, removal
):
    result = await run_intake_authority_race(
        pg_race,
        pg_client,
        monkeypatch,
        authority_change_first=authority_change_first,
        operation=operation,
        removal=removal,
    )
    assert result.blocking_edge_observed is True
    assert result.final_role == (None if removal else "viewer")
    if authority_change_first:
        assert result.answer_decrypts == 0
        assert result.released_answer_rows == 0
        assert result.status == (
            409
            if operation == "archive_build"
            else 404
            if removal or operation == "live_read"
            else 409
        )
    elif operation == "archive_build":
        # The writer commits the read snapshot before rendering, then rechecks authority.
        # A later cut may refuse this staged build; it cannot undo the authorized read.
        assert result.answer_decrypts == 3
        assert (result.status, result.released_answer_rows) in {(200, 3), (404, 0), (409, 0)}
    else:
        assert result.status == 200
        assert result.released_answer_rows == 3
