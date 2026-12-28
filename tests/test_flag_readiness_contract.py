"""Real HTTP controls for the flag-readiness clients' server contract."""

from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

from app import db
from app.api import documents as documents_api
from app.api import genetics as genetics_api
from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, ScanStatus
from app.models.family import Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.genetics import GeneticVariant
from app.models.user import User
from app.services import documents as documents_service
from tests.edition import hosted
from tests.policy_assertions import no_policy_effects
from tests.target_policy_helpers import make_policy_case, restore_billing  # noqa: F401
from tests.test_documents import _upload_bytes
from tests.test_measurements import _auth, _ctx

TEXT = b"Weight 71 kg\nHaemoglobin 135 g/L\n"
pytestmark = pytest.mark.security_foundation


async def set_flag(key: str, enabled: bool, *, rules: dict | None = None) -> None:
    async with db.SessionLocal() as session:
        row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
        if row is None:
            row = FeatureFlag(key=key)
            session.add(row)
        row.default_enabled, row.rules = enabled, rules or {}
        await session.commit()


async def _upload_public_text(client, token, family_id, member_id):
    response = await _upload_bytes(
        client, token, family_id, str(member_id), "synthetic.txt", TEXT, "text/plain"
    )
    assert response.status_code == 201, response.text
    document = response.json()[0]
    assert document["parse_status"] == "parsed"
    assert document["exclude_from_processing"] is False
    assert document["extracted_count"] >= 2
    return document


