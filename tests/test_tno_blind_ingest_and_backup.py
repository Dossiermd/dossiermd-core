"""Regression tests for Pub_Vault blind ingest (dual-sealed Email-in, OAuth wearable
dedup ledger + v3->v2.1 fold), 2-of-2 Break-Glass via recovery-hsm, Teen Graduation wrap,
and KMS-free dossiermd.backup.v3 backup & restore."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import pytest
from httpx import ASGITransport
from sqlalchemy import delete, select

import app.db as _appdb
from app.backup.archive import ARCHIVE_FORMAT_V3, apply_validated_backup, create_backup_archive
from app.backup.validation import normalize_backup, restore_descriptor
from app.models.ai_job import AiJob
from app.models.breakglass import BreakGlassGrant
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey, FamilyMemberKey, VaultBatch
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundVia
from app.models.integration import Integration, IntegrationDedupLedger
from app.models.measurement import Measurement, MetricType
from app.security.boundary import _fold_vault_batches_with_cipher, open_family_cipher
from app.security.capability_wrap import open_graduation_bundle, seal_graduation_bundle
from app.security.envelope import (
    ENVELOPE_V2_1,
    ENVELOPE_V3,
    SLOT_PRIVATE,
    PrivateSlotUnavailableError,
    envelope_version,
)
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.services import oauth_health
from app.services.breakglass import (
    create_request,
    resolve_request,
)
from app.services.connector_ingest import persist_pulled_samples
from app.services.erasure.restore import recovery_scope
from app.services.health_import import ImportedSample
from app.services.inbound_mail.constants import KIND_INBOUND_MAIL
from app.services.inbound_mail.process import load_summary, process_inbound_message
from app.services.inbound_mail.receive import _store, _Target
from app.services.inbound_mail.storage import decrypt_raw, load_raw_ciphertext
from app.services.measurement import decrypt_measurement
from app.services.recovery_hsm_client import (
    RecoveryHsmClient,
    get_recovery_hsm_client,
    set_recovery_hsm_client_for_tests,
)
from recovery_hsm.main import RecoveryHsmState, create_recovery_hsm_app
from restore_runner.graph import check_graph
from tests.connection_code_support import current_for
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


async def fold_vault_batches(session, family_id, principal) -> int:
    """Drive the production fold (it runs inline on a keyed write lease) under a test bundle."""
    async with open_family_cipher(
        session, family_id, principal, reason="fold public vault batches"
    ) as cipher:
        return await _fold_vault_batches_with_cipher(session, family_id, cipher)


def _bundle(reg: dict[str, object], *, include_private: bool = True) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],  # type: ignore[arg-type]
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),  # type: ignore[arg-type]
        dk_private=bytearray(reg["dk_priv"]) if include_private else None,  # type: ignore[arg-type]
        priv_vault_seed=bytearray(reg["pv_seed"]),  # type: ignore[arg-type]
        priv_vault_private_seed=(
            bytearray(reg["pvp_seed"]) if include_private else None  # type: ignore[arg-type]
        ),
    )


async def test_dual_sealed_inbound_mail_processes_while_user_offline_and_burns_staging_copy(
    client, monkeypatch
):
    from app.config import get_settings
    from app.services.inbound_mail.policy import processor_policy, processor_policy_digest
    from tests.test_inbound_foundation import configure_processor_policy

    monkeypatch.setattr(get_settings(), "inbound_address_domain", "in.dossiermd.example")
    configure_processor_policy(monkeypatch)

    try:
        reg = await _opaque_register_helper(
            client, email="inbox-tno@example.com", password="Offline-Inbox-Dual-Seal-1!"
        )
        fid: uuid.UUID = reg["family_id"]
        uid: uuid.UUID = reg["user_id"]

        pol = processor_policy(get_settings())
        assert pol is not None

        async with _appdb.SessionLocal() as session:
            from app.models.feature_flag import FeatureFlag

            session.add(FeatureFlag(key="email_in", default_enabled=True))
            addr = InboundAddress(
                user_id=uid,
                family_id=fid,
                token_hash="a" * 64,
                token_wrapped="wrapped",
                slug="test1234",
                enabled=True,
                processor_consent_version=pol.version,
                processor_consented_at=datetime.datetime.now(tz=datetime.UTC),
                processor_policy_digest=processor_policy_digest(pol),
            )
            session.add(addr)
            await session.commit()
            addr_id = addr.id

        # Receive a #private email with ZERO family keys in RAM!
        raw_email = (
            b"From: clinic@example.org\r\n"
            b"To: test1234@in.dossiermd.example\r\n"
            b"Subject: Oncology Lab Results #private\r\n"
            b"MIME-Version: 1.0\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            b"Confidential pathology body."
        )
        now = datetime.datetime.now(tz=datetime.UTC)
        async with _appdb.SessionLocal() as rx_session:
            from app.security.locks import acquire_family_crypto_lock

            await acquire_family_crypto_lock(rx_session, fid, blocking=True)
            stored = await _store(
                rx_session,
                raw_email,
                _Target(addr_id, fid, uid),
                InboundVia.cli,
                "dedup-priv-1",
                now,
            )
            assert stored is True

        async with _appdb.SessionLocal() as check_session:
            msg = await check_session.scalar(
                select(InboundMessage).where(InboundMessage.family_id == fid)
            )
            assert msg is not None
            msg_id = msg.id
            raw_ct = await load_raw_ciphertext(check_session, msg)
            assert raw_ct is not None
            # Sealed to Pub_Vault_Private (Envelope v3, slot == SLOT_PRIVATE)
            assert envelope_version(raw_ct) == ENVELOPE_V3
            assert raw_ct[1] == SLOT_PRIVATE
            staging = await check_session.scalar(
                select(InboundMessage.worker_staging_envelope).where(InboundMessage.id == msg_id)
            )
            assert staging is not None

            job = await check_session.scalar(
                select(AiJob).where(AiJob.family_id == fid, AiJob.kind == KIND_INBOUND_MAIL)
            )
            assert job is not None
            job.status = "running"
            job.attempts = 1
            job_id = job.id
            await check_session.commit()

        # Worker processes email while user is STILL OFFLINE (zero family keys in RAM!)
        from app.services.ai_queue import AiJobClaim

        async with _appdb.SessionLocal() as worker_session:
            status = await process_inbound_message(
                worker_session, msg_id, None, claim=AiJobClaim(job_id, 1)
            )
            assert status in ("held", "ready")

        # Verify worker_staging_envelope was IMMEDIATELY burned after processing!
        async with _appdb.SessionLocal() as post_session:
            staging_after = await post_session.scalar(
                select(InboundMessage.worker_staging_envelope).where(InboundMessage.id == msg_id)
            )
            assert staging_after is None

            msg = await post_session.get(InboundMessage, msg_id)
            assert msg is not None

            # Tier-1-only bundle (dk_private=None) CANNOT read #private summary or raw mail!
            with with_vault_bundle(_bundle(reg, include_private=False)):
                with pytest.raises((PrivateSlotUnavailableError, Exception)):
                    await load_summary(post_session, msg)

            # Full user bundle (with Priv_Vault_Private) reads both summary & raw RFC822!
            with with_vault_bundle(_bundle(reg, include_private=True)):
                summary = await load_summary(post_session, msg)
                assert summary.subject == "Oncology Lab Results #private"
                await post_session.commit()  # a read's shared lock is never upgraded
                await post_session.refresh(msg)
                decrypted_raw = await decrypt_raw(post_session, msg, reason="test read")
                assert b"Confidential pathology body." in decrypted_raw
    finally:
        get_settings.cache_clear()


async def test_oauth_wearable_blind_sync_deduplicates_without_vault_keys_and_folds_on_unlock(
    client, monkeypatch
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "oura_client_id", "oura-test-client-id")
    monkeypatch.setattr(get_settings(), "oura_client_secret", "oura-test-client-secret")

    reg = await _opaque_register_helper(
        client, email="oura-tno@example.com", password="Oura-Blind-Ingest-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]

    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
        assert member_id is not None
        integ = Integration(
            family_id=fid,
            member_id=member_id,
            connected_by_user_id=uid,
            provider="oura",
            status="active",
            credentials_ciphertext=b"",
        )
        session.add(integ)
        await session.flush()
        from app.security import kms as kms_mod

        real_kms = kms_mod.get_kms()
        wrapped_sizes: list[int] = []

        class _KeyOnlyKMS:
            """The key service's ``/wrap`` takes exactly one 32-byte key, never a bundle."""

            async def wrap_async(self, dek, *, aad, owner_id=None):
                wrapped_sizes.append(len(dek))
                return await real_kms.wrap_async(dek, aad=aad)

        monkeypatch.setattr(kms_mod, "get_kms", lambda: _KeyOnlyKMS())
        await oauth_health.store_bundle(
            session,
            integ,
            {"access_token": "oura-tok-123", "refresh_token": "oura-ref-456"},
            Principal.user(str(uid)),
        )
        monkeypatch.setattr(kms_mod, "get_kms", lambda: real_kms)
        assert wrapped_sizes == [32]
        assert integ.credentials_ciphertext.startswith(b"KMSC\x02")
        assert b"oura-tok-123" not in integ.credentials_ciphertext
        integ_id = integ.id
        await session.commit()

    # Background worker syncs 2 samples while user is OFFLINE (zero family keys in RAM!)
    t1 = datetime.datetime(2026, 5, 1, 8, 0, tzinfo=datetime.UTC)
    t2 = datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC)
    t3 = datetime.datetime(2026, 5, 1, 10, 0, tzinfo=datetime.UTC)

    async with _appdb.SessionLocal() as w1:
        integ = await w1.get(Integration, integ_id)
        assert integ is not None
        c1 = await persist_pulled_samples(
            w1,
            integration=integ,
            principal=Principal.worker("oauth-sync"),
            provider="oura",
            samples=[
                ImportedSample(MetricType.heart_rate, 62.0, None, "bpm", t1, None, None),
                ImportedSample(MetricType.heart_rate, 65.0, None, "bpm", t2, None, None),
            ],
        )
        await w1.commit()
        assert (c1.created, c1.unchanged) == (2, 0)

    # Next scheduled sync replays t1 + t2 (2-day overlap window) + adds t3 — ZERO vault decrypts!
    async with _appdb.SessionLocal() as w2:
        integ = await w2.get(Integration, integ_id)
        assert integ is not None
        c2 = await persist_pulled_samples(
            w2,
            integration=integ,
            principal=Principal.worker("oauth-sync"),
            provider="oura",
            samples=[
                ImportedSample(MetricType.heart_rate, 62.0, None, "bpm", t1, None, None),
                ImportedSample(MetricType.heart_rate, 65.0, None, "bpm", t2, None, None),
                ImportedSample(MetricType.heart_rate, 70.0, None, "bpm", t3, None, None),
            ],
        )
        await w2.commit()
        assert (c2.created, c2.unchanged) == (1, 2)
        ledger_count = len(
            list(
                (
                    await w2.execute(
                        select(IntegrationDedupLedger.id).where(
                            IntegrationDedupLedger.integration_id == integ_id
                        )
                    )
                ).scalars()
            )
        )
        assert ledger_count == 3

    # Verify rows are currently Envelope v3, then unlock and fold -> Envelope v2.1!
    async with _appdb.SessionLocal() as unlock_session:
        rows_before = list(
            (
                await unlock_session.execute(
                    select(Measurement).where(Measurement.family_id == fid)
                )
            ).scalars()
        )
        assert len(rows_before) == 3
        assert all(envelope_version(m.value_ciphertext) == ENVELOPE_V3 for m in rows_before)

        batches_before = list(
            (
                await unlock_session.execute(select(VaultBatch).where(VaultBatch.family_id == fid))
            ).scalars()
        )
        # 1 registration FamilyMember batch + 2 OAuth sync Measurement batches
        assert len(batches_before) == 3

        with with_vault_bundle(_bundle(reg)):
            folded = await fold_vault_batches(unlock_session, fid, Principal.user(str(uid)))
            # 3 OAuth Measurement rows + the registration FamilyMember display name all fold to v2.1
            assert folded == 4
            await unlock_session.commit()

    async with _appdb.SessionLocal() as verify_session:
        rows_after = list(
            (
                await verify_session.execute(
                    select(Measurement)
                    .where(Measurement.family_id == fid)
                    .order_by(Measurement.measured_at)
                )
            ).scalars()
        )
        assert all(envelope_version(m.value_ciphertext) == ENVELOPE_V2_1 for m in rows_after)
        remaining_batches = list(
            (
                await verify_session.execute(select(VaultBatch).where(VaultBatch.family_id == fid))
            ).scalars()
        )
        # Both OAuth Measurement batches AND the registration FamilyMember batch were folded + pruned
        assert len(remaining_batches) == 0
        with with_vault_bundle(_bundle(reg)):
            from app.security.boundary import open_family_cipher

            async with open_family_cipher(
                verify_session,
                fid,
                Principal.user(str(uid)),
                reason="verify folded",
                for_write=False,
            ) as c:
                vals = [decrypt_measurement(c, m).value for m in rows_after]
                assert vals == [62.0, 65.0, 70.0]
                member = await verify_session.scalar(
                    select(FamilyMember).where(FamilyMember.family_id == fid)
                )
                assert member is not None and member.display_name_ciphertext is not None
                assert (
                    c.decrypt_str(
                        member.display_name_ciphertext,
                        context=member.aad_context("display_name_ciphertext"),
                    )
                    == "Alice Patient"
                )


