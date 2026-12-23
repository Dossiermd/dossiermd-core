"""``vault_batches`` stay bounded.

Before the fix a family's pending one-way batches grew without limit, and a batch that could
never fold (a malformed capsule, a corrupt row) made every keyed write re-run the full-table
inline fold forever.
"""

from __future__ import annotations

import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update

import app.db as _db
import app.security.boundary as _boundary
from app.config import get_settings
from app.models.family_key import VaultBatch
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundVia
from app.models.measurement import Measurement, MetricType
from app.security.boundary import open_family_cipher, open_public_family_cipher
from app.security.grant_context import with_vault_bundle
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.services import blob_mutation
from app.services.blob_codec import compress_blob
from app.services.blobstore import BlobNotFound, FsBlobStore
from app.services.inbound_mail import storage
from app.services.measurement import MeasurementValue, write_measurement_value
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


async def _batch_count(fid) -> int:
    async with _db.SessionLocal() as s:
        return int(
            await s.scalar(
                select(func.count()).select_from(VaultBatch).where(VaultBatch.family_id == fid)
            )
            or 0
        )


async def test_a_family_holds_at_most_the_pending_batch_cap(client, monkeypatch):
    _uid, fid, mid, *_ = await _seed_tno_family(email="tno-cap@example.com")
    monkeypatch.setattr(_boundary, "MAX_PENDING_VAULT_BATCHES", 2)
    for _ in range(2):
        async with _db.SessionLocal() as s:
            async with open_public_family_cipher(s, fid, member_id=mid):
                pass
            await s.commit()
    assert await _batch_count(fid) == 2

    # Before the fix a third (and a thousandth) batch was opened.
    async with _db.SessionLocal() as s:
        with pytest.raises(HTTPException) as caught:
            async with open_public_family_cipher(s, fid, member_id=mid):
                pass
    assert caught.value.status_code == 428
    assert caught.value.detail["code"] == "vault_pending_batches"
    assert await _batch_count(fid) == 2


async def test_an_unfoldable_batch_stops_triggering_the_inline_fold(client, monkeypatch):
    uid, fid, mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-fold@example.com"
    )
    async with _db.SessionLocal() as s:
        async with open_public_family_cipher(s, fid, member_id=mid) as pub:
            m = Measurement(
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=datetime.datetime(2026, 5, 1, tzinfo=datetime.UTC),
                value_ciphertext=b"",
            )
            write_measurement_value(pub, m, reading=MeasurementValue(70.0, None, None))
            s.add(m)
            await s.flush()
        await s.commit()
    # A malformed capsule: the row it seals can never be folded.
    async with _db.SessionLocal() as s:
        await s.execute(
            update(VaultBatch).where(VaultBatch.family_id == fid).values(kem_capsule=b"\x00" * 1120)
        )
        await s.commit()

    folds = 0
    real_fold = _boundary._fold_vault_batches_with_cipher

    async def counting_fold(*args, **kwargs):
        nonlocal folds
        folds += 1
        return await real_fold(*args, **kwargs)

    monkeypatch.setattr(_boundary, "_fold_vault_batches_with_cipher", counting_fold)
    # The inline fold runs only on a grant-header request.
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    _boundary._FOLD_FAILURES.clear()

    for _ in range(_boundary.FOLD_MAX_FAILURES + 3):
        async with _db.SessionLocal() as s:
            bundle = VaultKeyBundle(
                family_id=fid,
                key_epoch=1,
                dk_standard=bytearray(dk_std),
                priv_vault_seed=bytearray(vault_kp.seed),
            )
            with with_vault_bundle(bundle):
                async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="write"):
                    pass
            await s.commit()

    # Before the fix: one full-table fold per write (6). Now it stops after the bound.
    assert folds == _boundary.FOLD_MAX_FAILURES
    assert await _batch_count(fid) == 1


