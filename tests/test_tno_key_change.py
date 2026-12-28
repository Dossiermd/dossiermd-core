"""Changing a ``tno_v3`` family's keys: nothing is lost, and nothing the old keys open is left.

Every lookup by name still finds its rows, entries that arrived while nobody was signed in are
kept, and whatever holds a copy of the old keys ends or asks a device for new ones."""

from __future__ import annotations

import datetime
import re
import secrets
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import LargeBinary, select, update
from sqlalchemy.orm import undefer

from app import db
from app.config import get_settings
from app.models.base import Base
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.document import Document, DocumentType, ScanStatus
from app.models.family import Invitation, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey, VaultBatch
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundStatus, InboundVia
from app.models.integration import Integration
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MetricType,
)
from app.models.outward import BLOB_DELETED, OutwardBlob, OutwardSource
from app.models.report import ReportSchedule
from app.models.schedule import CalendarEvent
from app.models.user import User
from app.security import outward_seal as seal
from app.security import rotation
from app.security.boundary import open_public_family_cipher
from app.security.envelope import FamilyCipher, decrypt_with_file_dek
from app.security.grant_context import BACKGROUND_WRITE_HEADER, with_vault_bundle
from app.security.principal import Principal
from app.security.rotation import BLIND_COLUMNS, ENCRYPTED_MODELS, rotate_tno_family_keys
from app.security.tno_metadata import blind_if_strict, is_blinded
from app.services import oauth_health
from app.services.blob_codec import compress_blob, decompress_blob
from app.services.documents import UploadedFile, load_document_blob, store_documents
from app.services.inbound_mail.storage import decrypt_raw, put_raw
from app.services.measurement_compaction import compact_family
from app.services.report_schedule import RESEAL_REQUIRED_STATUS
from tests.key_change_helpers import ChangedDevice, bundle_of, change_keys, new_keys
from tests.outward_helpers import Device, device_member
from tests.recovery_service import hsm  # noqa: F401
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_outward_emergency import _pair
from tests.test_outward_schedules import _prepare, _schedule

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]

METRIC = "lithium_serum"
NOW = datetime.datetime.now(datetime.UTC)
SERIES = {
    "metric_type": "other",
    "custom_metric": METRIC,
    "start": "2026-05-01",
    "end": "2026-05-10",
}


def _cipher(reg: dict, epoch: int) -> FamilyCipher:
    return FamilyCipher(
        family_id=str(reg["family_id"]),
        _dek=bytearray(reg["dk_std"]),
        _dk_private=bytearray(reg["dk_priv"]),
        key_epoch=epoch,
        strict_versioned=True,
    )


async def _ok(response) -> dict:  # type: ignore[no-untyped-def]
    assert response.status_code in (200, 201), response.text
    return response.json()


async def _put(dev: Device, path: str, body: dict) -> dict:
    return await _ok(await dev.client.put(path, json=body, headers=dev.headers("PUT", path)))


async def _named_rows(dev: Device, mid: str) -> None:
    """One row in every table that is looked up by a name the server only holds as a token."""
    base = f"/families/{dev.fid}"
    lab = {"analyte": "hiv_ag_ab", "value_text": "Non-reactive", "ref_text": "Non-reactive"}
    reading = {"member_id": mid, "metric_type": "other", "custom_metric": METRIC}
    for path, body in (
        (
            "lab-panels",
            {
                "member_id": mid,
                "panel_type": "sti_panel",
                "panel_name": "Serology",
                "collected_on": "2026-05-01",
                "results": [lab],
            },
        ),
        ("immunizations", {"member_id": mid, "vaccine_code": "hpv9", "given_on": "2026-05-02"}),
        (
            "assessments",
            {
                "member_id": mid,
                "questionnaire_key": "phq9",
                "taken_on": "2026-05-03",
                "answers": {f"q{i}": 1 for i in range(1, 10)},
            },
        ),
        (
            "measurements",
            reading | {"value": 0.8, "unit": "mmol/L", "measured_at": "2026-05-04T09:00:00Z"},
        ),
        ("measurement-annotations", reading | {"at": "2026-05-04T09:00:00Z", "note": "New dose"}),
        (
            "events",
            {
                "member_id": mid,
                "event_type": "measurement",
                "scheduled_for": "2027-05-04",
                "title": "Measure",
                "metric_type": "other",
                "custom_metric": METRIC,
            },
        ),
        (
            "events",
            {
                "member_id": mid,
                "event_type": "assessment",
                "scheduled_for": "2027-05-05",
                "title": "Retake",
                "questionnaire_key": "phq9",
            },
        ),
    ):
        await _ok(await dev.post(f"{base}/{path}", body))
    await _put(dev, f"{base}/metric-ranges", reading | {"unit": "mmol/L", "low": 0.6, "high": 1.0})


