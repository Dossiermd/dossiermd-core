"""Current intake authority applies before live and portable answer decryption."""

import datetime
import io
import json
import uuid
import zipfile
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db
from app.models.family import FamilyMember, Membership, Role
from app.models.user import User
from app.security.principal import Principal
from app.services import intake
from tests.edition import requires_hosted
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import restore_in_scope
from tests.target_policy_helpers import hosted_billing_on
from tests.test_intake import _auth, _ctx, _register

_SUMMARY_KEYS = {"id", "member_id", "status", "source", "created_at", "applied_at"}


@dataclass
class IntakeEgressCase:
    client: object
    family_id: uuid.UUID
    member_id: uuid.UUID
    user_id: uuid.UUID
    token: str
    owner_token: str
    answer_sentinels: set[str]
    recovery_code: str
    egress_headers: dict[str, str]

    async def read_live(self):
        return await self.client.get(
            f"/families/{self.family_id}/intake-submissions", headers=_auth(self.token)
        )

    async def read_archive(self):
        response = await self.client.get(
            f"/families/{self.family_id}/archive", headers=self.egress_headers
        )
        assert response.status_code == 200, response.text[:300]
        return unpack_archive(response.content)

    @contextmanager
    def read_answer_decrypts(self, monkeypatch):
        from app.api import intake as intake_api
        from app.export import portable
        from app.security.envelope import FamilyCipher

        opened = SimpleNamespace(count=0, answer_calls=0)
        real = FamilyCipher.decrypt_str
        real_answers = intake.decrypt_answers

        def answers(cipher, submission):
            opened.answer_calls += 1
            return real_answers(cipher, submission)

        def decrypt(cipher, ciphertext, *, context):
            if context.startswith(b"intake_submission:"):
                opened.count += 1
            return real(cipher, ciphertext, context=context)

        with monkeypatch.context() as patch:
            patch.setattr(FamilyCipher, "decrypt_str", decrypt)
            for module in (intake, intake_api, portable):
                patch.setattr(module, "decrypt_answers", answers)
            yield opened

    async def set_role(self, role):
        async with db.SessionLocal() as session:
            membership = await session.scalar(
                select(Membership).where(
                    Membership.family_id == self.family_id, Membership.user_id == self.user_id
                )
            )
            if role is None:
                await session.delete(membership)
            else:
                membership.role = Role(role)
            await session.commit()


