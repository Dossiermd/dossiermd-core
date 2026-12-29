"""Regression tests for scoped WorkerSealTickets, private File_DEK scanning,
offline cross-family sharing via Pub_Vault, and at-rest ExportJob encryption."""

from __future__ import annotations

import io
import time
import uuid

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

import app.db as _appdb
from app.models.document import Document, DocumentType, ScanStatus
from app.models.export_job import ExportJob
from app.models.family import FamilyMember
from app.models.record import MedicalRecord, RecordType
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.security.worker_ticket import (
    WorkerTicketError,
    open_vault_ticket,
    reset_worker_tickets_for_tests,
    seal_file_dek_ticket,
    seal_vault_ticket,
    with_worker_vault_ticket,
)
from app.services.documents import UploadedFile, store_documents
from app.services.export_jobs import load_artifact, open_artifact, store_artifact
from app.services.file_scan import scan_stored_file
from app.services.malware import MalwareFound
from app.services.sharing import _encrypt_shared_record, read_shared
from app.tasks import InlineDispatcher
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


class _CleanScanner:
    async def verdict(self, data: bytes, filename: str) -> str:
        assert b"TOP-SECRET-HIV-RESULT" in data
        return "clean"


class _MalwareScanner:
    async def verdict(self, data: bytes, filename: str) -> str:
        raise MalwareFound(filename, "Eicar-Test-Signature")


def _bundle_from_reg(reg: dict[str, object]) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],  # type: ignore[arg-type]
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),  # type: ignore[arg-type]
        dk_private=bytearray(reg["dk_priv"]),  # type: ignore[arg-type]
        priv_vault_seed=bytearray(reg["pv_seed"]),  # type: ignore[arg-type]
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),  # type: ignore[arg-type]
    )


async def test_kms_worker_epochs_enforces_api_vs_worker_caller_isolation(monkeypatch):
    import importlib.util
    from pathlib import Path

    api_tok = "api-token-secret-" + "a" * 32
    worker_tok = "worker-token-secret-" + "b" * 32
    # A key with varied bytes: the KMS refuses a degenerate one at startup.
    monkeypatch.setenv("DM_MASTER_KEY", bytes(range(32)).hex())
    monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", api_tok)
    monkeypatch.setenv("DM_KMS_WORKER_TOKEN", worker_tok)
    monkeypatch.setenv("DM_KMS_PROBE_TOKEN", "probe-token-secret-" + "c" * 32)

    spec = importlib.util.spec_from_file_location("kms_main_isolated", Path("kms/main.py"))
    assert spec is not None and spec.loader is not None
    kms_main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kms_main)

    import base64

    from app.security.xwing import xwing_keygen_derand

    transport = ASGITransport(app=kms_main.app)
    async with AsyncClient(transport=transport, base_url="http://kms") as kc:
        # API caller CANNOT fetch private worker epoch seeds (403)
        r_forbidden = await kc.get("/worker-epochs", headers={"Authorization": f"Bearer {api_tok}"})
        assert r_forbidden.status_code == 403

        # Worker caller CAN fetch private worker epoch seeds and register derived public key
        r_worker = await kc.get("/worker-epochs", headers={"Authorization": f"Bearer {worker_tok}"})
        assert r_worker.status_code == 200
        cur = r_worker.json()["current"]
        assert "previous" in r_worker.json()
        kp = xwing_keygen_derand(base64.b64decode(cur["seed"]))
        pub_b64 = base64.b64encode(kp.public_key).decode("ascii")
        kp.zeroize()

        # API caller CAN fetch public worker epoch key directly from KHS (zero boot race, never private seeds)
        r_pub = await kc.get(
            "/worker-epochs/public", headers={"Authorization": f"Bearer {api_tok}"}
        )
        assert r_pub.status_code == 200
        pub_body = r_pub.json()
        assert pub_body["kid"] == cur["kid"]
        assert pub_body["public_key"] == pub_b64