async def test_every_lookup_by_name_finds_its_rows_under_the_new_keys(client):
    dev, mid = await device_member(client, "key-names")
    await _named_rows(dev, mid)
    fid, reg = dev.fid, dev.reg
    old_token = blind_if_strict(_cipher(reg, 1), "custom_metric", METRIC)
    async with db.SessionLocal() as session:
        # A series nobody can name any more: its cached day goes, and is built again.
        session.add(
            MeasurementDailyRollup(
                family_id=fid,
                member_id=uuid.UUID(mid),
                metric_type=MetricType.other,
                custom_metric="h1:" + "0" * 32,
                day=datetime.date(2020, 1, 1),
                payload_ciphertext=b"",
            )
        )
        blob = OutwardBlob(
            family_id=fid,
            purpose="report",
            state="active",
            flags=1,
            as_of=NOW,
            expires_at=NOW + datetime.timedelta(days=1),
        )
        session.add(blob)
        await session.flush()
        for token in (old_token, "h1:" + "0" * 32):
            session.add(
                OutwardSource(
                    blob_id=blob.id,
                    family_id=fid,
                    kind="series",
                    metric_type="other",
                    custom_metric=token,
                )
            )
        await session.commit()

    fresh, args = new_keys(reg)
    assert await change_keys(reg, args) == 2

    names = {
        "custom_metric": METRIC,
        "questionnaire_key": "phq9",
        "panel_type": "sti_panel",
        "analyte": "hiv_ag_ab",
        "vaccine_code": "hpv9",
    }
    after = _cipher(fresh, 2)
    async with db.SessionLocal() as session:
        for model, attr, domain in BLIND_COLUMNS:
            if model is MeasurementChunk:
                continue  # its own test below
            column = getattr(model, attr)
            tokens = set(
                await session.scalars(
                    select(column).where(model.family_id == fid, column.is_not(None))
                )
            )
            expected = blind_if_strict(after, domain, names[domain])
            assert tokens == {expected}, model.__tablename__

    changed = ChangedDevice(client, fresh, dev.access)
    readings = await changed.client.get(
        f"/families/{fid}/measurements",
        params=SERIES | {"member_id": mid},
        headers=changed.headers("GET", f"/families/{fid}/measurements"),
    )
    assert [m["value"] for m in await _ok(readings)] == [0.8]
    events = await _ok(await changed.get(f"/families/{fid}/events"))
    assert {e["custom_metric"] for e in events} == {METRIC, None}
    assert {e["questionnaire_key"] for e in events} == {"phq9", None}


async def test_a_name_that_cannot_be_read_stops_the_change(client):
    dev, mid = await device_member(client, "key-noname")
    await _named_rows(dev, mid)
    async with db.SessionLocal() as session:
        await session.execute(
            update(Measurement)
            .where(Measurement.family_id == dev.fid)
            .values(custom_metric="h1:" + "0" * 32)
        )
        row = await session.scalar(select(Measurement).where(Measurement.family_id == dev.fid))
        assert row is not None
        cipher = _cipher(dev.reg, 1)
        row.value_ciphertext = cipher.encrypt_str(
            '{"value": 0.8}', context=row.aad_context("value_ciphertext")
        )
        await session.commit()
    _, args = new_keys(dev.reg)
    with pytest.raises(RuntimeError, match=r"measurements\.custom_metric"):
        await change_keys(dev.reg, args)
    async with db.SessionLocal() as session:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == dev.fid))
        assert fk is not None and fk.key_epoch == 1


