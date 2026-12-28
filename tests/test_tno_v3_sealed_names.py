"""Names a device-held (``tno_v3``) family keeps only as ciphertext stay sealed in SQL, and the
readers that list them put the real names back.

- The Sharing overview titles links and schedules with the opened file and person names,
  never ``redacted.bin`` or a blank.
- ``create_unit`` seals the owner's own person name instead of writing it in clear.
- A move-out names the new family from the login, never from the person's sealed name.
"""

from __future__ import annotations

import datetime
import secrets
import uuid

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.api import sharing as sharing_api
from app.models.document import DocumentShareLink, DocumentType, ScanStatus
from app.models.family import Family, FamilyMember
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.user import User
from app.security.grant_context import vault_keys_unrecognised_exception, with_vault_bundle
from app.security.principal import Principal
from app.security.recovery import prepare_recovery_wrap
from app.security.rotation import build_tno_family_key
from app.security.tno_metadata import REDACTED_FILENAME, hydrate_member_display_names
from app.services.documents import UploadedFile, store_documents
from app.services.units import create_unit
from tests.recent_auth_cases import proof_headers
from tests.test_journal_egress import _move_out, _only_unit
from tests.test_journal_visibility import _auth, _ctx
from tests.test_moveout_recovery_guard import _login_member
from tests.test_tno_account_support import reauth_proof
from tests.test_tno_v3_plaintext_paths import Vault, _self_id, _statements, _vault

pytestmark = pytest.mark.asyncio


async def _sealed_document(v: Vault, member_id: uuid.UUID, filename: str) -> uuid.UUID:
    async with _appdb.SessionLocal() as db:
        with with_vault_bundle(v.bundle()):
            docs = await store_documents(
                db,
                family_id=v.fid,
                member_id=member_id,
                files=[
                    UploadedFile(
                        filename=filename, content_type="application/pdf", data=b"%PDF-1.4"
                    )
                ],
                document_type=DocumentType.lab_report,
                document_date=datetime.date(2026, 5, 5),
                exclude_from_processing=False,
                principal=Principal.user(str(v.uid)),
                scan_status=ScanStatus.clean,
            )
            await db.commit()
    return docs[0].id


async def test_sharing_overview_names_sealed_files_and_people(client, monkeypatch):
    v = await _vault(client, "tno-sealed-overview@example.com")
    me = await _self_id(v)
    doc_id = await _sealed_document(v, me, "Biopsy_Results.pdf")
    now = datetime.datetime.now(tz=datetime.UTC)
    expires = now + datetime.timedelta(days=7)
    async with _appdb.SessionLocal() as db:
        member = await db.get(FamilyMember, me)
        assert member is not None and member.display_name == ""
        assert member.display_name_ciphertext
        db.add(
            DocumentShareLink(
                family_id=v.fid,
                document_id=doc_id,
                token=secrets.token_hex(16),
                expires_at=expires,
                activated_at=now,
            )
        )
        db.add(
            ProfileShareLink(
                family_id=v.fid,
                member_id=me,
                token=secrets.token_hex(16),
                expires_at=expires,
                activated_at=now,
            )
        )
        template = ReportTemplate(family_id=v.fid, member_id=me, name="Monthly")
        db.add(template)
        await db.flush()
        db.add(
            ReportSchedule(
                family_id=v.fid,
                template_id=template.id,
                recipient_email="gp@example.com",
                cadence="monthly",
                next_run_at=expires,
            )
        )
        await db.commit()

    overview = await v.get(f"/families/{v.fid}/shares/overview")
    titles = {i["kind"]: i["title"] for i in overview["items"]}
    assert titles["document_link"] == "Biopsy_Results.pdf"
    assert titles["report_link"] == "Alice Patient"
    assert [s["title"] for s in overview["report_schedules"]] == ["Alice Patient"]
    assert REDACTED_FILENAME not in str(overview)

    # Without a vault grant the names stay sealed, but every link is still listed (and can be
    # revoked) under its fallback title, rather than the whole page failing with 428.
    path = f"/families/{v.fid}/shares/overview"
    locked = await client.get(path, headers={"Authorization": f"Bearer {v.access}"})
    assert locked.status_code == 200, locked.text
    titles = {i["kind"]: i["title"] for i in locked.json()["items"]}
    assert titles == {"document_link": "Shared file", "report_link": "Profile report"}

    # Any other refusal to open the vault keys (here the 403 for keys that fail the family's
    # commitments) leaves the overview listing its links the same way.
    async def _refuse(*_args, **_kwargs):
        raise vault_keys_unrecognised_exception(family_id=v.fid)

    monkeypatch.setattr(sharing_api, "open_tno_grant_cipher", _refuse)
    refused = await v.get(path)
    titles = {i["kind"]: i["title"] for i in refused["items"]}
    assert titles == {"document_link": "Shared file", "report_link": "Profile report"}