def unpack_archive(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    return {
        "manifest": json.loads(files["manifest.json"]),
        "intake_submissions": json.loads(files["data/intake_submissions.json"]),
        "records": json.loads(files["data/records.json"]),
        "readme": files["README.md"].decode(),
        "files": files,
    }


async def intake_egress_case(client, role: str, *, empty=False, own_self=False):
    unique = uuid.uuid4().hex[:10]
    account = await _register(client, f"intake-owner-{unique}@example.com")
    owner = account["access_token"]
    family = (await client.get("/me", headers=_auth(owner))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{family}/members", headers=_auth(owner))).json()
    member = next(m["id"] for m in members if m["is_self"])
    reader, _, _ = await _ctx(client, f"intake-reader-{unique}@example.com")
    response = await client.post(
        f"/families/{family}/records",
        headers=_auth(owner),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "Permitted medical history",
            "occurred_on": "2026-01-01",
        },
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        owner_id = await session.scalar(
            select(User.id).where(User.email == f"intake-owner-{unique}@example.com")
        )
        reader_id = await session.scalar(
            select(User.id).where(User.email == f"intake-reader-{unique}@example.com")
        )
        user_id = owner_id if role == "owner" else reader_id
        if role != "owner":
            session.add(Membership(family_id=uuid.UUID(family), user_id=reader_id, role=Role(role)))
        if own_self:
            person = await session.get(FamilyMember, uuid.UUID(member))
            person.user_id = user_id
        sentinels = set()
        for state in () if empty else ("pending", "applied", "rejected"):
            sentinel = f"PRIVATE-INTAKE-{unique}-{state}"
            sentinels.add(sentinel)
            submission = await intake._store_submission(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                answers={"notes": sentinel},
                source="local",
                principal=Principal.user(str(owner_id)),
            )
            if state == "applied":
                await intake.apply_submission(
                    session, submission=submission, principal=Principal.user(str(owner_id))
                )
            elif state == "rejected":
                submission.status = state
        await session.commit()
    return IntakeEgressCase(
        client,
        uuid.UUID(family),
        uuid.UUID(member),
        user_id,
        owner if role == "owner" else reader,
        owner,
        sentinels,
        account["recovery_code"],
        await proof_headers(client, _auth(owner if role == "owner" else reader), family),
    )


async def queue_case_export(case, monkeypatch, *, kind="archive"):
    """Persist real receipt provenance; run the selected worker entry after the cut."""
    from app.tasks import InlineDispatcher

    async def queued(*args, **kwargs):
        pass

    with monkeypatch.context() as patch:
        patch.setattr(InlineDispatcher, "run_export", queued)
        response = await case.client.post(
            f"/families/{case.family_id}/exports",
            headers=case.egress_headers,
            json={"kind": kind},
        )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "pending", response.text
    return uuid.UUID(response.json()["id"])


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer"])
@pytest.mark.parametrize("own_self", [False, True])
async def test_live_and_archive_intake_authority(client, monkeypatch, role, own_self):
    case = await intake_egress_case(client, role, own_self=own_self)
    with case.read_answer_decrypts(monkeypatch) as opened:
        live = await case.read_live()
        archive = await case.read_archive()
    assert archive["manifest"]["schema_version"] == 6
    assert archive["records"][0]["title"] == "Permitted medical history"
    assert "_authorization" not in archive["manifest"].get("viewer_context", {})
    if role == "viewer":
        assert live.status_code == 404
        assert archive["intake_submissions"] == []
        assert archive["manifest"]["dataset_omissions"] == {"intake_submissions": "not_authorized"}
        assert archive["manifest"]["counts"]["intake_submissions"] == 0
        assert opened.count == 0
        assert opened.answer_calls == 0
        assert not any(
            name.startswith("viewer/data/intake_submissions-") for name in archive["files"]
        )
        for content in archive["files"].values():
            assert all(s.encode() not in content for s in case.answer_sentinels)
        assert (
            "Health-history questionnaires were not included because this export was not authorized to contain them."
            in archive["readme"]
        )
    else:
        assert live.status_code == 200, live.text
        assert archive["manifest"]["dataset_omissions"] == {}
        assert {row["status"] for row in archive["intake_submissions"]} == {
            "pending",
            "applied",
            "rejected",
        }
        assert {
            row["answers"]["notes"] for row in archive["intake_submissions"]
        } == case.answer_sentinels
        # The live list is metadata only (no decrypt); the archive decrypts all 3.
        assert all(set(row) == _SUMMARY_KEYS for row in live.json())
        assert opened.count == 3
        assert opened.answer_calls == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["member", "viewer"])
async def test_empty_archive_omission_depends_only_on_permission(client, role):
    case = await intake_egress_case(client, role, empty=True)
    archive = await case.read_archive()
    assert archive["intake_submissions"] == []
    assert archive["manifest"]["dataset_omissions"] == (
        {"intake_submissions": "not_authorized"} if role == "viewer" else {}
    )
    if role == "member":
        assert "No health-history questionnaires are included in this archive." in archive["readme"]


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_pending_person_intake_is_filtered_before_decryption(client, monkeypatch):
    case = await intake_egress_case(client, "owner")
    async with db.SessionLocal() as session:
        person = await session.get(FamilyMember, case.member_id)
        person.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    with case.read_answer_decrypts(monkeypatch) as opened:
        live = await case.read_live()
        archive = await case.read_archive()
    assert live.status_code == 200
    assert live.json() == []
    assert archive["intake_submissions"] == []
    assert opened.count == 0


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("erasure", "other_member"),
    [(None, True), ("marker", True), ("request", True), ("marker", False), ("request", False)],
)
async def test_local_intake_replay_requires_same_live_person(
    client, monkeypatch, erasure, other_member
):
    from app.api import intake as intake_api
    from app.models.erasure import ErasureRequest
    from tests.test_intake import _member

    case = await intake_egress_case(client, "owner", empty=True)
    headers = {**_auth(case.token), "Idempotency-Key": "intake-replay-person-0001"}
    body = {"answers": {"notes": "Synthetic withheld intake answer"}}
    url = f"/families/{case.family_id}/members/{case.member_id}/intake-submissions"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 201, first.text
    target = (
        await _member(client, case.token, str(case.family_id), "Other person")
        if other_member
        else case.member_id
    )
    if erasure:
        now = datetime.datetime.now(datetime.UTC)
        async with db.SessionLocal() as session:
            if erasure == "marker":
                person = await session.get(FamilyMember, case.member_id)
                person.erasure_requested_at = now
            else:
                # The durable request alone must fence release, including restored rows
                # whose person marker has not yet been replayed.
                session.add(
                    ErasureRequest(
                        scope="person",
                        target_family_id=case.family_id,
                        target_member_id=case.member_id,
                        requested_by=case.user_id,
                        requested_via="owner",
                        accepted_at=now,
                        next_attempt_at=now,
                    )
                )
            await session.commit()
        listed = await case.read_live()
        assert listed.status_code == 200 and listed.json() == []

    boundary_opens = []
    real_open = intake_api.open_family_cipher

    @asynccontextmanager
    async def observed_open(*args, **kwargs):
        boundary_opens.append(kwargs.get("reason"))
        async with real_open(*args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(intake_api, "open_family_cipher", observed_open)
    with case.read_answer_decrypts(monkeypatch) as opened:
        replay = await client.post(
            f"/families/{case.family_id}/members/{target}/intake-submissions",
            headers=headers,
            json=body,
        )
    if other_member:
        assert replay.status_code == 409
        assert replay.json()["detail"] == "Idempotency-Key reused for another person"
    else:
        assert replay.status_code == 404
        assert replay.json()["detail"] in ("submission not found", "family member not found")
    assert boundary_opens == []
    assert opened.count == opened.answer_calls == 0
    assert body["answers"]["notes"] not in replay.text


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["viewer", None])
async def test_ready_archive_rechecks_authority_before_loading_bytes(client, monkeypatch, role):
    from app.api import data

    case = await intake_egress_case(client, "member")
    response = await client.post(
        f"/families/{case.family_id}/exports", headers=case.egress_headers, json={"kind": "archive"}
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] == "ready", job
    await case.set_role(role)
    loads = []
    real = data.load_artifact

    async def load(job):
        loads.append(job.id)
        return await real(job)

    monkeypatch.setattr(data, "load_artifact", load)
    response = await client.get(
        f"/families/{case.family_id}/exports/{job['id']}/download", headers=case.egress_headers
    )
    assert response.status_code == (409 if role == "viewer" else 404), response.text[:300]
    if role == "viewer":
        assert response.json()["detail"] == "export_authority_changed"
    assert loads == []
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "status", "detail"),
    [
        ("viewer", 409, "export_authority_changed"),
        (None, 404, "feature not available"),
        ("admin", 409, "The record changed while preparing the archive. Please try again."),
    ],
)
async def test_archive_build_checks_authority_before_source_revision(
    client, monkeypatch, role, status, detail
):
    from app.export import portable

    case = await intake_egress_case(client, "member")
    real_emit = portable._PreparedArchiveFiles.emit
    staged = []

    async def change_after_read(files, archive, previews, **kwargs):
        # emit() takes the family id as a keyword; pass it through.
        await real_emit(files, archive, previews, **kwargs)
        # The read transaction has committed. Membership changes also change the
        # source revision, but lost authority must determine the refusal first.
        await case.set_role(role)
        staged.append(True)

    monkeypatch.setattr(portable._PreparedArchiveFiles, "emit", change_after_read)
    response = await client.get(f"/families/{case.family_id}/archive", headers=case.egress_headers)
    assert staged == [True]
    assert response.status_code == status, response.text[:300]
    assert response.json()["detail"] == detail
    assert not response.content.startswith(b"PK")
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("passphrase", [None, "synthetic-archive-passphrase"])
async def test_archive_publication_rechecks_intake_after_build(client, monkeypatch, passphrase):
    from app.api import data

    case = await intake_egress_case(client, "member")
    build = data.build_portable_archive
    prepared = []

    async def demote_after_build(session, *args, **kwargs):
        spool, filename = await build(session, *args, **kwargs)
        prepared.append(spool)
        await session.commit()
        await case.set_role("viewer")
        return spool, filename

    monkeypatch.setattr(data, "build_portable_archive", demote_after_build)
    response = await client.get(
        f"/families/{case.family_id}/archive",
        headers={
            **case.egress_headers,
            **({"X-Archive-Passphrase": passphrase} if passphrase else {}),
        },
    )
    assert response.status_code == 409, response.text[:300]
    assert response.json()["detail"] == "export_authority_changed"
    assert "content-disposition" not in response.headers
    assert len(prepared) == 1 and prepared[0].closed
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["service", "worker", "inline"])
@pytest.mark.parametrize("role", ["viewer", None])
async def test_queued_archive_uses_execution_authority(client, monkeypatch, entry, role):
    from app.models.export_job import ExportJob
    from app.services.export_jobs import run_export_job
    from app.tasks import InlineDispatcher, commit_and_run_followups
    from app.worker import main as worker

    case = await intake_egress_case(client, "member")
    job_id = await queue_case_export(case, monkeypatch)
    await case.set_role(role)
    with case.read_answer_decrypts(monkeypatch) as opened:
        if entry == "worker":
            monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
            await worker.build_export_job({}, str(job_id))
        else:
            async with db.SessionLocal() as session:
                if entry == "service":
                    await run_export_job(session, job_id)
                else:
                    await InlineDispatcher().run_export(session, job_id)
                    await commit_and_run_followups(session)
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        # The worker keeps the member+ enqueue authority through execution. A
        # demotion refuses the queued job instead of publishing a reduced artifact.
        assert job.status == "failed"
        assert job.error == "export_authorization_changed"
        assert job.artifact_ref is None and job.byte_size is None
    assert opened.count == 0
    if role == "viewer":
        # The current viewer can still get a filtered synchronous archive.
        filtered = await case.read_archive()
        assert filtered["intake_submissions"] == []
        assert filtered["manifest"]["dataset_omissions"] == {"intake_submissions": "not_authorized"}


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_filtered_ready_archive_stays_filtered_after_promotion(client):
    from app.models.export_job import ExportJob
    from app.services.export_jobs import capture_archive_authorization, store_artifact

    case = await intake_egress_case(client, "viewer")
    response = await client.get(f"/families/{case.family_id}/archive", headers=case.egress_headers)
    assert response.status_code == 200, response.text[:300]
    # Model an existing filtered ready copy. No execution grant is invented.
    with io.BytesIO(response.content) as spool:
        snapshot = capture_archive_authorization(spool, case.family_id, case.user_id)
    assert snapshot["intake_answers"] is False
    async with db.SessionLocal() as session:
        job = ExportJob(
            family_id=case.family_id,
            requested_by=case.user_id,
            kind="archive",
            status="ready",
            # Only an archive stamped with the current file policy is released.
            viewer_context={"_file_policy_version": 1, "_authorization": snapshot},
        )
        session.add(job)
        await session.flush()
        await store_artifact(session, job, io.BytesIO(response.content))
        await session.commit()
        job_id = job.id
    await case.set_role("member")
    downloaded = await client.get(
        f"/families/{case.family_id}/exports/{job_id}/download", headers=case.egress_headers
    )
    assert downloaded.status_code == 200, downloaded.text[:300]
    assert unpack_archive(downloaded.content)["intake_submissions"] == []