async def test_a_packed_series_keeps_its_name(client):
    dev, mid = await device_member(client, "key-chunk")
    day = datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(days=100)
    await _ok(
        await dev.post(
            f"/families/{dev.fid}/measurements/batch",
            {
                "source": "device",
                "measurements": [
                    {
                        "member_id": mid,
                        "metric_type": "other",
                        "custom_metric": METRIC,
                        "unit": "mmol/L",
                        "value": 0.5,
                        "measured_at": f"{day}T{6 + i // 12:02d}:{(i * 5) % 60:02d}:00Z",
                    }
                    for i in range(30)
                ],
            },
        )
    )
    async with db.SessionLocal() as session:
        with with_vault_bundle(bundle_of(dev.reg, 1)):
            stats = await compact_family(
                session,
                dev.fid,
                mode="on",
                now=datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=25),
            )
    assert stats.chunks_written == 1
    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    changed = ChangedDevice(client, fresh, dev.access)
    path = f"/families/{dev.fid}/measurements"
    found = await client.get(
        path,
        params={
            "member_id": mid,
            "metric_type": "other",
            "custom_metric": METRIC,
            "start": str(day - datetime.timedelta(days=1)),
            "end": str(day + datetime.timedelta(days=1)),
        },
        headers=changed.headers("GET", path),
    )
    assert len(await _ok(found)) == 30


async def _arrives_unattended(dev: Device, mid: str) -> None:
    """A reading a phone sends in the background, with no keys: sealed to the vault key."""
    sent = await dev.client.post(
        f"/families/{dev.fid}/measurements",
        json={
            "member_id": mid,
            "metric_type": "other",
            "custom_metric": METRIC,
            "value": 0.7,
            "unit": "mmol/L",
            "measured_at": "2026-05-04T09:00:00Z",
        },
        headers=dev.bare() | {BACKGROUND_WRITE_HEADER: "1"},
    )
    assert sent.status_code == 201, sent.text


async def test_entries_that_arrived_unattended_are_kept(client):
    dev, mid = await device_member(client, "key-pending")
    await _arrives_unattended(dev, mid)
    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    changed = ChangedDevice(client, fresh, dev.access)
    path = f"/families/{dev.fid}/measurements"
    found = await client.get(
        path,
        params=SERIES | {"member_id": mid},
        headers=changed.headers("GET", path),
    )
    assert [m["value"] for m in await _ok(found)] == [0.7]
    async with db.SessionLocal() as session:
        assert await session.scalar(select(VaultBatch.id)) is None


async def test_an_entry_that_cannot_be_opened_stops_the_change(client):
    dev, mid = await device_member(client, "key-stuck")
    await _arrives_unattended(dev, mid)
    async with db.SessionLocal() as session:
        row = await session.scalar(select(Measurement).where(Measurement.family_id == dev.fid))
        assert row is not None
        row.value_ciphertext = row.value_ciphertext[:-1] + bytes([row.value_ciphertext[-1] ^ 1])
        await session.commit()
    _, args = new_keys(dev.reg)
    with pytest.raises(rotation.KeyChangeRefused, match="cannot be opened"):
        await change_keys(dev.reg, args)


async def test_a_connector_keeps_its_own_key_and_a_file_is_not_rewritten(client):
    dev, mid = await device_member(client, "key-files")
    principal = Principal.user(str(dev.reg["user_id"]))
    data = b"%PDF-1.4 a scan"
    async with db.SessionLocal() as session:
        integration = Integration(
            family_id=dev.fid,
            member_id=uuid.UUID(mid),
            connected_by_user_id=dev.reg["user_id"],
            provider="oura",
            status="active",
            credentials_ciphertext=b"",
        )
        session.add(integration)
        await session.flush()
        await oauth_health.store_bundle(session, integration, {"access_token": "tok"}, principal)
        with with_vault_bundle(bundle_of(dev.reg, 1)):
            documents = await store_documents(
                session,
                family_id=dev.fid,
                member_id=uuid.UUID(mid),
                files=[
                    UploadedFile(filename="scan.pdf", content_type="application/pdf", data=data)
                ],
                document_type=DocumentType.lab_report,
                document_date=None,
                exclude_from_processing=False,
                principal=principal,
                scan_status=ScanStatus.clean,
            )
        await session.commit()
        connector_id, document_id = integration.id, documents[0].id
        credentials = integration.credentials_ciphertext
        before = await session.get(
            Document,
            document_id,
            options=[undefer(Document.content_ciphertext)],
            populate_existing=True,
        )
        assert before is not None and before.wrapped_file_dek is not None
        content, ref, file_key = (
            before.content_ciphertext,
            before.storage_ref,
            before.wrapped_file_dek,
        )

    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)

    async with db.SessionLocal() as session:
        integration = await session.get(Integration, connector_id)
        assert integration is not None and integration.credentials_ciphertext == credentials
        bundle = await oauth_health._load_bundle(session, integration, principal)
        assert bundle["access_token"] == "tok"
        document = await session.get(
            Document, document_id, options=[undefer(Document.content_ciphertext)]
        )
        assert document is not None and document.wrapped_file_dek is not None
        assert (document.content_ciphertext, document.storage_ref) == (content, ref)
        assert document.wrapped_file_dek != file_key
        with pytest.raises(InvalidTag):
            _cipher(dev.reg, 1).unwrap_file_dek(document.wrapped_file_dek, doc_id=document_id)
        new_key = _cipher(fresh, 2).unwrap_file_dek(document.wrapped_file_dek, doc_id=document_id)
        stored = await load_document_blob(session, document)
        opened = decrypt_with_file_dek(new_key, stored, family_id=str(dev.fid), doc_id=document_id)
        assert decompress_blob(opened) == data


