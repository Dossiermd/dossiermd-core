# ruff: noqa: F811 — pytest discovers explicitly imported fixtures.
"""Authenticated portability across plan, proof and role states."""

import io
import json
import zipfile

import pytest

from tests.edition import hosted_cases, requires_hosted
from tests.recent_auth_cases import clock, egress_actor, receipt_store  # noqa: F401

# Plans are the hosted extension's; on the core alone only the billing-off state exists.
HTTP_STATES = (
    "billing_off",
    *(pytest.param(s, marks=requires_hosted) for s in ("free", "paid", "downgraded_over_quota")),
)
HTTP_OPERATIONS = (
    "json",
    "fhir",
    "archive",
    "backup",
    "prepare:archive",
    "prepare:backup",
    "ready:archive",
    "ready:backup",
)


async def _configure_portability_state(actor, state, monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "deployment_kind", "hosted")
    monkeypatch.setattr(settings, "archive_import_enabled", False)
    plans = hosted_cases("portability_states")
    if plans is not None:  # the core has no plans: billing is simply off
        await plans.configure(actor, state, monkeypatch)


async def _http_target(client, actor, headers, operation):
    base = f"/families/{actor.family_id}"
    if operation.startswith("ready:"):
        kind = operation.split(":")[1]
        prepared = await client.post(f"{base}/exports", headers=headers, json={"kind": kind})
        assert prepared.status_code == 202, prepared.text
        job = prepared.json()
        assert job["status"] == "ready" and job["kind"] == kind
        return "GET", f"{base}/exports/{job['id']}/download", {}, 200
    if operation.startswith("prepare:"):
        return "POST", f"{base}/exports", {"json": {"kind": operation.split(":")[1]}}, 202
    suffix = f"export?fmt={operation}" if operation in {"json", "fhir"} else operation
    return "GET", f"{base}/{suffix}", {}, 200


async def _patient_snapshot(actor):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.document import Document
    from app.models.family import Family, FamilyMember
    from app.models.record import MedicalRecord

    fid = uuid.UUID(actor.family_id)
    async with db.SessionLocal() as session:
        family = await session.get(Family, fid)
        assert family is not None
        ids = {
            model.__tablename__: set(
                (await session.execute(select(model.id).where(model.family_id == fid))).scalars()
            )
            for model in (FamilyMember, MedicalRecord, Document)
        }
        limits = (family.member_seats, family.user_seats, family.storage_quota_bytes)
        return ids, limits