async def _forwarded_email(uid, fid, tag="a"):
    """One forwarded email sealed one-way, in the active store: (message id, file ref)."""
    async with _db.SessionLocal() as s:
        address = await s.scalar(select(InboundAddress).where(InboundAddress.user_id == uid))
        if address is None:
            address = InboundAddress(
                user_id=uid, family_id=fid, token_hash="t" * 64, token_wrapped="w", slug="inbox"
            )
            s.add(address)
            await s.flush()
        now = datetime.datetime.now(datetime.UTC)
        msg = InboundMessage(
            family_id=fid,
            owner_user_id=uid,
            address_id=address.id,
            received_at=now,
            expires_at=now + datetime.timedelta(days=30),
            via=InboundVia.cli,
            dedup_hash=tag * 64,
        )
        s.add(msg)
        await s.flush()
        async with open_public_family_cipher(s, fid, outsider=True) as pub:
            sealed = pub.encrypt(compress_blob(b"mail"), context=msg.aad_context("raw_ciphertext"))
        await storage.put_raw(s, msg, sealed)
        await s.commit()
        return msg.id, msg.raw_storage_ref


@pytest.mark.parametrize("outcome", ["commit", "store down", "rollback"])
async def test_folding_a_forwarded_email_keeps_exactly_one_file(
    client, monkeypatch, tmp_path, outcome
):
    """A fold re-encrypts the offloaded original into a new file. Before the fix the old file
    stayed for good, and a refused write left the row naming a file that never existed."""
    uid, fid, _mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-mail@example.com"
    )
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    _boundary._FOLD_FAILURES.clear()
    msg_id, old_ref = await _forwarded_email(uid, fid)

    async def refuse(ref, data):
        raise OSError("disk full")

    async def read_raw(end="commit"):
        bundle = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        )
        async with _db.SessionLocal() as s:
            with with_vault_bundle(bundle):
                async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="write"):
                    pass
                row = await s.get(InboundMessage, msg_id)
                raw = await storage.decrypt_raw(s, row, reason="read")
            await getattr(s, end)()
        await blob_mutation.run_due_blob_deletes()
        return raw

    with monkeypatch.context() as during:
        if outcome == "store down":
            during.setattr(store, "put", refuse)
        assert await read_raw("rollback" if outcome == "rollback" else "commit") == b"mail"
    async with _db.SessionLocal() as s:
        ref = (await s.get(InboundMessage, msg_id)).raw_storage_ref
    folded = outcome == "commit"
    assert (ref != old_ref) is folded
    assert await _batch_count(fid) == (0 if folded else 1)
    files = [p.stem for p in tmp_path.rglob("*.bin")]
    assert ref.rsplit("/", 1)[-1].split(".")[0] in files
    # After a rollback the new file is the worker's to delete (test_blob_commit_outcome.py).
    assert len(files) == (2 if outcome == "rollback" else 1)
    assert await read_raw() == b"mail"


async def _open_and_read(uid, fid, dk_std, vault_kp, msg_id) -> bytes:
    """A keyed write (which folds), then the original in a later request."""

    def bundle():
        return VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(vault_kp.seed),
        )

    async with _db.SessionLocal() as s:
        with with_vault_bundle(bundle()):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="write"):
                pass
        await s.commit()
    async with _db.SessionLocal() as s:
        with with_vault_bundle(bundle()):
            row = await s.get(InboundMessage, msg_id)
            return await storage.decrypt_raw(s, row, reason="read")


async def test_a_forwarded_email_opens_and_folds_after_the_storage_backend_changes(
    client, monkeypatch, tmp_path
):
    """Before the fix the fold looked in the new store, found nothing and deleted the batch."""
    uid, fid, _mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-switch@example.com"
    )
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    _boundary._FOLD_FAILURES.clear()
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    msg_id, _ref = await _forwarded_email(uid, fid)

    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    assert await _open_and_read(uid, fid, dk_std, vault_kp, msg_id) == b"mail"
    assert await _batch_count(fid) == 0
    async with _db.SessionLocal() as s:
        assert (await s.get(InboundMessage, msg_id)).raw_storage_backend == "db"


