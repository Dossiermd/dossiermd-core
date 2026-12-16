"""One-shot capture of record artifacts from before record date precision (never collected by default).

Run ONLY against the pre-precision tree named in ``provenance.json`` (see README.md):

    DM_CAPTURE_RECORD_PRECISION_LEGACY=1 python -m pytest -p no:cacheprovider -q \
        tests/fixtures/record_precision_legacy/capture.py

It writes the four payloads, ``provenance.json`` and ``SHA256SUMS`` beside this file using the
real writers of that tree. Re-running it with later code would produce NEW-writer bytes, which
is exactly what the frozen fixtures must not be, so it refuses when the precision columns exist.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import uuid

import pytest

from app import db
from app.backup.archive import create_backup, create_backup_archive
from app.export.exporter import export_family
from app.export.portable import build_portable_archive
from app.models.record import MedicalRecord
from app.security.principal import Principal
from app.services.feature_flags import PolicyActor
from tests.account_acceptance import valid_acceptance

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parents[2]
SOURCES = (
    "app/models/record.py",
    "app/services/records.py",
    "app/api/records.py",
    "app/backup/archive.py",
    "app/backup/validation.py",
    "app/export/exporter.py",
    "app/export/importer.py",
    "app/export/portable.py",
    "app/export/fhir.py",
)
SOURCE_KMS_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="  # tests/conftest.py default
DESTINATION_KMS_KEY = base64.b64encode(b"\x07" * 32).decode()
RECORDS = [
    {
        "record_type": "condition",
        "title": "Legacy January day",
        "occurred_on": "2015-01-01",
        "occurred_on_approximate": False,
    },
    {
        "record_type": "condition",
        "title": "Legacy approximate day",
        "occurred_on": "2020-04-03",
        "occurred_on_approximate": True,
    },
    {"record_type": "note", "title": "Legacy unknown date", "body": "Synthetic note body"},
    {
        "record_type": "condition",
        "title": "Legacy coded condition",
        "occurred_on": "2020-04-03",
        "ended_on": "2021-05-06",
        "code_system": "icd10",
        "code": "E11",
        "code_display": "Type 2 diabetes mellitus",
        "details": {"severity": "mild"},
    },
    {
        "record_type": "condition",
        "title": "Legacy private original",
        "occurred_on": "2026-03-29",
        "exclude_from_processing": True,
    },
]

pytestmark = pytest.mark.skipif(
    os.environ.get("DM_CAPTURE_RECORD_PRECISION_LEGACY") != "1",
    reason="explicit one-shot legacy fixture capture",
)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_capture_legacy_record_artifacts(client):
    assert "date_precision" not in MedicalRecord.__table__.c, (
        "refusing: the precision columns exist"
    )
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "legacy-capture@example.com",
            "password": "correct horse battery staple",
            "display_name": "Synthetic Patient",
            "family_name": "Synthetic Unit",
            "country": "GB",
        },
    )
    assert reg.status_code == 201, reg.text
    token, recovery = reg.json()["access_token"], reg.json()["recovery_code"]
    family = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{family}/members", headers=_auth(token))).json()
    member = next(m for m in members if m["is_self"])["id"]
    expected = []
    for spec in RECORDS:
        created = await client.post(
            f"/families/{family}/records", headers=_auth(token), json={"member_id": member, **spec}
        )
        assert created.status_code == 201, created.text
        out = created.json()
        expected.append(
            {
                key: out[key]
                for key in (
                    "id",
                    "member_id",
                    "record_type",
                    "title",
                    "body",
                    "occurred_on",
                    "occurred_on_approximate",
                    "ended_on",
                    "code_system",
                    "code",
                    "code_display",
                    "details",
                    "exclude_from_processing",
                )
            }
        )
    family_id = uuid.UUID(family)
    principal = Principal.worker("legacy-capture")
    payloads: dict[str, bytes] = {}
    async with db.SessionLocal() as session:
        v1 = await create_backup(session, family_id, principal)
        await session.commit()
        payloads["backup-v1.json"] = json.dumps(v1, indent=1, sort_keys=True).encode()
        spool, _ = await create_backup_archive(session, family_id, principal)
        await session.commit()
        payloads["backup-v2.zip"] = spool.read()
        spool.close()
        readable = await export_family(session, family_id, principal, fmt="json")
        await session.commit()
        payloads["export.json"] = json.dumps(readable, indent=1, sort_keys=True).encode()
        spool, _ = await build_portable_archive(
            session,
            family_id,
            principal,
            export_actor=PolicyActor(None, export_mode="operator"),
        )
        await session.commit()
        payloads["portable.zip"] = spool.read()
        spool.close()
    for name, data in payloads.items():
        (HERE / name).write_bytes(data)
    # The full 40-character pre-precision revision, supplied by the operator (`git rev-parse HEAD`).
    revision = os.environ["DM_CAPTURE_SOURCE_REVISION"]
    provenance = {
        "package": "record-date-precision",
        "phase": "before-record-date-precision",
        "source_revision": revision,
        "record_precision_columns_present": False,
        "recovery_phrase": recovery,
        "family_id": family,
        "source_kms_key": SOURCE_KMS_KEY,
        "destination_kms_key": DESTINATION_KMS_KEY,
        "expected_records": expected,
        "source_module_sha256": {
            path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in SOURCES
        },
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()},
    }
    (HERE / "provenance.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
    rel = HERE.relative_to(ROOT)
    sums = [
        f"{hashlib.sha256((HERE / name).read_bytes()).hexdigest()}  {rel / name}"
        for name in (*sorted(payloads), "provenance.json")
    ]
    (HERE / "SHA256SUMS").write_text("\n".join(sums) + "\n")