async def _job_count(actor):
    import uuid

    from sqlalchemy import func, select

    from app import db
    from app.models.export_job import ExportJob

    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(ExportJob)
            .where(ExportJob.family_id == uuid.UUID(actor.family_id))
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("state", HTTP_STATES)
@pytest.mark.parametrize("operation", HTTP_OPERATIONS)
async def test_http_portability_is_plan_independent(
    client, egress_actor, receipt_store, clock, monkeypatch, state, operation
):
    from httpx import ASGITransport, AsyncClient

    from app.main import app
    from tests.recent_auth_cases import mint_receipt
    from tests.test_scaling_backup import SECRET_TITLE, _seed

    actor = egress_actor
    await _seed(client, actor.token, actor.family_id, actor.self_id)
    await _configure_portability_state(actor, state, monkeypatch)
    usage_reply = await client.get(f"/families/{actor.family_id}/usage", headers=actor.headers)
    assert usage_reply.status_code == 200
    usage = usage_reply.json()
    assert usage["billing_enabled"] is (state != "billing_off")
    assert usage["archive_import_enabled"] is False
    if state == "billing_off":
        assert usage["plan_summary"]["mode"] == "early_access" and usage["plan"] is None
    else:
        assert usage["plan"] == ("family" if state == "paid" else "free")
    if state == "downgraded_over_quota":
        assert usage["plan_status"] == "canceled"
        for used, limit in (
            ("members_used", "member_seats"),
            ("users_used", "user_seats"),
            ("storage_used_bytes", "storage_quota_bytes"),
        ):
            assert usage[used] > usage[limit] == 0
    before = await _patient_snapshot(actor)
    headers = await mint_receipt(client, actor)
    method, path, kwargs, success = await _http_target(client, actor, headers, operation)
    jobs_before = await _job_count(actor)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url=str(client.base_url)
    ) as guest:
        anonymous = await guest.request(method, path, **kwargs)
    assert anonymous.status_code == 401
    missing = await client.request(method, path, headers=actor.headers, **kwargs)
    assert missing.status_code == 428
    clock.advance(301)
    expired = await client.request(method, path, headers=headers, **kwargs)
    assert expired.status_code == 428
    for refusal in (anonymous, missing, expired):
        assert not refusal.content.startswith(b"PK")
        assert SECRET_TITLE.encode() not in refusal.content
    assert await _job_count(actor) == jobs_before
    headers = await mint_receipt(client, actor)
    response = await client.request(method, path, headers=headers, **kwargs)
    assert response.status_code == success, response.status_code
    if operation.startswith("prepare:"):
        assert response.json()["status"] == "ready"
        assert response.json()["kind"] == operation.split(":")[1]
        assert await _job_count(actor) == jobs_before + 1
    elif operation == "json":
        assert any(r["title"] == SECRET_TITLE for r in response.json()["records"])
    elif operation == "fhir":
        assert response.json()["resourceType"] == "Bundle"
    else:
        assert response.headers["content-type"].startswith("application/zip")
        assert response.content.startswith(b"PK")
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if operation.endswith("backup"):
                assert manifest["format"] == "dossiermd.backup.v2"
                assert all(
                    SECRET_TITLE.encode() not in archive.read(name) for name in archive.namelist()
                )
            else:
                assert "This archive opens offline." in archive.read("README.md").decode()
                assert any(
                    row["title"] == SECRET_TITLE
                    for row in json.loads(archive.read("data/records.json"))
                )
    assert await _patient_snapshot(actor) == before


ROLE_CASES = (
    ("viewer", "archive", 200),
    ("viewer", "json", 200),
    ("viewer", "fhir", 200),
    ("member", "archive", 200),
    ("viewer", "backup", 403),
    ("member", "backup", 403),
    ("admin", "backup", 200),
    ("viewer", "prepare:archive", 403),
    ("member", "prepare:archive", 202),
    ("viewer", "prepare:backup", 403),
    ("member", "prepare:backup", 403),
    ("admin", "prepare:backup", 202),
    ("viewer", "ready:backup", 404),
    ("member", "ready:backup", 404),
    ("admin", "ready:backup", 200),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", HTTP_STATES)
@pytest.mark.parametrize("role,operation,expected", ROLE_CASES)
async def test_http_portability_keeps_role_guards(
    client, egress_actor, receipt_store, monkeypatch, state, role, operation, expected
):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.family import Membership, Role
    from tests.recent_auth_cases import mint_receipt
    from tests.test_scaling_backup import _seed

    actor = egress_actor
    await _seed(client, actor.token, actor.family_id, actor.self_id)
    await _configure_portability_state(actor, state, monkeypatch)
    owner_headers = await mint_receipt(client, actor)
    method, path, kwargs, _ = await _http_target(client, actor, owner_headers, operation)
    async with db.SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(actor.family_id),
                    Membership.user_id == actor.user_id,
                )
            )
        ).scalar_one()
        membership.role = Role(role)
        await session.commit()
    headers = await mint_receipt(client, actor)
    jobs_before = await _job_count(actor)
    response = await client.request(method, path, headers=headers, **kwargs)
    assert response.status_code == expected, response.status_code
    if expected >= 400:
        assert not response.content.startswith(b"PK")
        assert await _job_count(actor) == jobs_before