async def test_create_unit_seals_the_owner_name_on_a_device_held_family(client):
    name = "Sealed Owner Name"
    family_id = uuid.uuid4()
    async with _appdb.SessionLocal() as db:
        owner = User(email="tno-create-unit@example.com", password_hash="x", display_name=name)
        db.add(owner)
        await db.flush()
        prepared = await prepare_recovery_wrap(family_id)
        key, member_key, bundle = await build_tno_family_key(
            prepared, owner_user_id=owner.id, owner_pub_kem=None
        )
        assert member_key is None
        with _statements() as seen:
            family, _ = await create_unit(
                db,
                owner=owner,
                name="Owner family",
                is_personal=True,
                self_member_name=name,
                prepared_key=key,
                prepared=prepared,
            )
            await db.commit()
        assert not [params for params in seen if name in params]

        member = await db.scalar(select(FamilyMember).where(FamilyMember.family_id == family.id))
        assert member is not None and member.display_name == ""
        assert member.display_name_ciphertext
        with with_vault_bundle(bundle):
            await hydrate_member_display_names(db, family.id, [member])
        assert member.display_name == name


async def test_move_out_names_the_new_family_from_the_login(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "moveout-name-owner@example.com")
    moved, member_id = await _login_member(
        client, owner, unit_id, "moveout-name-moved@example.com", mail=mail
    )
    renamed = await client.patch(
        f"/families/{unit_id}/members/{member_id}",
        json={"display_name": "Person Name Only"},
        headers=_auth(owner),
    )
    assert renamed.status_code == 200, renamed.text
    login_name = (await client.get("/me", headers=_auth(moved))).json()["display_name"]
    assert login_name != "Person Name Only"

    await _move_out(client, moved, unit_id, member_id)
    new_unit = await _only_unit(client, moved)
    async with _appdb.SessionLocal() as db:
        family = await db.get(Family, uuid.UUID(new_unit))
    assert family is not None and family.name == login_name


async def test_a_saved_lab_panel_answers_with_its_name(client):
    """The answer re-reads the panel through the row the write already put the real names on, so
    the stored JSON must be unpacked whatever that row holds."""
    v = await _vault(client, "tno-sealed-panel@example.com")
    path = f"/families/{v.fid}/lab-panels"
    created = await v.post(
        path,
        {
            "member_id": str(await _self_id(v)),
            "panel_type": "lipid",
            "panel_name": "Lipid panel",
            "collected_on": "2026-05-01",
            "results": [{"analyte": "ldl", "value": 4.0, "unit": "mmol/L"}],
        },
    )
    assert (created["panel_name"], created["panel_type"]) == ("Lipid panel", "lipid")

    path = f"{path}/{created['id']}"
    for change, name in (
        ({"notes": "Fasting"}, "Lipid panel"),
        ({"panel_name": "Lipids (repeat)"}, "Lipids (repeat)"),
        ({"exclude_from_processing": True}, "Lipids (repeat)"),
    ):
        reply = await client.patch(path, headers=v.headers("PATCH", path), json=change)
        assert reply.status_code == 200, reply.text
        assert (reply.json()["panel_name"], reply.json()["panel_type"]) == (name, "lipid")


async def test_an_upload_answers_with_the_name_of_its_file(client):
    """Running the scan or the parse after the commit reloads the row, whose stored name is only
    a placeholder."""
    v = await _vault(client, "tno-sealed-upload@example.com")
    me = str(await _self_id(v))
    file = ("Biopsy_Results.txt", b"plain text result", "text/plain")

    path = f"/families/{v.fid}/documents"
    reply = await client.post(
        path,
        headers=v.headers("POST", path),
        files={"file": file},
        data={"member_id": me, "document_type": "lab_report", "display_name": "Biopsy"},
    )
    assert reply.status_code == 201, reply.text
    assert [(d["filename"], d["display_name"]) for d in reply.json()] == [
        ("Biopsy_Results.txt", "Biopsy")
    ]


@pytest.mark.parametrize("download", ["measurements/export.csv", "archive"])
async def test_a_download_can_be_narrowed_to_one_person(client, download):
    """Checking the filter must not open the family's key: its audit row would still be pending
    when the download starts its own transaction, which refuses to start over pending work."""
    email = "tno-one-person-download@example.com"
    v = await _vault(client, email)
    me = str(await _self_id(v))
    await v.post(
        f"/families/{v.fid}/measurements",
        {"member_id": me, "metric_type": "weight", "value": 71.5, "unit": "kg"},
    )
    account = {
        "email": email,
        "password": "Plaintext-Paths-Zero-99!",
        "tokens": v.reg["tokens"],
    }
    path = f"/families/{v.fid}/{download}"
    headers = await proof_headers(
        client, v.headers("GET", path), v.fid, proof=await reauth_proof(client, account)
    )
    reply = await client.get(path, headers=headers, params={"member_id": me})
    assert reply.status_code == 200, reply.text
    assert b"71.5" in reply.content or reply.content[:2] == b"PK"