async def test_a_sealed_schedule_stops_and_asks_for_a_new_password(client):
    dev, mid = await device_member(client, "key-schedule")
    schedule, keys = await _schedule(dev, mid)
    prepared = await _prepare(dev, schedule["id"], keys)
    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    async with db.SessionLocal() as session:
        row = await session.get(ReportSchedule, uuid.UUID(schedule["id"]))
        blob = await session.get(OutwardBlob, uuid.UUID(prepared["blob_id"]))
        assert row is not None and blob is not None
        assert row.active is False and row.last_status == RESEAL_REQUIRED_STATUS
        assert (row.wrapped_schedule_key, row.kdf_salt, row.kdf_params, row.auth_verifier) == (
            None,
        ) * 4
        assert blob.state == BLOB_DELETED
    listed = await ChangedDevice(client, fresh, dev.access).get(
        f"/families/{dev.fid}/report-schedules"
    )
    assert (await _ok(listed))[0]["password_set"] is False


async def _grant_row(gid: str) -> BreakGlassGrant:
    async with db.SessionLocal() as session:
        row = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert row is not None
        return row


async def test_emergency_access_this_family_gave_asks_its_creator_for_new_keys(client, hsm):  # noqa: F811
    owner, contact = await _pair(client)
    gid = await owner.grant(delay_hours=24)
    snapshot = await owner.snapshot(gid)
    asked = await contact.post(
        f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}",
        {"member_id": owner.mid},
    )
    assert asked.status_code == 201, asked.text

    fresh, args = new_keys(owner.dev.reg)
    await change_keys(owner.dev.reg, args)

    row = await _grant_row(gid)
    assert row.active is True and row.epoch_released is True
    async with db.SessionLocal() as session:
        request = await session.get(BreakGlassRequest, uuid.UUID(asked.json()["id"]))
        blob = await session.get(OutwardBlob, uuid.UUID(snapshot))
        assert request is not None and request.status == "cancelled"
        assert blob is not None and blob.state == BLOB_DELETED
    # The creator's device still reads what was approved, so it can renew without asking.
    assert row.wrapped_emergency_key is not None and row.sealed_approval is not None
    aad = seal.emergency_key_aad(row.id, 1)
    slot, k = seal.unwrap_under_family_key(
        fresh["dk_std"], value=row.wrapped_emergency_key, aad=aad
    )
    assert (slot, k) == (seal.SLOT_STANDARD, owner.k[1])
    approval_aad = seal.approval_aad(row.family_id, row.id)
    assert seal.unwrap_under_family_key(
        fresh["dk_std"], value=row.sealed_approval, aad=approval_aad
    ) == seal.unwrap_under_family_key(
        owner.dev.reg["dk_std"], value=owner.approvals[1], aad=approval_aad
    )
    with pytest.raises((InvalidTag, seal.EnvelopeError)):
        seal.unwrap_under_family_key(
            owner.dev.reg["dk_std"], value=row.wrapped_emergency_key, aad=aad
        )
    owner.dev = ChangedDevice(client, fresh, owner.dev.access)
    renewed = await owner.patch(
        gid, {"emergency_keys": await owner.keys(row.id, 2, delay_hours=24)}
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["rekey_required"] is False
    # The timer of the cancelled request does not stand in the way of a new one.
    again = await contact.post(
        f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}",
        {"member_id": owner.mid},
    )
    assert again.status_code == 201, again.text