@pytest.mark.asyncio
@pytest.mark.parametrize("state", HTTP_STATES)
async def test_http_portability_family_and_requester_isolation(
    client, egress_actor, mail, request, monkeypatch, state
):
    import uuid

    from app.security.tokens import decode_token
    from tests.recent_auth_cases import EgressActor, actor_for, mint_receipt
    from tests.test_journal_visibility import _add_managed, _join
    from tests.test_scaling_backup import SECRET_TITLE, _seed

    actor = egress_actor
    other = await actor_for(client)
    await _seed(client, actor.token, actor.family_id, actor.self_id)
    co_member_id = await _add_managed(client, actor.token, actor.family_id, "Portability co-member")
    co_token = await _join(
        client,
        actor.token,
        actor.family_id,
        f"portability-co-{uuid.uuid4().hex}@example.com",
        "member",
        member_id=co_member_id,
        mail=mail,
    )
    co_headers = {"Authorization": f"Bearer {co_token}"}
    me = await client.get("/me", headers=co_headers)
    assert me.status_code == 200
    members = await client.get(f"/families/{actor.family_id}/members", headers=co_headers)
    assert members.status_code == 200
    claims = decode_token(co_token, expected_type="access")
    co_actor = EgressActor(
        token=co_token,
        headers=co_headers,
        family_id=actor.family_id,
        self_id=next(member["id"] for member in members.json() if member["is_self"]),
        user_id=uuid.UUID(me.json()["id"]),
        device_id=uuid.UUID(claims["did"]) if claims.get("did") else None,
        password="correct horse battery staple",
        recovery_phrase="",  # Invited members receive no family recovery phrase.
    )

    request.getfixturevalue("receipt_store")
    await _configure_portability_state(actor, state, monkeypatch)

    other_headers = await mint_receipt(client, other)
    jobs_before = await _job_count(actor)
    for operation in ("json", "fhir", "archive", "backup", "prepare:archive", "prepare:backup"):
        method, path, kwargs, _ = await _http_target(client, actor, other_headers, operation)
        refused = await client.request(method, path, headers=other_headers, **kwargs)
        # The archive route resolves the target-family policy first: another family's
        # requester gets its fixed 404. The other routes keep the membership 403.
        assert refused.status_code == (404 if operation == "archive" else 403), (
            operation,
            refused.status_code,
        )
        assert not refused.content.startswith(b"PK")
        assert SECRET_TITLE.encode() not in refused.content
    assert await _job_count(actor) == jobs_before

    owner_headers = await mint_receipt(client, actor)
    _, path, _, _ = await _http_target(client, actor, owner_headers, "ready:archive")
    co_receipt_headers = await mint_receipt(client, co_actor)
    refused = await client.get(path, headers=co_receipt_headers)
    assert refused.status_code == 404, refused.status_code
    assert not refused.content.startswith(b"PK")
    assert SECRET_TITLE.encode() not in refused.content
    downloaded = await client.get(path, headers=owner_headers)
    assert downloaded.status_code == 200, downloaded.status_code
    assert downloaded.content.startswith(b"PK")


@pytest.mark.asyncio
@pytest.mark.parametrize("state", HTTP_STATES)
@pytest.mark.parametrize("operation", HTTP_OPERATIONS)
async def test_http_portability_with_fresh_proof_characterization(
    client, egress_actor, receipt_store, monkeypatch, state, operation
):
    """Keep successful access observable even while the upstream refusal gate is pending."""
    from tests.recent_auth_cases import mint_receipt
    from tests.test_scaling_backup import SECRET_TITLE, _seed

    actor = egress_actor
    await _seed(client, actor.token, actor.family_id, actor.self_id)
    await _configure_portability_state(actor, state, monkeypatch)
    before = await _patient_snapshot(actor)
    headers = await mint_receipt(client, actor)
    method, path, kwargs, expected = await _http_target(client, actor, headers, operation)
    response = await client.request(method, path, headers=headers, **kwargs)
    assert response.status_code == expected
    if operation.startswith("prepare:"):
        assert response.json()["status"] == "ready"
        assert response.json()["kind"] == operation.split(":")[1]
    elif operation == "json":
        assert any(row["title"] == SECRET_TITLE for row in response.json()["records"])
    elif operation == "fhir":
        assert response.json()["resourceType"] == "Bundle"
    else:
        assert response.headers["content-type"].startswith("application/zip")
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if operation.endswith("backup"):
                assert manifest["format"] == "dossiermd.backup.v2"
                assert all(
                    SECRET_TITLE.encode() not in archive.read(name) for name in archive.namelist()
                )
            else:
                assert any(
                    row["title"] == SECRET_TITLE
                    for row in json.loads(archive.read("data/records.json"))
                )
                assert "This archive opens offline." in archive.read("README.md").decode()
    assert await _patient_snapshot(actor) == before