async def test_a_pre_adr_2of2_grant_bundle_is_never_opened_on_release(client, monkeypatch):
    now_box = [1_750_000_000]
    hsm_token = "hsm-service-token-" + "z" * 32
    monkeypatch.setenv("DM_RECOVERY_HSM_TOKEN", hsm_token)
    from app.config import get_settings

    get_settings.cache_clear()

    hsm_state = RecoveryHsmState(
        seed=b"\x42" * 32,
        service_token=hsm_token,
        db_path=":memory:",
        clock=lambda: now_box[0],
    )
    hsm_app = create_recovery_hsm_app(hsm_state)
    prev_client = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=ASGITransport(app=hsm_app)))

    try:
        reg_owner = await _opaque_register_helper(
            client, email="bg-owner@example.com", password="Owner-BreakGlass-Pass-1!"
        )
        reg_grantee = await _opaque_register_helper(
            client, email="bg-grantee@example.com", password="Grantee-BreakGlass-Pass-2!"
        )
        fid_o, uid_o = reg_owner["family_id"], reg_owner["user_id"]
        fid_g, uid_g = reg_grantee["family_id"], reg_grantee["user_id"]

        async with _appdb.SessionLocal() as session:
            member_o = await session.scalar(
                select(FamilyMember.id).where(FamilyMember.family_id == fid_o)
            )
            assert member_o is not None
            conn = UnitConnection(
                requester_family_id=fid_o,
                addressee_family_id=fid_g,
                requested_by_user_id=uid_o,
                responded_by_user_id=uid_g,
                status=ConnectionStatus.accepted,
            )
            session.add(conn)
            await session.flush()

            grant = BreakGlassGrant(
                family_id=fid_o,
                member_id=member_o,
                connection_id=conn.id,
                sections="",
                delay_hours=24,
                include_private=False,
                link_expires_days=7,
                active=True,
                created_by_user_id=uid_o,
            )
            session.add(grant)
            await session.flush()

            from tests.test_tno_outward_reports import plant_pre_adr_grant

            await plant_pre_adr_grant(session, grant, fid_g)
            assert grant.wrapped_share_a is not None
            assert grant.wrapped_share_b is not None
            await session.commit()
            grant_id, conn_id = grant.id, conn.id

        async with _appdb.SessionLocal() as req_session:
            g_row = await req_session.get(BreakGlassGrant, grant_id)
            c_row = await req_session.get(UnitConnection, conn_id)
            assert g_row is not None and c_row is not None
            bg_req = await create_request(
                req_session,
                grant=g_row,
                connection=c_row,
                current=await current_for(req_session, uid_g),
                reason="ICU",
            )
            # Simulate an API/DB attacker backdating veto_deadline in SQL!
            bg_req.veto_deadline = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(
                hours=1
            )
            await req_session.commit()
            req_id = bg_req.id

        # ADR-0061: the server never joins the shares, so a pre-ADR grant's 2-of-2 bundle is
        # never opened again, early or late. The independent recovery-service clock and the
        # veto are pinned for the sealed grant in tests/test_outward_emergency.py
        # (test_the_recovery_service_clock_holds_a_backdated_veto_deadline).
        from app.models.breakglass import BreakGlassRequest
        from app.models.report import ProfileShareLink

        for advance in (3600, 24 * 3600):
            now_box[0] += advance
            async with _appdb.SessionLocal() as release_session:
                r_row = await release_session.get(BreakGlassRequest, req_id)
                assert r_row is not None
                with with_vault_bundle(_bundle(reg_grantee)):
                    _updated = await resolve_request(
                        release_session,
                        req=r_row,
                        current=await current_for(release_session, r_row.requested_by_user_id),
                    )
                    assert _updated.released_link_id is None
                await release_session.commit()
        async with _appdb.SessionLocal() as check:
            links = await check.scalars(
                select(ProfileShareLink).where(ProfileShareLink.family_id == fid_o)
            )
            assert list(links) == []
    finally:
        set_recovery_hsm_client_for_tests(prev_client)
        get_settings.cache_clear()