async def test_emergency_access_this_family_receives_waits_for_the_giving_family(client, hsm):  # noqa: F811
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await owner.snapshot(gid)
    before = await _grant_row(gid)
    _, args = new_keys(contact.reg)
    await change_keys(contact.reg, args)
    row = await _grant_row(gid)
    assert row.active is True and row.epoch_released is True
    assert row.wrapped_share_a is None  # it opened with the replaced vault key
    # The giving family's own key did not change, so its copy is left alone.
    assert row.wrapped_emergency_key == before.wrapped_emergency_key
    [listed] = await _ok(await owner.dev.get(f"/families/{owner.dev.fid}/break-glass-grants"))
    assert listed["rekey_required"] is True
    refused = await contact.client.post(
        f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}",
        json={"member_id": owner.mid},
        headers=contact.bare(),
    )
    assert refused.status_code == 404, refused.text


async def test_a_waiting_invitation_that_carries_the_keys_ends(client):
    dev, _mid = await device_member(client, "key-invite")
    expires = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=7)
    async with db.SessionLocal() as session:
        carrying, plain = (
            Invitation(
                family_id=dev.fid,
                invited_by_user_id=dev.reg["user_id"],
                email=f"{kind}@example.com",
                role=Role.member,
                kind=kind,
                token=secrets.token_hex(32),
                expires_at=expires,
                wrapped_graduation_bundle=bundle,
            )
            for kind, bundle in (("graduation", b"\x01" * 60), ("join", None))
        )
        session.add_all([carrying, plain])
        await session.commit()
        ids = carrying.id, plain.id
    _, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    async with db.SessionLocal() as session:
        carrying_row, plain_row = [await session.get(Invitation, i) for i in ids]
        assert carrying_row is not None and plain_row is not None
        assert carrying_row.status == "revoked" and carrying_row.wrapped_graduation_bundle is None
        assert plain_row.status == "pending"


@pytest.mark.parametrize("broken", ["signature", "vault", "recovery", "epoch", "stranger"])
async def test_a_malformed_change_is_refused_before_anything_moves(client, broken):
    dev, _mid = await device_member(client, "key-bad")
    uid = dev.reg["user_id"]
    _, args = new_keys(dev.reg, epoch=3 if broken == "epoch" else 2)
    if broken == "signature":
        args["member_wraps"][uid] = (*args["member_wraps"][uid][:2], b"\x00" * 64)
    elif broken == "vault":
        args["new_pub_vault_sig"] = args["new_pub_vault_private_sig"]
    elif broken == "recovery":
        args["recovery_wrapped"] = args["recovery_wrapped"][:-1]
    elif broken == "stranger":
        args["member_wraps"][uuid.uuid4()] = args["member_wraps"][uid]
    async with db.SessionLocal() as session:
        before = await session.scalar(
            select(FamilyMemberKey.wrapped_vk).where(FamilyMemberKey.family_id == dev.fid)
        )
    with pytest.raises(ValueError):
        await change_keys(dev.reg, args)
    async with db.SessionLocal() as session:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == dev.fid))
        assert fk is not None and fk.key_epoch == 1
        assert before == await session.scalar(
            select(FamilyMemberKey.wrapped_vk).where(FamilyMemberKey.family_id == dev.fid)
        )


# Every binary column outside ENCRYPTED_MODELS and ``*_ciphertext``, with what a key change does.
KEY_CHANGE_RULE = {
    "family_keys": "replaced: pub_vault*, recovery_*, kc_*; wrapped_dek is server custody only",
    "family_member_keys": "replaced by the new member copies",
    "users": "each person's own login keys, not the family's",
    "webauthn_credentials": "each person's own login, not the family's",
    "auth_sessions": "a login session, not the family's",
    "refresh_credentials": "a login session, not the family's",
    "admin_webauthn_credentials": "operators' own login",
    "admin_webauthn_challenges": "operators' own login",
    "secops_blocks": "server hashes, no family key",
    "secops_events": "server hashes, no family key",
    "secops_mutes": "server hashes, no family key",
    "inbound_messages.worker_staging_envelope": "sealed to the server's own mail worker",
    "outward_blobs": "sealed under a link's, a schedule's or an emergency key, never the family's",
    "profile_share_links": "the reader's password check",
    "document_share_links": "the reader's password check",
    "personal_access_tokens.wrapped_dk_standard": "the token is revoked",
    "mcp_tokens.wrapped_dk_standard": "the token is revoked",
    "break_glass_grants": "moved, dropped or renewed: _renew_emergency_access",
    "export_jobs.artifact_bytes": "retired: _retire_export_artifacts",
    "invitations.wrapped_graduation_bundle": "the invitation is revoked",
    "invitations.graduation_key": "public, used only while the revoked invitation was pending",
    "report_schedules": "cleared until a new password: _pause_sealed_schedules",
    "shared_records": "_rewrap_shared_ceks",
    "vault_batches": "folded under the family key first",
}