async def _seed_variant(client, token, family_id, member_id):
    response = await client.post(
        f"/families/{family_id}/genetic-variants",
        json={
            "member_id": str(member_id),
            "gene": "S07_SYNTHETIC_GENE",
            "variant": "synthetic-variant-1",
            "exclude_from_processing": True,
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _assert_preview(response, suffix):
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text_preview"] == TEXT.decode()
    candidates = [
        row
        for row in body["candidates"]
        if row.get("metric_type") == "weight" or row.get("analyte") == "hemoglobin"
    ]
    assert len(candidates) == 1, body
    candidate = candidates[0]
    assert candidate["value"] == (71 if suffix == "extract" else 135)


@pytest.mark.asyncio
async def test_genetics_off_mid_session_denies_before_decryption(client, monkeypatch):
    token, family_id, member_id = await _ctx(client, "s07-flip@example.com")
    headers = _auth(token)
    await set_flag("genetics", True)
    variant = await _seed_variant(client, token, family_id, member_id)
    async with db.SessionLocal() as session:
        stored = await session.get(GeneticVariant, UUID(variant["id"]))
        assert stored is not None
        assert stored.payload_ciphertext
        assert b"S07_SYNTHETIC_GENE" not in stored.payload_ciphertext

    async def read_audit_rows():
        async with db.SessionLocal() as session:
            rows = await session.execute(
                select(AuditLog.id, AuditLog.action, AuditLog.resource, AuditLog.reason)
                .where(
                    AuditLog.family_id == UUID(family_id),
                    AuditLog.action.in_([AuditAction.key_unwrap, AuditAction.genetic_variant_read]),
                )
                .order_by(AuditLog.id)
            )
            return [(row.id, row.action, row.resource, row.reason) for row in rows]

    setup_audit_ids = {row[0] for row in await read_audit_rows()}
    decrypt = Mock(wraps=genetics_api._decrypt)
    read_audit = AsyncMock(wraps=genetics_api.record_audit)
    monkeypatch.setattr(genetics_api, "_decrypt", decrypt)
    monkeypatch.setattr(genetics_api, "record_audit", read_audit)
    flags = await client.get("/feature-flags", params={"family_id": family_id}, headers=headers)
    assert flags.status_code == 200
    assert flags.json()["genetics"] is True
    with no_policy_effects(monkeypatch) as positive:
        allowed = await client.get(
            f"/families/{family_id}/genetic-variants",
            params={"member_id": member_id},
            headers=headers,
        )
    assert allowed.status_code == 200
    assert len(allowed.json()) == 1
    assert allowed.json()[0]["id"] == variant["id"]
    assert allowed.json()[0]["gene"] == "S07_SYNTHETIC_GENE"
    assert allowed.json()[0]["variant"] == "synthetic-variant-1"
    assert allowed.json()[0]["exclude_from_processing"] is True
    assert positive.boundary_opens == 1
    assert positive.kms_unwraps == 0  # the family holds its own keys
    decrypt.assert_called_once()
    read_audit.assert_awaited_once()
    assert read_audit.await_args.kwargs["action"] is AuditAction.genetic_variant_read
    allowed_audits = await read_audit_rows()
    new_audits = [row for row in allowed_audits if row[0] not in setup_audit_ids]
    assert len(new_audits) == 2
    assert {row[1] for row in new_audits} == {
        AuditAction.key_unwrap,
        AuditAction.genetic_variant_read,
    }
    decrypt.reset_mock()
    read_audit.reset_mock()
    await set_flag("genetics", False)
    with no_policy_effects(monkeypatch) as effects:
        denied = await client.get(
            f"/families/{family_id}/genetic-variants",
            params={"member_id": member_id},
            headers=headers,
        )
    assert denied.status_code == 404
    assert denied.json() == {"detail": "feature not available"}
    effects.assert_zero()
    decrypt.assert_not_called()
    read_audit.assert_not_awaited()
    assert await read_audit_rows() == allowed_audits
    assert (await client.get("/me", headers=headers)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["extract", "lab-extract"])
async def test_extraction_off_mid_session_denies_before_content_or_parser(
    client, monkeypatch, suffix
):
    token, family_id, member_id = await _ctx(client, "s07-extraction@example.com")
    await set_flag("lab_extraction", True)
    document = await _upload_public_text(client, token, family_id, member_id)
    path = f"/families/{family_id}/documents/{document['id']}/{suffix}"
    _assert_preview(await client.post(path, headers=_auth(token)), suffix)
    await set_flag("lab_extraction", False)
    observations = []
    # The preview has no on-demand extraction phase left; the service extractor is
    # still observed so a regression that reintroduces one is caught.
    for owner, name in (
        (documents_api, "_read_review_snapshot"),
        (documents_service, "extract_text_isolated"),
        (documents_api, "review_candidates_isolated"),
    ):
        observe = AsyncMock(side_effect=AssertionError(f"denied extraction entered {name}"))
        monkeypatch.setattr(owner, name, observe)
        observations.append(observe)
    content = AsyncMock(side_effect=AssertionError("denied extraction loaded document bytes"))
    monkeypatch.setattr(documents_service, "load_document_blob", content)
    observations.append(content)
    with no_policy_effects(monkeypatch) as effects:
        denied = await client.post(path, headers=_auth(token))
    assert denied.status_code == 404
    assert denied.json() == {"detail": "feature not available"}
    effects.assert_zero()
    for observe in observations:
        observe.assert_not_awaited()
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_target_family_map_and_reads_agree_both_orders(client, monkeypatch, reverse):
    case = await make_policy_case(client)
    for key in ("genetics", "lab_extraction"):
        await set_flag(key, False, rules={"allow": {"families": [str(case.allowed_family_id)]}})
    variant = await _seed_variant(
        client, case.token, case.allowed_family_id, case.allowed_member_id
    )
    document = await _upload_public_text(
        client, case.token, case.allowed_family_id, case.allowed_member_id
    )
    families = [case.allowed_family_id, case.denied_family_id]
    if reverse:
        families.reverse()
    for family_id in families + families[:1]:
        enabled = family_id == case.allowed_family_id
        flags = await client.get(
            "/feature-flags", params={"family_id": str(family_id)}, headers=_auth(case.token)
        )
        assert flags.status_code == 200
        assert flags.json()["genetics"] is enabled
        assert flags.json()["lab_extraction"] is enabled
        with no_policy_effects(monkeypatch) as effects:
            genetics = await client.get(
                f"/families/{family_id}/genetic-variants", headers=_auth(case.token)
            )
            previews = [
                await client.post(
                    f"/families/{family_id}/documents/{document['id']}/{suffix}",
                    headers=_auth(case.token),
                )
                for suffix in ("extract", "lab-extract")
            ]
        if enabled:
            assert genetics.status_code == 200
            assert genetics.json()[0]["id"] == variant["id"]
            for suffix, preview in zip(("extract", "lab-extract"), previews, strict=True):
                _assert_preview(preview, suffix)
        else:
            for response in [genetics, *previews]:
                assert response.status_code == 404
                assert response.json() == {"detail": "feature not available"}
            effects.assert_zero()
    no_family = await client.get("/feature-flags", headers=_auth(case.token))
    assert no_family.status_code == 200
    assert no_family.json()["genetics"] is False
    assert no_family.json()["lab_extraction"] is False
    with no_policy_effects(monkeypatch) as effects:
        foreign = await client.get(
            "/feature-flags", params={"family_id": str(uuid4())}, headers=_auth(case.token)
        )
    assert foreign.status_code == 404
    effects.assert_zero()


@pytest.mark.asyncio
async def test_deleted_defaults_and_real_free_plan_extraction_policy(client, monkeypatch):
    case = await make_policy_case(client)
    await set_flag("genetics", True)
    await set_flag("lab_extraction", False)
    async with db.SessionLocal() as session:
        await session.execute(
            delete(FeatureFlag).where(FeatureFlag.key.in_(["genetics", "lab_extraction"]))
        )
        await session.commit()
    document = await _upload_public_text(
        client, case.token, case.denied_family_id, case.denied_member_id
    )
    params = {"family_id": str(case.denied_family_id)}
    headers = _auth(case.token)
    defaults = await client.get("/feature-flags", params=params, headers=headers)
    assert defaults.status_code == 200
    assert defaults.json()["genetics"] is False
    assert defaults.json()["lab_extraction"] is True
    with no_policy_effects(monkeypatch) as effects:
        genetics = await client.get(
            f"/families/{case.denied_family_id}/genetic-variants", headers=headers
        )
    assert genetics.status_code == 404
    assert genetics.json() == {"detail": "feature not available"}
    effects.assert_zero()
    path = f"/families/{case.denied_family_id}/documents/{document['id']}"
    for suffix in ("extract", "lab-extract"):
        _assert_preview(await client.post(f"{path}/{suffix}", headers=headers), suffix)
    if not hosted():
        return  # the plan denial below needs the hosted billing extension
    case.prepared_feature = "lab_extraction"
    await case.set_denial("plan_off")
    flags = await client.get("/feature-flags", params=params, headers=headers)
    assert flags.status_code == 200
    assert flags.json()["lab_extraction"] is False
    with no_policy_effects(monkeypatch) as effects:
        for suffix in ("extract", "lab-extract"):
            denied = await client.post(f"{path}/{suffix}", headers=headers)
            assert denied.status_code == 404
            assert denied.json() == {"detail": "feature not available"}
    effects.assert_zero()


@pytest.mark.asyncio
async def test_hidden_preferences_compose_without_changing_server_authority(client):
    token, family_id, member_id = await _ctx(client, "s07-hidden@example.com")
    for key in ("genetics", "lab_extraction"):
        await set_flag(key, True)
    await _seed_variant(client, token, family_id, member_id)
    document = await _upload_public_text(client, token, family_id, member_id)
    headers = _auth(token)
    before = await client.get("/feature-flags", params={"family_id": family_id}, headers=headers)
    hidden = await client.patch(
        "/me", json={"hidden_features": ["genetics", "lab_extraction"]}, headers=headers
    )
    assert hidden.status_code == 200, hidden.text
    assert set(hidden.json()["hidden_features"]) == {"genetics", "lab_extraction"}
    after = await client.get("/feature-flags", params={"family_id": family_id}, headers=headers)
    assert before.status_code == after.status_code == 200
    assert before.json() == after.json()
    assert after.json()["genetics"] is True
    assert after.json()["lab_extraction"] is True
    genetics = await client.get(f"/families/{family_id}/genetic-variants", headers=headers)
    assert genetics.status_code == 200
    assert genetics.json()[0]["gene"] == "S07_SYNTHETIC_GENE"
    for suffix in ("extract", "lab-extract"):
        _assert_preview(
            await client.post(
                f"/families/{family_id}/documents/{document['id']}/{suffix}", headers=headers
            ),
            suffix,
        )


@pytest.mark.asyncio
async def test_viewer_reads_previews_but_cannot_save_and_source_controls_remain(
    client, monkeypatch
):
    token, family_id, member_id = await _ctx(client, "s07-owner@example.com")
    viewer, viewer_family_id, _ = await _ctx(client, "s07-viewer@example.com")
    await set_flag("genetics", True)
    await set_flag("lab_extraction", True)
    variant = await _seed_variant(client, token, family_id, member_id)
    document = await _upload_public_text(client, token, family_id, member_id)
    private = await client.post(
        f"/families/{family_id}/documents",
        files={"file": ("private.txt", TEXT, "text/plain")},
        data={"member_id": member_id, "exclude_from_processing": "true"},
        headers=_auth(token),
    )
    assert private.status_code == 201, private.text
    private_id = private.json()[0]["id"]
    blocked = await _upload_public_text(client, token, family_id, member_id)
    viewer_id = (await client.get("/me", headers=_auth(viewer))).json()["id"]
    async with db.SessionLocal() as session:
        session.add(
            Membership(user_id=UUID(viewer_id), family_id=UUID(family_id), role=Role.viewer)
        )
        (await session.get(Document, UUID(blocked["id"]))).scan_status = ScanStatus.blocked
        await session.commit()
    headers = _auth(viewer)
    assert (await client.get("/me", headers=headers)).json()["is_demo"] is False
    read = await client.get(f"/families/{family_id}/genetic-variants", headers=headers)
    assert read.status_code == 200
    assert read.json()[0]["id"] == variant["id"]
    for suffix in ("extract", "lab-extract"):
        _assert_preview(
            await client.post(
                f"/families/{family_id}/documents/{document['id']}/{suffix}", headers=headers
            ),
            suffix,
        )
        with no_policy_effects(monkeypatch) as effects:
            private_read = await client.post(
                f"/families/{family_id}/documents/{private_id}/{suffix}", headers=headers
            )
        assert private_read.status_code == 409
        assert private_read.json() == {
            "detail": {
                "code": "private_source",
                "message": "This document contains private information and cannot be processed.",
            }
        }
        effects.assert_zero()
        blocked_read = await client.post(
            f"/families/{family_id}/documents/{blocked['id']}/{suffix}", headers=headers
        )
        assert blocked_read.status_code == 410
        assert blocked_read.json() == {"detail": "file_blocked"}
        foreign = await client.post(
            f"/families/{viewer_family_id}/documents/{document['id']}/{suffix}", headers=headers
        )
        assert foreign.status_code == 404
    genetics_save = await client.post(
        f"/families/{family_id}/genetic-variants",
        json={"member_id": member_id, "gene": "S07_UNSAVED"},
        headers=headers,
    )
    assert genetics_save.status_code == 404
    assert genetics_save.json() == {"detail": "feature not available"}
    lab_save = await client.post(
        f"/families/{family_id}/lab-panels",
        json={
            "member_id": member_id,
            "document_id": document["id"],
            "panel_type": "custom",
            "panel_name": "Synthetic blood count",
            "collected_on": "2026-01-01",
            "results": [{"analyte": "hemoglobin", "value": 135, "unit": "g/L"}],
        },
        headers=headers,
    )
    assert lab_save.status_code == 403
    measurement_save = await client.post(
        f"/families/{family_id}/measurements",
        json={
            "member_id": member_id,
            "metric_type": "weight",
            "value": 71,
            "unit": "kg",
            "measured_at": "2026-01-01T12:00:00Z",
        },
        headers=headers,
    )
    assert measurement_save.status_code == 404
    assert measurement_save.json() == {"detail": "family not found"}
    assert (await client.get(f"/families/{family_id}/lab-panels", headers=headers)).json() == []
    assert (await client.get(f"/families/{family_id}/measurements", headers=headers)).json() == []

    # The same viewer role is insufficient for the shared demo identity: its extra
    # choke-point guard permits /extract but deliberately denies /lab-extract.
    async with db.SessionLocal() as session:
        (await session.get(User, UUID(viewer_id))).is_demo = True
        await session.commit()
    _assert_preview(
        await client.post(
            f"/families/{family_id}/documents/{document['id']}/extract", headers=headers
        ),
        "extract",
    )
    demo_lab = await client.post(
        f"/families/{family_id}/documents/{document['id']}/lab-extract", headers=headers
    )
    assert demo_lab.status_code == 403
    assert demo_lab.json() == {"detail": "the demo account is read-only"}
    assert (await client.get("/me", headers=headers)).status_code == 200


@pytest.mark.asyncio
async def test_genuine_invalid_auth_is_separate_from_feature_policy(client, monkeypatch):
    token, family_id, _ = await _ctx(client, "s07-auth@example.com")
    await set_flag("genetics", False)
    with no_policy_effects(monkeypatch) as effects:
        invalid = await client.get(
            f"/families/{family_id}/genetic-variants", headers=_auth("invalid-token")
        )
        denied = await client.get(f"/families/{family_id}/genetic-variants", headers=_auth(token))
    assert invalid.status_code == 401
    assert denied.status_code == 404
    assert denied.json() == {"detail": "feature not available"}
    effects.assert_zero()
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
