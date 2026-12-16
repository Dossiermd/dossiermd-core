"""A lab panel read from a private document is private too.

`update_panel` and document linking already inherit the document's privacy; `create_panel`
stored only the request's own flag, so a panel entered against a private lab report (a direct
API call, or a dialog left open while another device made the document private) was written
public: the archive carried that flag, the offline viewer's doctor report printed it, and a
tno_v3 family sealed it in the standard key slot.
"""

from __future__ import annotations

import uuid

import pytest

import app.db as db
from app.models.lab import LabPanel
from tests.test_documents import _auth, _ctx, _upload_bytes


@pytest.mark.asyncio
async def test_a_panel_created_against_a_private_document_is_private(client):
    token, fid, mid = await _ctx(client, f"lab-private-doc-{uuid.uuid4().hex}@example.com")
    up = await client.post(
        f"/families/{fid}/documents",
        files={"file": ("lab.txt", b"HbA1c 6.1 %", "text/plain")},
        data={"member_id": mid, "document_type": "lab_report", "exclude_from_processing": "true"},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    assert up.json()[0]["exclude_from_processing"] is True
    did = up.json()[0]["id"]

    created = await client.post(
        f"/families/{fid}/lab-panels",
        json={
            "member_id": mid,
            "panel_type": "custom",
            "panel_name": "From the private report",
            "collected_on": "2026-11-01",
            "document_id": did,
            "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%"}],
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["exclude_from_processing"] is True
    async with db.SessionLocal() as session:
        panel = await session.get(LabPanel, uuid.UUID(created.json()["id"]))
        assert panel is not None and panel.exclude_from_processing is True


@pytest.mark.asyncio
async def test_a_panel_against_a_public_document_keeps_its_own_flag(client):
    token, fid, mid = await _ctx(client, f"lab-public-doc-{uuid.uuid4().hex}@example.com")
    up = await _upload_bytes(client, token, fid, mid, "lab.txt", b"HbA1c 6.1 %", "text/plain")
    assert up.status_code == 201, up.text
    created = await client.post(
        f"/families/{fid}/lab-panels",
        json={
            "member_id": mid,
            "panel_type": "custom",
            "panel_name": "From the report",
            "collected_on": "2026-11-01",
            "document_id": up.json()[0]["id"],
            "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%"}],
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["exclude_from_processing"] is False