async def test_every_key_bearing_column_has_a_rule_for_a_key_change():
    """A new binary column must say what happens to it when a family's keys change."""
    registered = {(s.model.__tablename__, f.attr) for s in ENCRYPTED_MODELS for f in s.fields}
    unruled = [
        f"{table.name}.{column.name}"
        for table in Base.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, LargeBinary)
        and (table.name, column.name) not in registered
        and not column.name.endswith("_ciphertext")
        and not {table.name, f"{table.name}.{column.name}"} & KEY_CHANGE_RULE.keys()
    ]
    assert unruled == []


async def test_every_column_that_can_hold_an_index_token_is_re_indexed():
    names = {attr for _, attr, _ in BLIND_COLUMNS}
    covered = {(model.__tablename__, attr) for model, attr, _ in BLIND_COLUMNS}
    declared = {
        (table.name, column.name)
        for table in Base.metadata.tables.values()
        for column in table.columns
        if column.name in names
    }
    assert declared <= covered
    # Every domain a writer blinds under is one the change knows.
    app = Path(__file__).resolve().parents[1] / "app"
    used = {
        domain
        for path in app.rglob("*.py")
        for domain in re.findall(
            r'blind_if_strict\(\s*\w+,\s*"(\w+)"', path.read_text(encoding="utf-8")
        )
    }
    assert used <= {domain for _, _, domain in BLIND_COLUMNS}


async def _event(dev: Device, mid: str) -> str:
    made = await dev.post(
        f"/families/{dev.fid}/events",
        {
            "member_id": mid,
            "event_type": "measurement",
            "scheduled_for": "2027-05-04",
            "title": "Measure",
            "metric_type": "other",
            "custom_metric": METRIC,
        },
    )
    return (await _ok(made))["id"]


async def _edit(dev: Device, event_id: str, body: dict) -> dict:
    path = f"/families/{dev.fid}/events/{event_id}"
    return await _ok(await dev.client.patch(path, json=body, headers=dev.headers("PATCH", path)))


async def _event_row(event_id: str) -> CalendarEvent:
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert row is not None
        return row


async def test_an_edited_reminder_keeps_its_name_and_never_stores_it_plain(client):
    dev, mid = await device_member(client, "key-edited")
    event_id = await _event(dev, mid)
    assert (await _edit(dev, event_id, {"title": "Measure again"}))["custom_metric"] == METRIC
    [listed] = await _ok(await dev.get(f"/families/{dev.fid}/events"))
    assert listed["custom_metric"] == METRIC
    renamed = await _edit(dev, event_id, {"custom_metric": "Ferritin"})
    assert renamed["custom_metric"] == "Ferritin"
    row = await _event_row(event_id)
    assert row.custom_metric == blind_if_strict(_cipher(dev.reg, 1), "custom_metric", "Ferritin")
    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    changed = ChangedDevice(client, fresh, dev.access)
    [listed] = await _ok(await changed.get(f"/families/{dev.fid}/events"))
    assert (listed["title"], listed["custom_metric"]) == ("Measure again", "Ferritin")
    cleared = await _edit(changed, event_id, {"metric_type": "weight"})
    assert cleared["custom_metric"] is None
    assert (await _event_row(event_id)).custom_metric is None


async def test_a_nameless_reminder_does_not_stop_the_change(client):
    dev, mid = await device_member(client, "key-nameless")
    event_id = await _event(dev, mid)
    async with db.SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event_id))
        assert row is not None
        row.title_ciphertext = _cipher(dev.reg, 1).encrypt_str(
            "Measure", context=row.aad_context("title_ciphertext")
        )
        await session.commit()
    _, args = new_keys(dev.reg)
    before = (await _event_row(event_id)).custom_metric
    await change_keys(dev.reg, args)
    # Still a named series, so another custom reading never marks it done.
    after = (await _event_row(event_id)).custom_metric
    assert is_blinded(after) and after != before