@pytest.mark.asyncio
async def test_unknown_worker_has_no_readable_archive_grant(client):
    from app.export.portable import build_portable_archive

    case = await intake_egress_case(client, "owner")
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await build_portable_archive(session, case.family_id, Principal.worker("unknown"))
    assert error.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["operator", "transport"])
async def test_explicit_internal_archive_modes_preserve_intake(client, mode):
    from app.export.portable import build_portable_archive
    from app.services.feature_flags import PolicyActor

    case = await intake_egress_case(client, "viewer")
    actor = PolicyActor(
        None,
        export_mode=mode,
        member_ids=frozenset({case.member_id}) if mode == "transport" else frozenset(),
    )
    async with db.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session,
            case.family_id,
            Principal.worker("synthetic-copy"),
            export_actor=actor,
            member_ids={case.member_id} if mode == "transport" else None,
        )
        try:
            archive = unpack_archive(spool.read())
        finally:
            spool.close()
    assert {
        row["answers"]["notes"] for row in archive["intake_submissions"]
    } == case.answer_sentinels
    assert archive["manifest"]["dataset_omissions"] == {}


@pytest.mark.asyncio
async def test_transport_mode_cannot_expand_its_member_slice(client):
    from app.export.portable import build_portable_archive
    from app.services.feature_flags import PolicyActor

    case = await intake_egress_case(client, "owner")
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await build_portable_archive(
                session,
                case.family_id,
                Principal.worker("transport"),
                export_actor=PolicyActor(
                    None, export_mode="transport", member_ids=frozenset({case.member_id})
                ),
            )
    assert error.value.status_code == 404


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_direct_apply_revalidates_current_intake_reader(client, monkeypatch):
    from app.models.intake import IntakeSubmission

    case = await intake_egress_case(client, "member")
    await case.set_role("viewer")
    with case.read_answer_decrypts(monkeypatch) as opened:
        async with db.SessionLocal() as session:
            submission = await session.scalar(
                select(IntakeSubmission).where(
                    IntakeSubmission.family_id == case.family_id,
                    IntakeSubmission.status == "pending",
                )
            )
            with pytest.raises(HTTPException) as error:
                await intake.apply_submission(
                    session, submission=submission, principal=Principal.user(str(case.user_id))
                )
            assert error.value.status_code == 404
    assert opened.count == 0


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "snapshot",
    [None, {}, {"version": 2}, {"version": True}, {"version": 2, "intake_answers": "false"}],
)
async def test_missing_or_malformed_snapshot_refuses_before_bytes(client, monkeypatch, snapshot):
    from app.api import data
    from app.models.export_job import ExportJob

    case = await intake_egress_case(client, "member")
    response = await client.post(
        f"/families/{case.family_id}/exports", headers=case.egress_headers, json={"kind": "archive"}
    )
    assert response.status_code == 202, response.text
    job_id = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        # Keep the file-policy stamp so the authorization check is what refuses.
        job.viewer_context = {"_file_policy_version": 1, "_authorization": snapshot}
        await session.commit()

    async def forbidden(job):
        pytest.fail("unsafe snapshot loaded artifact bytes")

    monkeypatch.setattr(data, "load_artifact", forbidden)
    response = await client.get(
        f"/families/{case.family_id}/exports/{job_id}/download", headers=case.egress_headers
    )
    assert response.status_code == 409, response.text[:300]
    assert response.json()["detail"] == "export_authority_changed"