@pytest.mark.parametrize("failure", ["missing", "store down", "new store down"])
async def test_a_forwarded_email_that_cannot_be_folded_keeps_its_batch(
    client, monkeypatch, tmp_path, failure
):
    """Before the fix a missing file lost its batch, so the email stayed sealed even once the
    file was back; a store that was down failed the whole request."""
    uid, fid, mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-unread@example.com"
    )
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    _boundary._FOLD_FAILURES.clear()
    msg_id, _ref = await _forwarded_email(uid, fid)
    second_id, _ref = await _forwarded_email(uid, fid, tag="b")
    async with _db.SessionLocal() as s:
        email_batches = set(await s.scalars(select(VaultBatch.id)))
        # The family's own sync, and an outsider's intake answers on another day.
        async with open_public_family_cipher(s, fid, member_id=mid):
            pass
        async with open_public_family_cipher(s, fid, outsider=True) as intake:
            intake._vault_batch.created_at -= datetime.timedelta(days=1)
        await s.commit()
    calls = []

    async def fail(ref, data=None):
        calls.append(ref)
        raise BlobNotFound(ref) if failure == "missing" else OSError("store down")

    if failure != "missing":
        # Any time lost on a failed call is too much, as a real timeout would be.
        monkeypatch.setattr(_boundary, "_FOLD_STORE_WAIT_S", 0.0)
    with monkeypatch.context() as during:
        if failure == "new store down":
            during.setattr(store, "put", fail)
            assert await _open_and_read(uid, fid, dk_std, vault_kp, msg_id) == b"mail"
        else:
            during.setattr(store, "get", fail)
            with pytest.raises((LookupError, OSError)):
                await _open_and_read(uid, fid, dk_std, vault_kp, msg_id)
            calls.pop()  # that read, not the fold's
    # A missing file does not stop the next email; a store that is down is tried once per fold
    # (opening the email after a failed write folds again).
    assert len(calls) == {"missing": 2, "store down": 1, "new store down": 2}[failure]
    async with _db.SessionLocal() as s:
        assert set(await s.scalars(select(VaultBatch.id))) == email_batches

    for each in (msg_id, second_id):
        assert await _open_and_read(uid, fid, dk_std, vault_kp, each) == b"mail"
    assert await _batch_count(fid) == 0


@pytest.mark.parametrize("damaged", [0, 1])
async def test_an_email_that_cannot_be_decrypted_does_not_hold_back_the_next(
    client, monkeypatch, tmp_path, damaged
):
    """Only failed store calls count towards the fold's store wait. Either email may come first."""
    uid, fid, _mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-damaged@example.com"
    )
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    monkeypatch.setattr(_boundary, "_FOLD_STORE_WAIT_S", 0.0)
    _boundary._FOLD_FAILURES.clear()
    emails = [await _forwarded_email(uid, fid), await _forwarded_email(uid, fid, tag="b")]
    ref = emails[damaged][1]
    raw = await store.get(ref)
    await store.put(ref, raw[:-1] + bytes([raw[-1] ^ 1]))

    good_id = emails[1 - damaged][0]
    assert await _open_and_read(uid, fid, dk_std, vault_kp, good_id) == b"mail"
    assert await _batch_count(fid) == 1  # only the damaged email's


@pytest.mark.parametrize("old", [0, 1])
async def test_a_dead_old_store_does_not_hold_back_emails_kept_elsewhere(
    client, monkeypatch, tmp_path, old
):
    """The store wait is counted per store. Either email may come first."""
    uid, fid, _mid, _tv, dk_std, _dk_priv, vault_kp, _ = await _seed_tno_family(
        email="tno-dead-old@example.com"
    )
    monkeypatch.setattr(_boundary, "is_grant_header_request", lambda: True)
    monkeypatch.setattr(_boundary, "_FOLD_STORE_WAIT_S", 0.0)
    _boundary._FOLD_FAILURES.clear()
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    emails = [await _forwarded_email(uid, fid), await _forwarded_email(uid, fid, tag="b")]
    async with _db.SessionLocal() as s:
        (await s.get(InboundMessage, emails[old][0])).raw_storage_backend = "s3"
        await s.commit()

    class DeadStore:
        async def get(self, ref):
            raise OSError("store down")

    real = storage.blob_store_for
    monkeypatch.setattr(storage, "blob_store_for", lambda b: DeadStore() if b == "s3" else real(b))

    healthy_id, healthy_ref = emails[1 - old]
    assert await _open_and_read(uid, fid, dk_std, vault_kp, healthy_id) == b"mail"
    async with _db.SessionLocal() as s:
        # Folded: written again under a new name.
        assert (await s.get(InboundMessage, healthy_id)).raw_storage_ref != healthy_ref