async def test_private_document_malware_scan_uses_file_dek_ticket_without_vault_keys(client):
    reset_worker_tickets_for_tests()
    reg = await _opaque_register_helper(
        client, email="scan-priv@example.com", password="Private-Scan-Zero-Key-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    bundle = _bundle_from_reg(reg)
    dispatcher = InlineDispatcher()

    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
        assert member_id is not None

        # Store TWO private (exclude_from_processing=True) documents with ScanStatus.pending
        with with_vault_bundle(bundle):
            docs = await store_documents(
                session,
                family_id=fid,
                member_id=member_id,
                files=[
                    UploadedFile("secret-clean.pdf", "application/pdf", b"TOP-SECRET-HIV-RESULT"),
                    UploadedFile(
                        "secret-eicar.pdf", "application/pdf", b"X5O!P%@AP[4\\PZX54(P^)7CC)7}"
                    ),
                ],
                document_type=DocumentType.lab_report,
                document_date=None,
                exclude_from_processing=True,
                principal=Principal.user(str(uid)),
                scan_status=ScanStatus.pending,
            )
            await dispatcher.scan_file(session, "document", docs[0].id, scanner=_CleanScanner())  # type: ignore[arg-type]
            await dispatcher.scan_file(session, "document", docs[1].id, scanner=_MalwareScanner())  # type: ignore[arg-type]
            clean_id, malware_id = docs[0].id, docs[1].id
            await session.commit()

    # Now bundle is ZEROIZED & GONE from RAM — worker scans with ONLY the stashed FileDekTicket!
    async with _appdb.SessionLocal() as worker_session:
        out_clean = await scan_stored_file(
            worker_session,
            "document",
            clean_id,
            scanner=_CleanScanner(),  # type: ignore[arg-type]
            dispatcher=dispatcher,
        )
        assert out_clean == "clean"

    async with _appdb.SessionLocal() as worker_session:
        out_bad = await scan_stored_file(
            worker_session,
            "document",
            malware_id,
            scanner=_MalwareScanner(),  # type: ignore[arg-type]
            dispatcher=dispatcher,
        )
        assert out_bad == "blocked"

    async with _appdb.SessionLocal() as check_session:
        d_clean = await check_session.get(Document, clean_id)
        d_bad = await check_session.get(Document, malware_id)
        assert d_clean is not None and d_clean.scan_status is ScanStatus.clean
        assert d_bad is not None and d_bad.scan_status is ScanStatus.blocked
        assert d_bad.size_bytes == 0

    # Cross-file replay or expired FileDekTicket fails closed
    expired_ticket = seal_file_dek_ticket(
        family_id=fid,
        file_id=clean_id,
        kind="document",
        file_dek=b"\x11" * 32,
        ttl_seconds=10,
        now=int(time.time()) - 100,
    )
    from app.security.worker_ticket import open_file_dek_ticket

    with pytest.raises(WorkerTicketError, match="expired"):
        open_file_dek_ticket(
            expired_ticket,
            expected_family_id=fid,
            expected_file_id=clean_id,
            expected_kind="document",
        )


async def test_vault_bundle_ticket_strips_dk_private_and_burns_on_completion():
    reset_worker_tickets_for_tests()
    fid = uuid.uuid4()
    res_id = uuid.uuid4()
    full_bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(b"\xaa" * 32),
        dk_private=bytearray(b"\xbb" * 32),
        priv_vault_seed=bytearray(b"\xcc" * 32),
        priv_vault_private_seed=bytearray(b"\xdd" * 32),
    )

    # Non-export jobs CANNOT opt in to allow_private=True
    with pytest.raises(ValueError, match="allow_private"):
        seal_vault_ticket(full_bundle, purpose="parse_document", allow_private=True)

    # Least-privilege ticket strips dk_private and priv_vault_private_seed
    parse_ticket = seal_vault_ticket(
        full_bundle, purpose="parse_document", resource_id=res_id, allow_private=False
    )
    _, _, opened = open_vault_ticket(
        parse_ticket,
        expected_purpose="parse_document",
        expected_family_id=fid,
        expected_resource_id=res_id,
    )
    assert bytes(opened.dk_standard) == b"\xaa" * 32
    assert opened.dk_private is None
    assert opened.priv_vault_private_seed is None
    opened.zeroize()

    # Wrong purpose or resource_id fails AAD authentication
    with pytest.raises(WorkerTicketError):
        open_vault_ticket(
            parse_ticket,
            expected_purpose="explain_record",
            expected_family_id=fid,
            expected_resource_id=res_id,
        )

    # with_worker_vault_ticket burns the ticket after completion -> replay fails closed
    with with_worker_vault_ticket(
        parse_ticket, purpose="parse_document", family_id=fid, resource_id=res_id
    ) as active:
        assert active is True

    with pytest.raises(WorkerTicketError, match="burned"):
        open_vault_ticket(
            parse_ticket,
            expected_purpose="parse_document",
            expected_family_id=fid,
            expected_resource_id=res_id,
        )