async def test_graduation_wrap_and_kms_free_backup_v3_roundtrip(client):
    reg = await _opaque_register_helper(
        client, email="backup-v3@example.com", password="Backup-V3-KMS-Free-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]

    # 1. Teen Graduation gk wrap roundtrip
    inv_id = uuid.uuid4()
    gk = "grad-secret-capability-key-12345"
    wrapped_grad = seal_graduation_bundle(gk, invitation_id=inv_id, bundle=_bundle(reg))
    unwrapped_grad = open_graduation_bundle(
        gk, invitation_id=inv_id, expected_family_id=fid, wrapped=wrapped_grad
    )
    assert bytes(unwrapped_grad.dk_standard) == reg["dk_std"]
    assert (
        unwrapped_grad.dk_private is not None and bytes(unwrapped_grad.dk_private) == reg["dk_priv"]
    )
    unwrapped_grad.zeroize()

    # 2. Create a measurement + build dossiermd.backup.v3 ZIP without decrypting anything
    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
        assert member_id is not None
        with with_vault_bundle(_bundle(reg)):
            from app.services.measurement import (
                MeasurementDraft,
                MeasurementValue,
                create_measurements_bulk,
            )

            await create_measurements_bulk(
                session,
                family_id=fid,
                drafts=[
                    MeasurementDraft(
                        member_id=member_id,
                        metric_type=MetricType.weight,
                        unit="kg",
                        measured_at=datetime.datetime(2026, 5, 2, 7, 30, tzinfo=datetime.UTC),
                        reading=MeasurementValue(73.4, None, "Morning weight"),
                    )
                ],
                principal=Principal.user(str(uid)),
            )
            await session.commit()

    async with _appdb.SessionLocal() as b_session:
        spool, _fname = await create_backup_archive(b_session, fid, Principal.user(str(uid)))
        try:
            zip_bytes = spool.read()
        finally:
            spool.close()

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        names = set(zf.namelist()) - {"manifest.json"}
        blobs = {name: io.BytesIO(zf.read(name)) for name in names}

    assert manifest["format"] == ARCHIVE_FORMAT_V3
    assert manifest["key"]["custody_mode"] == "tno_v3"
    check_graph(manifest, names, restore_descriptor())
    admitted = normalize_backup(manifest, member_names=frozenset(names))
    assert admitted.tno_key_metadata is not None

    # Wipe the family completely from SQL, then restore via apply_validated_backup with ZERO KMS!
    async with _appdb.SessionLocal() as wipe_session:
        await wipe_session.execute(delete(FamilyMemberKey).where(FamilyMemberKey.family_id == fid))
        await wipe_session.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        await wipe_session.execute(delete(Family).where(Family.id == fid))
        await wipe_session.commit()

    from app.models.restore_replay import RestoreReplay

    async with recovery_scope():
        async with _appdb.SessionLocal() as restore_session:
            with with_vault_bundle(_bundle(reg)):
                restored_fid = await apply_validated_backup(
                    restore_session,
                    admitted,
                    blobs,
                    Principal.user(str(uid)),
                )
                assert restored_fid == fid
                await restore_session.execute(delete(RestoreReplay))
                await restore_session.commit()

    async with _appdb.SessionLocal() as verify_session:
        restored_fk = await verify_session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == fid)
        )
        assert restored_fk is not None
        m_row = await verify_session.scalar(select(Measurement).where(Measurement.family_id == fid))
        assert m_row is not None
        with with_vault_bundle(_bundle(reg)):
            from app.security.boundary import open_family_cipher

            async with open_family_cipher(
                verify_session,
                fid,
                Principal.user(str(uid)),
                reason="verify v3 restore",
                for_write=False,
            ) as c:
                val = decrypt_measurement(c, m_row)
                assert val.value == 73.4
                assert val.notes == "Morning weight"