@pytest.mark.asyncio
async def test_feature_changes_do_not_paywall_intake_or_existing_archive(client):
    from app.models.feature_flag import FeatureFlag

    case = await intake_egress_case(client, "member")
    response = await client.post(
        f"/families/{case.family_id}/exports", headers=case.egress_headers, json={"kind": "archive"}
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    async with db.SessionLocal() as session:
        saved = []
        for key in ("family_history", "journal", "public_api", "archive_import"):
            row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
            saved.append((key, None if row is None else (row.default_enabled, row.rules)))
            if row is None:
                row = FeatureFlag(key=key)
                session.add(row)
            row.default_enabled = False
            row.rules = {}
        await session.commit()
    try:
        assert (await case.read_live()).status_code == 200
        archive = await case.read_archive()
        assert len(archive["intake_submissions"]) == 3
        response = await client.get(
            f"/families/{case.family_id}/exports/{job_id}/download", headers=case.egress_headers
        )
        assert response.status_code == 200, response.text[:300]
        assert len(unpack_archive(response.content)["intake_submissions"]) == 3
    finally:
        async with db.SessionLocal() as session:
            for key, original in saved:
                row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
                if original is None:
                    await session.delete(row)
                else:
                    row.default_enabled, row.rules = original
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.usefixtures("host_restore_runner")
async def test_backup_restores_all_intake_ciphertext_and_answers(client, db_session):
    from app.backup.archive import restore_backup_archive
    from app.models.intake import IntakeSubmission
    from app.security.boundary import open_family_cipher

    case = await intake_egress_case(client, "owner")
    async with db.SessionLocal() as session:
        originals = {
            row.id: row.answers_ciphertext
            for row in (
                await session.scalars(
                    select(IntakeSubmission).where(IntakeSubmission.family_id == case.family_id)
                )
            ).all()
        }
    response = await client.get(f"/families/{case.family_id}/backup", headers=case.egress_headers)
    assert response.status_code == 200, response.text[:300]
    assert all(s.encode() not in response.content for s in case.answer_sentinels)
    restored = await restore_in_scope(
        restore_backup_archive,
        db_session,
        response.content,
        case.recovery_code,
        Principal.worker("restore"),
    )
    assert restored == case.family_id
    rows = (
        await db_session.scalars(
            select(IntakeSubmission).where(IntakeSubmission.family_id == restored)
        )
    ).all()
    assert {row.id: row.answers_ciphertext for row in rows} == originals
    assert {row.status for row in rows} == {"pending", "applied", "rejected"}
    async with open_family_cipher(
        db_session, restored, Principal.worker("restore-verify"), reason="restore-verify"
    ) as cipher:
        assert {
            intake.decrypt_answers(cipher, row)["notes"] for row in rows
        } == case.answer_sentinels


@pytest.mark.asyncio
async def test_real_moveout_preserves_all_intake_statuses(client):
    case = await intake_egress_case(client, "member", own_self=True)
    response = await client.post(
        f"/families/{case.family_id}/members/{case.member_id}/move-out",
        headers=_auth(case.token),
        json={"create_connection": False, "password": "correct horse battery staple"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["imported_counts"]["intake_submissions"] == 3
    response = await client.get(
        f"/families/{response.json()['new_family_id']}/intake-submissions",
        headers=_auth(case.token),
    )
    assert response.status_code == 200, response.text
    assert {row["status"] for row in response.json()} == {"pending", "applied", "rejected"}
    new_family = response.request.url.path.split("/")[2]
    notes = set()
    for row in response.json():
        detail = await client.get(
            f"/families/{new_family}/intake-submissions/{row['id']}", headers=_auth(case.token)
        )
        assert detail.status_code == 200, detail.text
        notes.add(detail.json()["answers"]["notes"])
    assert notes == case.answer_sentinels


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_retained_import_source_is_not_a_downloadable_export(client, monkeypatch):
    from app.api import data
    from app.models.export_job import ExportJob

    case = await intake_egress_case(client, "viewer")
    async with db.SessionLocal() as session:
        job = ExportJob(
            family_id=case.family_id,
            kind="import",
            status="ready",
            requested_by=case.user_id,
            artifact_bytes=b"private source awaiting cleanup",
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    async def forbidden(job):
        pytest.fail("retained import source was opened for download")

    monkeypatch.setattr(data, "load_artifact", forbidden)
    response = await client.get(
        f"/families/{case.family_id}/exports/{job_id}/download", headers=case.egress_headers
    )
    assert response.status_code == 409, response.text[:300]


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("foreign", [False, True])
async def test_departed_archive_refuses_before_crypto_boundary(client, monkeypatch, foreign):
    from tests.policy_assertions import no_policy_effects

    case = await intake_egress_case(client, "member")
    family_id = case.family_id
    if foreign:
        _, family_id, _ = await _ctx(client, f"foreign-export-{uuid.uuid4().hex}@example.com")
    else:
        await case.set_role(None)
    with no_policy_effects(monkeypatch) as effects:
        response = await client.get(f"/families/{family_id}/archive", headers=case.egress_headers)
    assert response.status_code == 404, response.text
    effects.assert_zero()


@pytest.mark.asyncio
async def test_backup_revalidation_denial_closes_prepared_spool(client, monkeypatch):
    from app.models.export_job import ExportJob
    from app.services import export_jobs

    case = await intake_egress_case(client, "admin")
    real_build = export_jobs.create_backup_archive
    prepared = []

    async def demote_after_prepare(session, *args, **kwargs):
        spool, filename = await real_build(session, *args, **kwargs)
        prepared.append(spool)
        await session.commit()
        await case.set_role("viewer")
        return spool, filename

    monkeypatch.setattr(export_jobs, "create_backup_archive", demote_after_prepare)
    job_id = await queue_case_export(case, monkeypatch, kind="backup")
    async with db.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id)
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        assert job.status == "failed"
        assert job.artifact_ref is None
    assert len(prepared) == 1
    assert prepared[0].closed


@requires_hosted
@pytest.mark.asyncio
async def test_plan_changes_do_not_paywall_existing_intake_archive(client, monkeypatch):
    from app.models.instance_setting import InstanceSetting
    from app.services.feature_flags import resolve_target_flags
    from app.services.instance_settings import get_setting, set_setting

    case = await intake_egress_case(client, "member")
    response = await client.post(
        f"/families/{case.family_id}/exports", headers=case.egress_headers, json={"kind": "archive"}
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    hosted_billing_on(monkeypatch)
    async with db.SessionLocal() as session:
        original = await get_setting(session, "billing")
        await set_setting(
            session, "billing", {"features_disabled": {"free": ["family_history", "journal"]}}
        )
        await session.commit()
        flags = await resolve_target_flags(session, user_id=case.user_id, family_id=case.family_id)
        assert flags["family_history"] is False
        assert flags["journal"] is False
    try:
        assert (await case.read_live()).status_code == 200
        assert len((await case.read_archive())["intake_submissions"]) == 3
        response = await client.get(
            f"/families/{case.family_id}/exports/{job_id}/download", headers=case.egress_headers
        )
        assert response.status_code == 200, response.text[:300]
        assert len(unpack_archive(response.content)["intake_submissions"]) == 3
    finally:
        async with db.SessionLocal() as session:
            if original is None:
                await session.delete(await session.get(InstanceSetting, "billing"))
            else:
                await set_setting(session, "billing", original)
            await session.commit()
