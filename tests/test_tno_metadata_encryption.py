"""Regression suite proving zero plaintext Tier-0 clinical metadata in SQL on TNO v3 vaults."""

from __future__ import annotations

import datetime
import time
import uuid

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.models.assessment import Assessment
from app.models.document import Document, DocumentType, ScanStatus
from app.models.family import FamilyMember
from app.models.immunization import Immunization
from app.models.lab import LabPanel, LabResult
from app.models.measurement import Measurement, MetricType
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import SignedGrantEpoch, VaultKeyBundle, seal_vault_grant
from app.services import search_index
from app.services.documents import UploadedFile, store_documents
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


def _grant_headers(
    epoch: SignedGrantEpoch, bundle: VaultKeyBundle, access: str, method: str, path: str
) -> dict[str, str]:
    grant = seal_vault_grant(
        epoch=epoch,
        bundle=bundle,
        bearer_token=access,
        method=method,
        path=path,
        timestamp=int(time.time()),
    )
    return {"Authorization": f"Bearer {access}", "X-Vault-Grant": grant}


async def test_tno_v3_blinds_and_encrypts_all_clinical_discriminators_filenames_and_names(client):
    ep_resp = await client.get("/auth/vault-epoch")
    epoch = SignedGrantEpoch.from_header_dict(ep_resp.json()["epoch"])

    reg = await _opaque_register_helper(
        client, email="tno-meta@example.com", password="Metadata-Zero-Plaintext-99!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    access: str = reg["tokens"]["access_token"]

    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )

    # 1. FamilyMember.display_name is "" in SQL, decrypted on API read
    m_path = f"/families/{fid}/members"
    m_resp = await client.post(
        m_path,
        headers=_grant_headers(epoch, bundle, access, "POST", m_path),
        json={"display_name": "Child Secret Name"},
    )
    assert m_resp.status_code == 201, m_resp.text
    child_id = uuid.UUID(m_resp.json()["id"])
    assert m_resp.json()["display_name"] == "Child Secret Name"

    # 2. LabPanel.panel_type + LabResult.analyte blinded with "h1:" in SQL, decrypted on read & trend
    lab_path = f"/families/{fid}/lab-panels"
    lab_resp = await client.post(
        lab_path,
        headers=_grant_headers(epoch, bundle, access, "POST", lab_path),
        json={
            "member_id": str(child_id),
            "panel_type": "sti_panel",
            "panel_name": "Confidential Serology",
            "collected_on": "2026-05-01",
            "results": [
                {"analyte": "hiv_ag_ab", "value_text": "Non-reactive", "ref_text": "Non-reactive"}
            ],
        },
    )
    assert lab_resp.status_code == 201, lab_resp.text
    assert lab_resp.json()["panel_type"] == "sti_panel"
    assert lab_resp.json()["results"][0]["analyte"] == "hiv_ag_ab"

    # 3. Immunization.vaccine_code blinded with "h1:" in SQL
    imm_path = f"/families/{fid}/immunizations"
    imm_resp = await client.post(
        imm_path,
        headers=_grant_headers(epoch, bundle, access, "POST", imm_path),
        json={"member_id": str(child_id), "vaccine_code": "hpv9", "given_on": "2026-05-02"},
    )
    assert imm_resp.status_code == 201, imm_resp.text
    assert imm_resp.json()["vaccine_code"] == "hpv9"

    # 4. Assessment.questionnaire_key blinded with "h1:" in SQL
    asm_path = f"/families/{fid}/assessments"
    asm_resp = await client.post(
        asm_path,
        headers=_grant_headers(epoch, bundle, access, "POST", asm_path),
        json={
            "member_id": str(child_id),
            "questionnaire_key": "phq9",
            "taken_on": "2026-05-03",
            "answers": {f"q{i}": 1 for i in range(1, 10)},
        },
    )
    assert asm_resp.status_code == 201, asm_resp.text
    assert asm_resp.json()["questionnaire_key"] == "phq9"

    asm_list = await client.get(
        f"{asm_path}?questionnaire_key=phq9",
        headers=_grant_headers(epoch, bundle, access, "GET", asm_path),
    )
    assert asm_list.status_code == 200
    assert len(asm_list.json()) == 1
    assert asm_list.json()[0]["questionnaire_key"] == "phq9"

    # 5. Measurement.custom_metric blinded with "h1:" in SQL
    meas_path = f"/families/{fid}/measurements"
    meas_resp = await client.post(
        meas_path,
        headers=_grant_headers(epoch, bundle, access, "POST", meas_path),
        json={
            "member_id": str(child_id),
            "metric_type": "other",
            "custom_metric": "lithium_serum",
            "value": 0.8,
            "unit": "mmol/L",
            "measured_at": "2026-05-04T09:00:00Z",
        },
    )
    assert meas_resp.status_code == 201, meas_resp.text
    assert meas_resp.json()["custom_metric"] == "lithium_serum"

    # 6. Document.filename & display_name redacted in SQL ("redacted.bin" / None)
    async with _appdb.SessionLocal() as db:
        grant_copy = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(reg["dk_std"]),
            dk_private=bytearray(reg["dk_priv"]),
            priv_vault_seed=bytearray(reg["pv_seed"]),
            priv_vault_private_seed=bytearray(reg["pvp_seed"]),
        )
        with with_vault_bundle(grant_copy):
            docs = await store_documents(
                db,
                family_id=fid,
                member_id=child_id,
                files=[
                    UploadedFile(
                        filename="HIV_Oncology_Biopsy.pdf",
                        content_type="application/pdf",
                        data=b"%PDF-1.4 test",
                    )
                ],
                document_type=DocumentType.lab_report,
                document_date=datetime.date(2026, 5, 5),
                exclude_from_processing=False,
                principal=Principal.user(str(uid)),
                scan_status=ScanStatus.clean,
            )
            doc_id = docs[0].id
            await db.commit()

    docs_path = f"/families/{fid}/documents"
    docs_resp = await client.get(
        docs_path, headers=_grant_headers(epoch, bundle, access, "GET", docs_path)
    )
    assert docs_resp.status_code == 200
    assert docs_resp.json()[0]["filename"] == "HIV_Oncology_Biopsy.pdf"

    # 7. Inspect raw SQL columns directly -> ZERO plaintext PHI anywhere at rest!
    async with _appdb.SessionLocal() as db:
        members_sql = (
            await db.scalars(select(FamilyMember).where(FamilyMember.family_id == fid))
        ).all()
        for m in members_sql:
            assert m.display_name == ""
            assert m.display_name_ciphertext is not None

        lp_sql = await db.scalar(select(LabPanel).where(LabPanel.family_id == fid))
        lr_sql = await db.scalar(select(LabResult).where(LabResult.family_id == fid))
        imm_sql = await db.scalar(select(Immunization).where(Immunization.family_id == fid))
        asm_sql = await db.scalar(select(Assessment).where(Assessment.family_id == fid))
        meas_sql = await db.scalar(
            select(Measurement).where(
                Measurement.family_id == fid, Measurement.metric_type == MetricType.other
            )
        )
        doc_sql = await db.get(Document, doc_id)

        assert (
            lp_sql is not None
            and lp_sql.panel_type.startswith("h1:")
            and "sti" not in lp_sql.panel_type
        )
        assert (
            lr_sql is not None and lr_sql.analyte.startswith("h1:") and "hiv" not in lr_sql.analyte
        )
        assert (
            imm_sql is not None
            and imm_sql.vaccine_code.startswith("h1:")
            and "hpv" not in imm_sql.vaccine_code
        )
        assert (
            asm_sql is not None
            and asm_sql.questionnaire_key.startswith("h1:")
            and "phq" not in asm_sql.questionnaire_key
        )
        assert (
            meas_sql is not None
            and meas_sql.custom_metric is not None
            and meas_sql.custom_metric.startswith("h1:")
        )
        assert (
            doc_sql is not None
            and doc_sql.filename == "redacted.bin"
            and doc_sql.display_name is None
        )

        # 8. Search index indexes LabPanel AND stores zero plaintext entries in _cache!
        search_index.clear_all()
        grant_copy2 = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(reg["dk_std"]),
            dk_private=bytearray(reg["dk_priv"]),
            priv_vault_seed=bytearray(reg["pv_seed"]),
            priv_vault_private_seed=bytearray(reg["pvp_seed"]),
        )
        with with_vault_bundle(grant_copy2):
            idx = await search_index.get_family_index(db, fid, Principal.user(str(uid)))
            hits = idx.search("serology", 10)
            assert any(h.kind == "lab_panel" and h.title == "Confidential Serology" for h in hits)

        cached = search_index._cache[str(fid)]
        assert cached.entries == []  # zero standing plaintext in LRU RAM cache!
        assert cached._sealed_blob is not None