async def test_search_works_right_after_the_change(client):
    dev, mid = await device_member(client, "key-search")
    await _event(dev, mid)
    path = f"/families/{dev.fid}/search"
    params = {"q": "Measure"}
    found = await client.get(path, params=params, headers=dev.headers("GET", path))
    hits = await _ok(found)
    assert hits["hits"]
    fresh, args = new_keys(dev.reg)
    await change_keys(dev.reg, args)
    changed = ChangedDevice(client, fresh, dev.access)
    again = await client.get(path, params=params, headers=changed.headers("GET", path))
    assert await _ok(again) == hits


async def test_a_deactivated_login_gets_no_copy(client):
    dev, _mid = await device_member(client, "key-active")
    other, _ = await device_member(client, "key-inactive")
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=other.reg["user_id"], family_id=dev.fid, role=Role.member))
        session.add(
            FamilyMemberKey(
                family_id=dev.fid,
                user_id=other.reg["user_id"],
                key_epoch=1,
                wrapped_vk=b"\x01" * 1276,
                signer_user_id=dev.reg["user_id"],
                signature=b"\x01" * 64,
            )
        )
        await session.commit()
    _, alone = new_keys(dev.reg)
    with pytest.raises(ValueError, match="exactly the members"):
        await change_keys(dev.reg, alone)
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == other.reg["user_id"]).values(is_active=False)
        )
        await session.commit()
    assert await change_keys(dev.reg, alone) == 2


async def test_a_change_that_rolls_back_leaves_emergency_access_working(client, hsm):  # noqa: F811
    """The recovery service's veto is final, so it is sent only once the change is saved."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    asked = await contact.post(
        f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}",
        {"member_id": owner.mid},
    )
    assert asked.status_code == 201, asked.text
    _, args = new_keys(owner.dev.reg)
    async with db.SessionLocal() as session:
        with with_vault_bundle(bundle_of(owner.dev.reg, 1)):
            await rotate_tno_family_keys(session, owner.dev.fid, **args)
        await session.rollback()
    hsm[0] += 120
    polled = await _ok(
        await contact.get(f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}")
    )
    assert [r["status"] for r in polled] == ["released"]
    assert (await _grant_row(gid)).active is True


async def test_a_file_sealed_to_the_old_vault_key_does_not_stay_behind(
    client, monkeypatch, tmp_path
):
    """A forwarded email waiting in the file store is moved, and its first copy deleted; a change
    that fails keeps only that first copy."""
    dev, _mid = await device_member(client, "key-mail")
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path))

    def stored() -> list[str]:
        return [str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.bin")]

    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        address = InboundAddress(
            user_id=dev.reg["user_id"],
            family_id=dev.fid,
            token_hash="a" * 64,
            token_wrapped="wrapped",
            slug="test1234",
            enabled=False,
        )
        session.add(address)
        await session.flush()
        message = InboundMessage(
            family_id=dev.fid,
            address_id=address.id,
            owner_user_id=dev.reg["user_id"],
            via=InboundVia.cli,
            dedup_hash="b" * 64,
            status=InboundStatus.ready,
            received_at=now,
            expires_at=now + datetime.timedelta(days=7),
        )
        session.add(message)
        await session.flush()
        async with open_public_family_cipher(session, dev.fid) as sealer:
            context = message.aad_context("raw_ciphertext")
            await put_raw(
                session, message, sealer.encrypt(compress_blob(b"hello"), context=context)
            )
        await session.commit()
        message_id, first = message.id, message.raw_storage_ref
    fresh, args = new_keys(dev.reg)
    with monkeypatch.context() as broken:
        broken.setattr(rotation, "_end_old_key_copies", AsyncMock(side_effect=OSError))
        with pytest.raises(OSError):
            await change_keys(dev.reg, args)
    abandoned = set(stored()) - {first}  # the worker's to delete (test_blob_commit_outcome.py)
    assert first in stored()
    await change_keys(dev.reg, args)
    async with db.SessionLocal() as session:
        row = await session.get(InboundMessage, message_id)
        assert row is not None and row.raw_storage_ref != first
        with with_vault_bundle(bundle_of(fresh, 2)):
            assert await decrypt_raw(session, row, reason="read") == b"hello"
        assert set(stored()) - abandoned == {row.raw_storage_ref}
