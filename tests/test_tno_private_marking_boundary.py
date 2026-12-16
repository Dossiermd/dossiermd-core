"""Private marking, the audited grant boundary, one MAC derivation and fold failures.

5. Marking something private on a ``tno_v3`` family needs the private key: with a
   standard-key-only grant it is refused (428 ``vault_private_key_required``) before any flag
   is written, instead of leaving a "private" row readable with the standard key.
6. ``open_tno_grant_cipher`` goes through the audited boundary (``key_unwrap`` row + lease).
7. The ``pub_vault`` MAC has ONE derivation (the key service's), not a JWT-secret fallback.
9. A fold failure is counted and logged with its batch, which is kept.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import logging
import uuid

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException
from sqlalchemy import select

import app.db as _db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.family_key import VaultBatch
from app.models.hub import Hub
from app.models.measurement import Measurement, MetricType
from app.models.record import MedicalRecord, RecordType
from app.models.schedule import CalendarEvent, EventType
from app.security import boundary
from app.security.boundary import (
    _fold_vault_batches_with_cipher,
    compute_pub_vault_mac,
    open_family_cipher,
    open_public_family_cipher,
    verify_pub_vault_mac,
)
from app.security.envelope import ENVELOPE_V3, SLOT_PRIVATE, SLOT_STANDARD, envelope_version
from app.security.grant_context import GrantRequestContext, _grant_ctx, with_vault_bundle
from app.security.principal import Principal
from app.security.tno_metadata import open_tno_grant_cipher
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import xwing_keygen
from app.services.event_privacy import preserve_linked_event_privacy
from app.services.measurement import MeasurementValue, write_measurement_value
from app.services.private_egress import SourceRef, retire_source_egress
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


def _bundle(fid, dk_std, dk_priv=None, vault_kp=None) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv) if dk_priv is not None else None,
        priv_vault_seed=bytearray(vault_kp.seed) if vault_kp is not None else None,
    )


class _interactive:
    """An ordinary signed-in request (it has a method) holding ``bundle`` for its family."""

    def __init__(self, bundle: VaultKeyBundle, *, method: str = "PATCH", bearer: str = "") -> None:
        self.ctx = GrantRequestContext(
            bearer_token=bearer,
            method=method,
            path="/x",
            bundles={bundle.family_id: bundle},
            # As the request's authentication left it (check_request_grant).
            checked={bundle.family_id},
        )

    def __enter__(self) -> GrantRequestContext:
        self.tok = _grant_ctx.set(self.ctx)
        return self.ctx

    def __exit__(self, *_exc) -> None:
        self.ctx.clear()
        _grant_ctx.reset(self.tok)


def _code(exc: HTTPException) -> str:
    assert isinstance(exc.detail, dict)
    return str(exc.detail["code"])


# --- The private latch -------------------------------------------------------------


async def _hub(fid, mid, uid, dk_std) -> uuid.UUID:
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="seed") as c:
                hub = Hub(family_id=fid, member_id=mid, payload_ciphertext=b"")
                s.add(hub)
                await s.flush()
                hub.payload_ciphertext = c.encrypt_str(
                    '{"name":"Asthma"}', context=hub.aad_context("payload_ciphertext")
                )
            await s.commit()
            return hub.id


async def test_latching_a_hub_private_with_a_standard_only_grant_is_refused_before_the_flag(
    client,
):
    uid, fid, mid, _tv, dk_std, dk_priv, _vkp, _vpkp = await _seed_tno_family(
        email="latch-hub@example.com"
    )
    hub_id = await _hub(fid, mid, uid, dk_std)
    source = SourceRef("hubs", hub_id, mid)

    async with _db.SessionLocal() as s:
        with _interactive(_bundle(fid, dk_std)):
            with pytest.raises(HTTPException) as err:
                await retire_source_egress(s, family_id=fid, source=source)
        assert err.value.status_code == 428
        assert _code(err.value) == "vault_private_key_required"
        # Refused BEFORE the flag: nothing was written in this transaction. Before the fix the
        # flag was set and the re-encryption silently skipped, leaving a "private" hub in the
        # standard slot.
        hub = await s.get(Hub, hub_id, populate_existing=True)
        assert hub is not None and hub.inherited_private is False
        assert hub.payload_ciphertext[1] == SLOT_STANDARD
        assert not s.dirty

    async with _db.SessionLocal() as s:
        with _interactive(_bundle(fid, dk_std, dk_priv)):
            await retire_source_egress(s, family_id=fid, source=source)
            await s.commit()
    async with _db.SessionLocal() as s:
        hub = await s.get(Hub, hub_id)
        # With the private key the flag and the move to the private slot land together.
        assert hub is not None and hub.inherited_private is True
        assert hub.payload_ciphertext[1] == SLOT_PRIVATE
        with with_vault_bundle(_bundle(fid, dk_std)):  # standard key alone no longer reads it
            async with open_family_cipher(
                s, fid, Principal.user(str(uid)), reason="check", for_write=False
            ) as c:
                with pytest.raises(Exception):  # noqa: B017, PT011 - private slot unavailable
                    c.decrypt_str(
                        hub.payload_ciphertext, context=hub.aad_context("payload_ciphertext")
                    )


async def test_a_keyless_context_still_sets_the_flag_and_asks_for_nothing(client):
    """The erasure sweep and other workers hold no key and cannot be asked for one: the latch
    stays a flag there (no 428 that would wedge the sweep)."""
    uid, fid, mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="latch-worker@example.com"
    )
    hub_id = await _hub(fid, mid, uid, dk_std)
    async with _db.SessionLocal() as s:
        await retire_source_egress(s, family_id=fid, source=SourceRef("hubs", hub_id, mid))
        await s.commit()
    async with _db.SessionLocal() as s:
        hub = await s.get(Hub, hub_id)
        assert hub is not None and hub.inherited_private is True


async def test_deleting_a_private_source_moves_its_events_to_the_private_slot_or_refuses(client):
    uid, fid, mid, _tv, dk_std, dk_priv, _vkp, _vpkp = await _seed_tno_family(
        email="latch-event@example.com"
    )
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std, dk_priv)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="seed") as c:
                rec = MedicalRecord(
                    family_id=fid,
                    member_id=mid,
                    record_type=RecordType.condition,
                    title_ciphertext=b"",
                    exclude_from_processing=True,
                )
                s.add(rec)
                await s.flush()
                rec.title_ciphertext = c.encrypt_str(
                    "X", context=rec.aad_context("title_ciphertext"), private=True
                )
                ev = CalendarEvent(
                    family_id=fid,
                    member_id=mid,
                    record_id=rec.id,
                    event_type=EventType.appointment,
                    scheduled_for=datetime.date(2026, 6, 1),
                    title_ciphertext=b"",
                )
                s.add(ev)
                await s.flush()
                ev.title_ciphertext = c.encrypt_str(
                    "Oncology", context=ev.aad_context("title_ciphertext")
                )
            await s.commit()
            rec_id, ev_id = rec.id, ev.id
    predicate = MedicalRecord.__table__.c.id == rec_id

    async with _db.SessionLocal() as s:
        with _interactive(_bundle(fid, dk_std), method="DELETE"):
            with pytest.raises(HTTPException) as err:
                await preserve_linked_event_privacy(s, MedicalRecord.__table__, predicate)
        assert _code(err.value) == "vault_private_key_required"
        ev = await s.get(CalendarEvent, ev_id, populate_existing=True)
        assert ev is not None and ev.exclude_from_processing is False

    async with _db.SessionLocal() as s:
        with _interactive(_bundle(fid, dk_std, dk_priv), method="DELETE"):
            await preserve_linked_event_privacy(s, MedicalRecord.__table__, predicate)
            await s.commit()
    async with _db.SessionLocal() as s:
        ev = await s.get(CalendarEvent, ev_id)
        assert ev is not None and ev.exclude_from_processing is True
        assert ev.title_ciphertext[1] == SLOT_PRIVATE


# --- One path to a cipher ----------------------------------------------------------


async def _unwrap_rows(fid) -> list[AuditLog]:
    async with _db.SessionLocal() as s:
        return list(
            (
                await s.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == fid, AuditLog.action == AuditAction.key_unwrap
                    )
                )
            ).scalars()
        )


async def test_open_tno_grant_cipher_is_audited_leased_and_attributed(client):
    uid, fid, _mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="grant-cipher@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    before = len(await _unwrap_rows(fid))

    async with _db.SessionLocal() as s:
        with _interactive(_bundle(fid, dk_std), method="GET", bearer=token):
            tc = await open_tno_grant_cipher(s, fid)
            assert tc.blind_index("custom_metric", "mood")
            # A GET holds a read lease: it cannot encrypt.
            with pytest.raises(PermissionError):
                tc.encrypt_str("x", context=b"ctx")
            await s.commit()
            # The lease ends with the transaction. Before the fix the cipher was bound to
            # nothing and stayed usable (and unaudited) for as long as the caller kept it.
            with pytest.raises(RuntimeError, match="no longer active"):
                tc.blind_index("custom_metric", "mood")
            tc.close()

    rows = await _unwrap_rows(fid)
    assert len(rows) == before + 1  # before the fix: no key_unwrap row at all
    assert (rows[-1].actor_type, rows[-1].actor_id) == (ActorType.user, str(uid))


async def test_open_tno_grant_cipher_reuses_a_held_write_lock_and_takes_none_itself(client):
    from app.security.locks import _HELD, _READ_HELD, acquire_family_crypto_lock

    uid, fid, _mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="grant-cipher-lock@example.com"
    )
    async with _db.SessionLocal() as s:
        with _interactive(_bundle(fid, dk_std), method="POST"):
            tc = await open_tno_grant_cipher(s, fid, Principal.user(str(uid)))
            tc.close()
            # No early lock: the route's own lock plan (sorted, exclusive) still works.
            assert not s.info.get(_HELD) and not s.info.get(_READ_HELD)
            await acquire_family_crypto_lock(s, fid, blocking=True)
            tc = await open_tno_grant_cipher(s, fid, Principal.user(str(uid)))
            try:
                assert tc.encrypt_str("x", context=b"ctx")  # a write lease under the held lock
            finally:
                tc.close()


# --- One MAC derivation ------------------------------------------------------------


async def test_pub_vault_mac_is_the_key_services_hkdf_and_ignores_the_jwt_secret(monkeypatch):
    from pydantic import SecretStr

    from app.config import get_settings

    settings = get_settings()
    fid, pub = uuid.uuid4(), xwing_keygen().public_key
    mac = await compute_pub_vault_mac(fid, key_epoch=3, slot=SLOT_PRIVATE, pub_vault=pub)

    # The key service's derivation (kms/main.py ``_PUB_VAULT_MAC_KEY`` + ``compute_pub_vault_mac``).
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dossiermd-khs-pub-vault-mac-v1"
    ).derive(settings.master_key_bytes())
    msg = b"pub_vault|" + fid.bytes + (3).to_bytes(2, "big") + bytes([SLOT_PRIVATE]) + pub
    assert mac == hmac.new(key, msg, hashlib.sha256).digest()

    # Before the fix the API derived its own key from ``khs_master_seed or jwt_secret``.
    monkeypatch.setattr(settings, "jwt_secret", SecretStr("a-completely-different-jwt-secret"))
    assert await compute_pub_vault_mac(fid, key_epoch=3, slot=SLOT_PRIVATE, pub_vault=pub) == mac
    await verify_pub_vault_mac(
        fid, key_epoch=3, slot=SLOT_PRIVATE, pub_vault=pub, stored_sig=b"\x00" * 64 + mac
    )
    with pytest.raises(PermissionError):
        await verify_pub_vault_mac(
            fid, key_epoch=4, slot=SLOT_PRIVATE, pub_vault=pub, stored_sig=mac
        )
    assert not hasattr(boundary, "_server_seal_mac_key")


async def test_pub_vault_mac_matches_the_key_service_process(monkeypatch):
    import base64
    import importlib.util
    from pathlib import Path

    from app.config import get_settings

    master = get_settings().master_key_bytes()
    monkeypatch.setenv("DM_MASTER_KEY", base64.b64encode(master).decode("ascii"))
    monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", "api-token-secret-" + "a" * 32)
    monkeypatch.setenv("DM_KMS_WORKER_TOKEN", "worker-token-secret-" + "b" * 32)
    monkeypatch.setenv("DM_KMS_PROBE_TOKEN", "probe-token-secret-" + "c" * 32)
    spec = importlib.util.spec_from_file_location("kms_main_mac_twin", Path("kms/main.py"))
    assert spec is not None and spec.loader is not None
    kms_main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kms_main)

    fid, pub = uuid.uuid4(), xwing_keygen().public_key
    assert await compute_pub_vault_mac(
        fid, key_epoch=1, slot=SLOT_STANDARD, pub_vault=pub
    ) == kms_main.compute_pub_vault_mac(fid, 1, SLOT_STANDARD, pub)


# --- Fold failures and batch safety -------------------------------------------------


async def test_fold_keeps_and_reports_a_batch_whose_row_did_not_reencrypt(client, caplog):
    uid, fid, mid, _tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="fold-fail@example.com"
    )
    at = datetime.datetime(2026, 6, 1, 10, tzinfo=datetime.UTC)
    async with _db.SessionLocal() as s:
        rows = []
        async with open_public_family_cipher(s, fid, member_id=mid) as pub_c:
            for i in range(2):
                m = Measurement(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=mid,
                    metric_type=MetricType.heart_rate,
                    unit="bpm",
                    measured_at=at + datetime.timedelta(hours=i),
                    value_ciphertext=b"",
                )
                write_measurement_value(
                    pub_c, m, reading=MeasurementValue(60.0 + i, None, None), mode="ingest"
                )
                rows.append(m)
            s.add_all(rows)
            await s.flush()
            batch_id = pub_c.batch_id
        # One row's ciphertext is damaged: it can never be re-encrypted.
        bad = rows[1]
        bad.value_ciphertext = bad.value_ciphertext[:-1] + bytes([bad.value_ciphertext[-1] ^ 1])
        await s.commit()
        good_id, bad_id = rows[0].id, bad.id

    before = boundary.FOLD_ROW_ERROR_COUNT
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std, vault_kp=vault_kp)):
            with caplog.at_level(logging.WARNING, logger=boundary.logger.name):
                async with open_family_cipher(
                    s, fid, Principal.user(str(uid)), reason="fold public vault batches"
                ) as cipher:
                    assert await _fold_vault_batches_with_cipher(s, fid, cipher) == 1
            await s.commit()

    assert boundary.FOLD_ROW_ERROR_COUNT == before + 1
    line = next(r.getMessage() for r in caplog.records if "fold skipped" in r.getMessage())
    assert str(batch_id) in line and str(bad_id) in line and str(fid) in line
    async with _db.SessionLocal() as s:
        # The batch survives because a row still references it; the good row was folded.
        assert await s.get(VaultBatch, batch_id) is not None
        good, still_bad = await s.get(Measurement, good_id), await s.get(Measurement, bad_id)
        assert good is not None and envelope_version(good.value_ciphertext) != ENVELOPE_V3
        assert still_bad is not None and envelope_version(still_bad.value_ciphertext) == ENVELOPE_V3


async def test_fold_retires_a_one_way_cipher_still_open_on_a_deleted_batch(client):
    uid, fid, mid, _tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="fold-open-batch@example.com"
    )
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std, vault_kp=vault_kp)):
            async with open_public_family_cipher(s, fid, member_id=mid) as first:
                first_batch = first.batch_id
            async with open_family_cipher(
                s, fid, Principal.user(str(uid)), reason="fold public vault batches"
            ) as cipher:
                await _fold_vault_batches_with_cipher(s, fid, cipher)
            assert await s.get(VaultBatch, first_batch) is None
            # The next one-way write must not seal to the capsule that was just deleted.
            async with open_public_family_cipher(s, fid, member_id=mid) as second:
                assert second.batch_id != first_batch
                assert await s.get(VaultBatch, second.batch_id) is not None