async def test_offline_cross_family_share_seals_to_recipient_pub_vault_and_decrypts_on_unlock(
    client,
):
    reg_a = await _opaque_register_helper(
        client, email="fam-a@example.com", password="Family-A-Custody-Pass-1!"
    )
    reg_b = await _opaque_register_helper(
        client, email="fam-b@example.com", password="Family-B-Custody-Pass-2!"
    )
    fid_a, uid_a = reg_a["family_id"], reg_a["user_id"]
    fid_b, uid_b = reg_b["family_id"], reg_b["user_id"]

    async with _appdb.SessionLocal() as session:
        member_a = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid_a)
        )
        assert member_a is not None

        # Family A is unlocked; Family B is COMPLETELY OFFLINE (zero Family B keys in RAM!)
        from app.security.locks import acquire_family_crypto_lock

        for ordered_fid in sorted([fid_a, fid_b], key=str):
            await acquire_family_crypto_lock(session, ordered_fid, blocking=True)
        bundle_a = _bundle_from_reg(reg_a)
        with with_vault_bundle(bundle_a):
            from app.security.boundary import open_family_cipher

            rec = MedicalRecord(
                family_id=fid_a,
                member_id=member_a,
                record_type=RecordType.condition,
                is_hereditary=True,
                title_ciphertext=b"",
            )
            session.add(rec)
            await session.flush()
            async with open_family_cipher(
                session, fid_a, Principal.user(str(uid_a)), reason="create hereditary record"
            ) as c_a:
                rec.title_ciphertext = c_a.encrypt_str(
                    "BRCA1 Hereditary Variant", context=rec.aad_context("title_ciphertext")
                )
            shared = await _encrypt_shared_record(
                session,
                record=rec,
                recipient_family_id=fid_b,
                principal=Principal.user(str(uid_a)),
                shared_by_user_id=uid_a,
            )
            shared_id = shared.id
            await session.commit()

    # Later, Family B comes online with its bundle and reads the shared record seamlessly!
    async with _appdb.SessionLocal() as b_session:
        from app.models.share import SharedRecord

        shared_row = await b_session.get(SharedRecord, shared_id)
        assert shared_row is not None
        bundle_b = _bundle_from_reg(reg_b)
        with with_vault_bundle(bundle_b):
            decrypted = await read_shared(
                b_session,
                shared_row,
                Principal.user(str(uid_b)),
                recipient_user_id=uid_b,
            )
            assert decrypted["title"] == "BRCA1 Hereditary Variant"


async def test_export_job_artifact_encrypted_at_rest_under_pub_vault(client):
    reg = await _opaque_register_helper(
        client, email="export-tno@example.com", password="Export-Ciphertext-At-Rest-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    raw_zip_sample = b"PK\x03\x04FAKE-PORTABLE-ARCHIVE-WITH-PLAINTEXT-PHI"

    async with _appdb.SessionLocal() as session:
        job = ExportJob(
            family_id=fid,
            requested_by=uid,
            kind="archive",
            status="running",
        )
        session.add(job)
        await session.flush()
        # Note: store_artifact works WITHOUT any bundle in RAM via FamilyKey.pub_vault!
        await store_artifact(session, job, io.BytesIO(raw_zip_sample))
        job_id = job.id
        assert job.artifact_bytes is not None
        assert b"PLAINTEXT-PHI" not in job.artifact_bytes
        assert not job.artifact_bytes.startswith(b"PK\x03\x04")
        assert "_wrapped_artifact_dek_pub" in (job.viewer_context or {})
        await session.commit()

    # Locked session -> 428 vault_locked when attempting to open the artifact
    async with _appdb.SessionLocal() as locked_session:
        from sqlalchemy.orm import undefer

        loaded_job = await locked_session.scalar(
            select(ExportJob)
            .where(ExportJob.id == job_id)
            .options(undefer(ExportJob.artifact_bytes))
        )
        assert loaded_job is not None
        stored = await load_artifact(loaded_job)
        assert stored.read() == loaded_job.artifact_bytes  # load returns the bytes as stored
        stored.seek(0)
        with pytest.raises(HTTPException) as exc_info:
            await open_artifact(loaded_job, stored)
        assert stored.closed
        assert exc_info.value.status_code == 428

        # Unlocked session -> decrypts back to exact ZIP bytes via Priv_Vault!
        bundle = _bundle_from_reg(reg)
        with with_vault_bundle(bundle):
            with await open_artifact(loaded_job, await load_artifact(loaded_job)) as pt:
                assert pt.read() == raw_zip_sample
