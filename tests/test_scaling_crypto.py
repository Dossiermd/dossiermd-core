"""Crypto-agility + key-lifecycle regression tests.

Covers the deferred security items:
* the versioned envelope framing (legacy + v1 read matrix),
* KMS master-key rewrap-all (family DEKs + TOTP secrets),
* per-family DEK rotation (re-encrypt every field, re-wrap under KMS + a new recovery
  phrase, bump key_version, re-wrap shared-record CEKs),
* Argon2 needs-rehash-on-login (patient + admin).

The DB tests reuse conftest's real ASGI client over in-memory SQLite; direct
crypto-boundary writes/reads keep them decoupled from the API create-schemas while
exercising the actual encryption code paths.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import event, select

import app.models  # noqa: F401 - ensure Base.metadata is fully populated for the drift guard
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.measurement import Measurement, MetricType
from app.models.record import MedicalRecord, RecordType
from app.models.share import SharedRecord
from app.models.user import User
from app.security import recovery as recovery_mod
from app.security.boundary import open_family_cipher
from app.security.envelope import ENVELOPE_VERSION, FamilyCipher, generate_dek
from app.security.opaque import unwrap_recovery_v4
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.device_transport import _family_devices
from tests.measurement_helpers import derived_pair

PW = "correct horse battery staple"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PW,
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _unit_id(client, token: str) -> uuid.UUID:
    me = (await client.get("/me", headers=_auth(token))).json()
    return uuid.UUID(me["units"][0]["id"])


# --- direct crypto-boundary helpers (share the conftest-rebound SessionLocal) ---


async def _member_id(session, fid: uuid.UUID) -> uuid.UUID:
    m = (
        (await session.execute(select(FamilyMember).where(FamilyMember.family_id == fid)))
        .scalars()
        .first()
    )
    assert m is not None
    return m.id


async def _make_record(fid: uuid.UUID, title: str) -> uuid.UUID:
    import app.db as _db

    async with _db.SessionLocal() as s:
        rec = MedicalRecord(
            family_id=fid,
            member_id=await _member_id(s, fid),
            record_type=RecordType.condition,
            title_ciphertext=b"",
        )
        s.add(rec)
        await s.flush()
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="test write") as c:
            rec.title_ciphertext = c.encrypt_str(title, context=rec.aad_context("title_ciphertext"))
        await s.commit()
        return rec.id


def _cipher(fid: uuid.UUID) -> FamilyCipher:
    """The family's keys as its device holds them now."""
    keys = _family_devices[fid].bundle(fid)
    return FamilyCipher(
        family_id=str(fid),
        _dek=keys.dk_standard,
        _dk_private=keys.dk_private,
        key_epoch=keys.key_epoch,
        strict_versioned=True,
    )


async def _make_measurement(fid: uuid.UUID, value: float) -> uuid.UUID:
    import app.db as _db

    async with _db.SessionLocal() as s:
        m = Measurement(
            family_id=fid,
            member_id=await _member_id(s, fid),
            metric_type=MetricType.weight,
            unit="kg",
            measured_at=datetime.datetime.now(tz=datetime.UTC),
            value_ciphertext=b"",
        )
        s.add(m)
        await s.flush()
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="test") as c:
            m.value_ciphertext = c.encrypt_str(
                json.dumps({"value": value, "value2": None}),
                context=m.aad_context("value_ciphertext"),
            )
        await s.commit()
        return m.id


async def _read_record_title(fid: uuid.UUID, rid: uuid.UUID) -> str:
    import app.db as _db

    async with _db.SessionLocal() as s:
        rec = await s.get(MedicalRecord, rid)
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="test read") as c:
            return c.decrypt_str(rec.title_ciphertext, context=rec.aad_context("title_ciphertext"))


async def _read_measurement_value(fid: uuid.UUID, mid: uuid.UUID) -> float:
    import app.db as _db

    async with _db.SessionLocal() as s:
        m = await s.get(Measurement, mid)
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="test read") as c:
            return json.loads(
                c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
            )["value"]


async def _user_by_email(email: str) -> User:
    import app.db as _db

    async with _db.SessionLocal() as s:
        return (await s.execute(select(User).where(User.email == email))).scalar_one()


async def _family_key(fid: uuid.UUID) -> FamilyKey:
    import app.db as _db

    async with _db.SessionLocal() as s:
        return (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fid))).scalar_one()


def _family_aad(fid: uuid.UUID) -> bytes:
    return f"family:{fid}".encode()


# ============================================================================
# 1. Versioned envelope framing (pure unit — no DB)
# ============================================================================


def test_envelope_new_write_is_versioned_and_roundtrips():
    c = FamilyCipher(family_id="fam-1", _dek=bytearray(generate_dek()))
    blob = c.encrypt_str("penicillin allergy", context=b"record:1")
    assert blob[0] == ENVELOPE_VERSION == 2  # tagged with the current version (HKDF subkeys)
    assert c.decrypt_str(blob, context=b"record:1") == "penicillin allergy"


def test_envelope_v2_uses_a_per_record_subkey_not_the_dek():
    """v2 encrypts under an HKDF subkey, NOT the DEK directly: decrypting a v2 blob with the
    DEK (as v1 did) must fail, and two different contexts derive different subkeys (domain
    separation), so a blob is unreadable under any other context even before the AAD check."""
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=dek)
    blob = c.encrypt(b"secret", context=b"record:1")
    assert blob[0] == 2

    # Not decryptable as if it were v1 (DEK-direct on the same framing).
    with pytest.raises(InvalidTag):
        AESGCM(dek).decrypt(blob[1:13], blob[13:], c._aad(b"record:1"))
    # Subkeys are context-bound and distinct.
    assert c._subkey(c._aad(b"record:1")) != c._subkey(c._aad(b"record:2"))
    assert c._subkey(c._aad(b"record:1")) != dek


def test_envelope_v1_blob_still_decrypts_after_v2_default():
    """A v1 blob (DEK-direct, version byte 1) written before the v2 switch must still read via
    the dual-read path once v2 is the default."""
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=dek)
    aes = AESGCM(dek)
    nonce = os.urandom(12)
    v1_blob = bytes([1]) + nonce + aes.encrypt(nonce, b"legacy v1", c._aad(b"record:7"))
    assert c.decrypt(v1_blob, context=b"record:7") == b"legacy v1"


def test_envelope_decrypts_legacy_framing():
    """A blob written in the OLD format (no version byte: nonce || ct) still reads."""
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=dek)
    aes = AESGCM(dek)
    nonce = os.urandom(12)
    legacy = nonce + aes.encrypt(nonce, b"legacy secret", c._aad(b"record:1"))
    assert c.decrypt(legacy, context=b"record:1") == b"legacy secret"


def test_envelope_decrypts_legacy_blob_whose_first_byte_collides_with_version():
    """The pathological case: a legacy blob whose leading byte == the version tag, so the
    versioned branch is TRIED and must fall back to legacy framing on auth failure."""
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=dek)
    aes = AESGCM(dek)
    nonce = bytes([ENVELOPE_VERSION]) + os.urandom(11)  # collide the first byte with the tag
    legacy = nonce + aes.encrypt(nonce, b"edge", c._aad(b"record:1"))
    assert legacy[0] == ENVELOPE_VERSION
    assert c.decrypt(legacy, context=b"record:1") == b"edge"


def test_envelope_current_and_legacy_agree_on_plaintext():
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=dek)
    aes = AESGCM(dek)
    nonce = os.urandom(12)
    legacy = nonce + aes.encrypt(nonce, b"same plaintext", c._aad(b"record:9"))
    current = c.encrypt(b"same plaintext", context=b"record:9")
    assert c.decrypt(legacy, context=b"record:9") == b"same plaintext"
    assert c.decrypt(current, context=b"record:9") == b"same plaintext"
    assert current[0] == ENVELOPE_VERSION
    assert len(current) == len(legacy) + 1  # exactly one version byte longer


def test_envelope_wrong_aad_still_fails_on_v1_and_legacy():
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=dek)
    v1 = c.encrypt_str("secret", context=b"record:1")
    with pytest.raises(InvalidTag):
        c.decrypt_str(v1, context=b"record:2")
    aes = AESGCM(dek)
    nonce = os.urandom(12)
    legacy = nonce + aes.encrypt(nonce, b"secret", c._aad(b"record:1"))
    with pytest.raises(InvalidTag):
        c.decrypt(legacy, context=b"record:2")


def test_envelope_wrong_key_fails():
    a = FamilyCipher(family_id="fam-1", _dek=bytearray(generate_dek()))
    b = FamilyCipher(family_id="fam-1", _dek=bytearray(generate_dek()))
    blob = a.encrypt_str("x", context=b"c")
    with pytest.raises(InvalidTag):
        b.decrypt_str(blob, context=b"c")


# ============================================================================
# 2. The encrypted-model registry stays in sync with the models (drift guard)
# ============================================================================


def test_registry_covers_every_encrypted_column():
    from app.models.base import Base
    from app.security.rotation import ENCRYPTED_MODELS

    covered = {(spec.model.__tablename__, f.attr) for spec in ENCRYPTED_MODELS for f in spec.fields}
    # Columns deliberately handled OUTSIDE the generic registry (see rotation.py notes).
    special = {
        ("shared_records", "payload_ciphertext"),  # encrypted under a per-share CEK
        ("record_chunks", "chunk_ciphertext"),  # derived RAG cache — dropped, not rotated
        ("record_chunks", "embedding_ciphertext"),  # derived RAG cache — dropped, not rotated
        ("document_chunks", "chunk_ciphertext"),  # derived RAG cache — dropped, not rotated
        ("document_chunks", "embedding_ciphertext"),  # derived RAG cache — dropped, not rotated
    }
    declared = {
        (table.name, col.name)
        for table in Base.metadata.tables.values()
        for col in table.columns
        if col.name.endswith("_ciphertext")
    }
    missing = declared - covered - special
    assert not missing, f"encrypted columns not handled by DEK rotation: {sorted(missing)}"


def test_registry_marks_every_fs_offloadable_blob():
    """Every model with a ``*_storage_backend`` column (a blob that CAN be offloaded to the
    fs blob store) must have its blob field registered with ``backend_col``/``ref_col`` in
    ENCRYPTED_MODELS — otherwise DEK rotation would silently skip the fs-held ciphertext,
    leaving it under the retired DEK and orphaning it. This guards against that regression."""
    from app.models.base import Base
    from app.security.rotation import ENCRYPTED_MODELS

    declared_backends = {
        (table.name, col.name)
        for table in Base.metadata.tables.values()
        for col in table.columns
        if col.name.endswith("_storage_backend")
    }
    covered_backends = {
        (spec.model.__tablename__, f.backend_col)
        for spec in ENCRYPTED_MODELS
        for f in spec.fields
        if f.backend_col
    }
    missing = declared_backends - covered_backends
    assert not missing, (
        f"fs-offloadable blob columns not backend-aware in DEK rotation: {sorted(missing)}"
    )


# ============================================================================
# 3. KMS master-key rewrap-all
# ============================================================================


@pytest.mark.asyncio
async def test_rewrap_master_rewraps_totp(client):
    import app.db as _db
    import app.security.kms as kms_mod
    from app.security.kms import LocalKMS
    from app.security.rotation import rewrap_all

    await _register(client, "master@example.com")

    old_kms = kms_mod.get_kms()  # the process's configured (old) master key
    user = await _user_by_email("master@example.com")
    uid = user.id
    secret = "JBSWY3DPEHPK3PXP"  # a TOTP secret, master-key-wrapped like auth._enc_totp
    async with _db.SessionLocal() as s:
        u = await s.get(User, uid)
        u.totp_secret = base64.b64encode(
            old_kms.wrap(secret.encode(), aad=f"totp:{uid}".encode())
        ).decode()
        await s.commit()

    new_kms = LocalKMS(os.urandom(32))
    async with _db.SessionLocal() as s:
        counts = await rewrap_all(s, old_kms, new_kms)
        await s.commit()
    assert counts["totp_rewrapped"] == 1

    # The re-wrapped TOTP secret unwraps under the new master key.
    u = await _user_by_email("master@example.com")
    assert (
        new_kms.unwrap(base64.b64decode(u.totp_secret), aad=f"totp:{uid}".encode()).decode()
        == secret
    )


@pytest.mark.asyncio
async def test_rewrap_master_leaves_legacy_plaintext_totp_alone(client):
    import app.db as _db
    import app.security.kms as kms_mod
    from app.security.kms import LocalKMS
    from app.security.rotation import rewrap_all_totp_secrets

    body = await _register(client, "legacytotp@example.com")
    await _unit_id(client, body["access_token"])
    user = await _user_by_email("legacytotp@example.com")
    async with _db.SessionLocal() as s:
        u = await s.get(User, user.id)
        u.totp_secret = (
            "PLAINTEXTSECRET"  # a legacy, un-wrapped enrolment (auth._dec_totp fallback)
        )
        await s.commit()

    async with _db.SessionLocal() as s:
        rewrapped, skipped = await rewrap_all_totp_secrets(
            s, kms_mod.get_kms(), LocalKMS(os.urandom(32))
        )
        await s.commit()
    assert rewrapped == 0 and skipped == 1
    u = await _user_by_email("legacytotp@example.com")
    assert u.totp_secret == "PLAINTEXTSECRET"  # untouched — never breaks a legacy enrolment


# ============================================================================
# 4. Per-family DEK rotation
# ============================================================================


@pytest.mark.asyncio
async def test_a_key_change_reencrypts_all_fields(client):
    import app.db as _db
    from tests.key_change_helpers import change_family_keys

    body = await _register(client, "rotate@example.com")
    fid = await _unit_id(client, body["access_token"])
    record_id = await _make_record(fid, "confidential diagnosis")
    meas_id = await _make_measurement(fid, 72.5)

    before = await _family_key(fid)
    old_cipher = _cipher(fid)

    async with _db.SessionLocal() as s:
        phrase = await change_family_keys(s, fid, Principal.worker("test"))
        await s.commit()
    assert len(phrase.split()) == 24  # a fresh 24-word recovery phrase (256-bit)
    assert recovery_mod.is_valid_recovery_code(phrase)

    after = await _family_key(fid)
    assert after.recovery_wrapped_dek != before.recovery_wrapped_dek
    assert (after.key_version, after.key_epoch) == (before.key_version + 1, before.key_epoch + 1)

    # The data still decrypts, under the new key.
    assert await _read_record_title(fid, record_id) == "confidential diagnosis"
    assert await _read_measurement_value(fid, meas_id) == 72.5

    # The OLD key can no longer decrypt the new ciphertext — proves it was re-encrypted.
    async with _db.SessionLocal() as s:
        rec = await s.get(MedicalRecord, record_id)
        with pytest.raises(InvalidTag):
            old_cipher.decrypt(rec.title_ciphertext, context=rec.aad_context("title_ciphertext"))
        m = await s.get(Measurement, meas_id)
        new_cipher = _cipher(fid)
        assert derived_pair(new_cipher, m) == {"value": 72.5, "value2": None}
        with pytest.raises(InvalidTag):
            old_cipher.decrypt(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
        with pytest.raises(InvalidTag):
            new_cipher.decrypt(m.value_ciphertext, context=m.aad_context("notes_ciphertext"))

    # The NEW recovery phrase opens the NEW keys (recovery wrap is consistent).
    keys = _family_devices[fid].families[fid][1]
    assert unwrap_recovery_v4(fid, phrase, after.recovery_wrapped_dek) == keys


@pytest.mark.asyncio
async def test_a_key_change_reencrypts_fs_offloaded_blob(client, tmp_path, monkeypatch):
    """Regression: with DM_BLOB_BACKEND=fs, a document/photo/route blob lives in the blob
    store (DB column empty). DEK rotation MUST re-encrypt it to a new ref under the new DEK,
    and the caller MUST be able to purge the superseded old-DEK ref. Before the fix, rotation
    skipped fs blobs entirely and then destroyed the old DEK's wraps → permanent data loss."""
    import datetime as _dt

    import app.db as _db
    from app.models.blob_delete import BlobDelete
    from app.models.document import Document, DocumentType, ParseStatus
    from app.security.rotation import purge_rotation_blobs
    from app.services.blobstore import BACKEND_FS, BlobNotFound, FsBlobStore, new_ref
    from tests.key_change_helpers import change_family_keys

    store = FsBlobStore(str(tmp_path))
    # Route rotation's blob reads/writes/deletes to our tmp fs store. The active backend is the
    # harness default "db": a rotation follows the backend the row recorded.
    monkeypatch.setattr("app.security.rotation.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.blob_mutation.blob_store_for", lambda backend: store)

    body = await _register(client, "fsrotate@example.com")
    fid = await _unit_id(client, body["access_token"])
    old_cipher = _cipher(fid)
    plaintext = b"%PDF-1.4 confidential scan bytes"

    async with _db.SessionLocal() as s:
        member_id = await _member_id(s, fid)
        doc = Document(
            family_id=fid,
            member_id=member_id,
            filename="scan.pdf",
            content_type="application/pdf",
            size_bytes=len(plaintext),
            document_type=DocumentType.imaging,
            document_date=_dt.date(2026, 7, 6),
            parse_status=ParseStatus.pending,
            content_ciphertext=b"",  # fs backend keeps the DB column empty
            storage_backend=BACKEND_FS,
        )
        s.add(doc)
        await s.flush()  # assign id for AAD binding
        old_ref = new_ref(fid)
        ciphertext = old_cipher.encrypt(plaintext, context=doc.aad_context("content_ciphertext"))
        await store.put(old_ref, ciphertext)
        doc.storage_ref = old_ref
        await s.commit()
        doc_id = doc.id
        doc_aad = doc.aad_context("content_ciphertext")

    async with _db.SessionLocal() as s:
        await change_family_keys(s, fid, Principal.worker("test"))
        await s.commit()
        # A command stopped right here, or a store that refuses, loses nothing: the old file is
        # queued by the rotation's own transaction and the worker deletes it.
        queued = list(await s.scalars(select(BlobDelete)))
        assert [(row.backend, row.ref) for row in queued] == [(BACKEND_FS, old_ref)]
        purged = await purge_rotation_blobs(s)
    assert purged == 1  # the superseded old ref was deleted post-commit

    async with _db.SessionLocal() as s:
        doc = await s.get(Document, doc_id)
        assert doc.storage_ref != old_ref  # written to a NEW ref (no in-place overwrite)
        new_bytes = await store.get(doc.storage_ref)
        # The blob decrypts under the NEW DEK with the same (id-bound) AAD.
        assert _cipher(fid).decrypt(new_bytes, context=doc_aad) == plaintext
        # ...and NOT under the old DEK — proves it was actually re-encrypted, not copied.
        with pytest.raises(InvalidTag):
            old_cipher.decrypt(new_bytes, context=doc_aad)

    # The old-DEK ciphertext file is gone (a leaked old DEK can't read it off disk anymore).
    with pytest.raises(BlobNotFound):
        await store.get(old_ref)


@pytest.mark.asyncio
async def test_rewrap_master_refuses_credentials_neither_key_opens(monkeypatch, client, capsys):
    """Finishing would send the operator on to replace the only key that opens them, for
    example after a second run with a different new key. What it moved is not saved either:
    otherwise no single key would open everything."""
    from pydantic import SecretStr

    import app.db as _db
    import app.security.kms as kms_mod
    from app import cli
    from app.config import get_settings
    from app.security.kms import LocalKMS

    await _register(client, "skipped@example.com")
    uid = (await _user_by_email("skipped@example.com")).id
    old_kms, other = kms_mod.get_kms(), LocalKMS(os.urandom(32))
    aad = f"totp:{uid}".encode()
    before = base64.b64encode(old_kms.wrap(b"T" * 20, aad=aad)).decode()
    lost = base64.b64encode(other.wrap(b"P" * 20, aad=aad)).decode()
    async with _db.SessionLocal() as s:
        user = await s.get(User, uid)
        user.totp_secret, user.totp_pending_secret = before, lost
        await s.commit()

    async def stored():
        async with _db.SessionLocal() as s:
            user = await s.get(User, uid)
            return user.totp_secret, user.totp_pending_secret

    async def family_wraps():
        async with _db.SessionLocal() as s:
            return list(await s.scalars(select(FamilyKey.wrapped_dek)))

    families = await family_wraps()

    monkeypatch.setattr(cli, "SessionLocal", _db.SessionLocal)
    monkeypatch.setattr(
        get_settings(), "khs_seed", SecretStr(base64.b64encode(os.urandom(32)).decode())
    )
    new_key = os.urandom(32)
    command = ["rewrap-master", "--new-key", base64.b64encode(new_key).decode()]
    with pytest.raises(SystemExit) as stopped:
        await cli._rewrap_master(cli.build_parser().parse_args(command))
    assert stopped.value.code == 1
    assert '{"totp_skipped": 1}' in (err := capsys.readouterr().err) and "Done" not in err
    assert await stored() == (before, lost)
    assert families and await family_wraps() == families

    # The current key as the "new" one would rotate nothing and look like success.
    same = base64.b64encode(get_settings().master_key_bytes()).decode()
    with pytest.raises(SystemExit):
        await cli._rewrap_master(
            cli.build_parser().parse_args(["rewrap-master", "--new-key", same, "--accept-skipped"])
        )
    assert "the new key is the current key" in capsys.readouterr().err
    assert await stored() == (before, lost)

    await cli._rewrap_master(cli.build_parser().parse_args([*command, "--accept-skipped"]))
    assert "Done" in capsys.readouterr().err
    moved, left = await stored()
    assert LocalKMS(new_key).unwrap(base64.b64decode(moved), aad=aad) == b"T" * 20
    assert left == lost


@pytest.mark.asyncio
async def test_a_key_change_reads_large_columns_one_row_at_a_time(client, monkeypatch):
    """A family bigger than one batch is re-encrypted whole, and a column that can hold a file
    is never part of the batched read (that would hold a batch of files in memory)."""
    import app.db as _db
    from app.models.document import Document, DocumentType, ParseStatus
    from app.security import rotation
    from tests.key_change_helpers import change_family_keys

    monkeypatch.setattr(rotation, "_REENCRYPT_BATCH", 2)
    body = await _register(client, "batches@example.com")
    fid = await _unit_id(client, body["access_token"])
    readings = [await _make_measurement(fid, 60.0 + n) for n in range(5)]
    files: dict[uuid.UUID, bytes] = {}
    async with _db.SessionLocal() as s:
        member_id = await _member_id(s, fid)
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="test") as c:
            for n in range(5):
                doc = Document(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=member_id,
                    filename="scan.pdf",
                    content_type="application/pdf",
                    size_bytes=6,
                    document_type=DocumentType.imaging,
                    parse_status=ParseStatus.pending,
                )
                files[doc.id] = f"file {n}".encode()
                doc.content_ciphertext = c.encrypt(
                    files[doc.id], context=doc.aad_context("content_ciphertext")
                )
                s.add(doc)
        await s.commit()

    reasons: list[str] = []
    audit = rotation.record_audit

    async def seen(session, **entry):
        reasons.append(entry["reason"])
        await audit(session, **entry)

    monkeypatch.setattr(rotation, "record_audit", seen)
    reads: list[str] = []

    def record(_conn, _cursor, statement, *_):
        # The other read of files takes only those still sealed one-way, and there are none.
        if statement.startswith("SELECT documents.content_ciphertext"):
            reads.append(statement)

    async with _db.SessionLocal() as s:
        engine = s.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            await change_family_keys(s, fid, Principal.worker("test"))
        finally:
            event.remove(engine, "before_cursor_execute", record)
        await s.commit()
    assert len(reads) == 5 and all("WHERE documents.id = ?" in sql for sql in reads)
    # Five readings and five documents hold one encrypted field each, and the person their name.
    assert reasons[-1].startswith("tno family keys rotated: 11 fields re-encrypted")

    for n, reading in enumerate(readings):
        assert await _read_measurement_value(fid, reading) == 60.0 + n
    async with _db.SessionLocal() as s:
        async with open_family_cipher(s, fid, Principal.worker("test"), reason="test read") as c:
            for doc_id, content in files.items():
                stored = await s.scalar(
                    select(Document.content_ciphertext).where(Document.id == doc_id)
                )
                aad = Document(id=doc_id).aad_context("content_ciphertext")
                assert c.decrypt(stored, context=aad) == content


@pytest.mark.asyncio
async def test_a_key_change_missing_family_raises(client):
    import app.db as _db
    from tests.key_change_helpers import change_family_keys

    await _register(client, "nokey@example.com")  # ensures the app/schema is up
    async with _db.SessionLocal() as s:
        with pytest.raises(LookupError):
            await change_family_keys(s, uuid.uuid4(), Principal.worker("test"))


@pytest.mark.asyncio
async def test_a_key_change_rewraps_shared_record_ceks(client):
    import app.db as _db
    from app.services.sharing import read_shared, share_record
    from tests.key_change_helpers import change_family_keys

    a = await _register(client, "owner@example.com")
    b = await _register(client, "recipient@example.com")
    a_unit = await _unit_id(client, a["access_token"])
    b_unit = await _unit_id(client, b["access_token"])
    a_user = await _user_by_email("owner@example.com")
    from tests.test_sharing import _accept_connection

    await _accept_connection(client, a["access_token"], str(a_unit), b["access_token"], str(b_unit))

    record_id = await _make_record(a_unit, "shared hereditary condition")

    async with _db.SessionLocal() as s:
        rec = await s.get(MedicalRecord, record_id)
        shared = await share_record(
            s,
            record=rec,
            recipient_family_id=b_unit,
            principal=Principal.worker("test"),
            shared_by_user_id=a_user.id,
        )
        await s.commit()
        shared_id = shared.id

    async def _recipient_reads() -> str:
        async with _db.SessionLocal() as s:
            sh = await s.get(SharedRecord, shared_id)
            recipient = await _user_by_email("recipient@example.com")
            return (
                await read_shared(s, sh, Principal.worker("test"), recipient_user_id=recipient.id)
            )["title"]

    assert await _recipient_reads() == "shared hereditary condition"  # baseline

    # Rotate the RECIPIENT's DEK → its recipient-side CEK wrap must be re-wrapped.
    async with _db.SessionLocal() as s:
        await change_family_keys(s, b_unit, Principal.worker("test"))
        await s.commit()
    assert await _recipient_reads() == "shared hereditary condition"

    # Rotate the OWNER's DEK → owner-side CEK wrap re-wrapped; recipient still reads;
    # and the owner-side wrap unwraps the CEK under the owner's NEW dek.
    async with _db.SessionLocal() as s:
        await change_family_keys(s, a_unit, Principal.worker("test"))
        await s.commit()
    assert await _recipient_reads() == "shared hereditary condition"

    async with _db.SessionLocal() as s:
        sh = await s.get(SharedRecord, shared_id)
        cek = _cipher(a_unit).decrypt(
            sh.cek_wrapped_owner, context=sh.cek_context("cek_wrapped_owner")
        )
        content = FamilyCipher(family_id=str(sh.id), _dek=cek)
        payload = json.loads(content.decrypt_str(sh.payload_ciphertext, context=b"shared-payload"))
        assert payload["title"] == "shared hereditary condition"


# ============================================================================
# 5. Argon2 needs-rehash on operator login
# ============================================================================


@pytest.mark.asyncio
async def test_admin_login_rehashes_when_outdated(client, monkeypatch):
    import app.api.admin_auth as admin_mod
    import app.db as _db
    from app.models.admin_user import AdminRole, AdminUser
    from app.security.passwords import hash_password

    email, pw = "op@example.com", "operator-password-123"
    async with _db.SessionLocal() as s:
        s.add(
            AdminUser(
                email=email,
                password_hash=hash_password(pw),
                display_name="Op",
                role=AdminRole.super_admin,
            )
        )
        await s.commit()

    async def _admin_hash() -> str:
        async with _db.SessionLocal() as s:
            return (
                (await s.execute(select(AdminUser).where(AdminUser.email == email)))
                .scalar_one()
                .password_hash
            )

    from tests.operator_cases import operator_bearer

    # The upgrade happens on the password step of a real password + UV sign-in;
    # the challenge captures the upgraded fingerprint, so that sign-in still completes.
    await operator_bearer(client, email=email, password=pw)  # enroll; current params
    before = await _admin_hash()
    monkeypatch.setattr(admin_mod, "needs_rehash", lambda _h: True)
    assert await operator_bearer(client, email=email, password=pw)
    assert await _admin_hash() != before


@pytest.mark.asyncio
async def test_rewrap_master_refuses_while_master_derived_keys_exist(client, monkeypatch, capsys):
    """OPAQUE sign-in keys are DERIVED from the master key, not wrapped by it: a new key would
    lock every OPAQUE login out. The command refuses before it changes anything."""
    import argparse

    import app.db as _db
    from app import cli

    await _register(client, "derived@example.com")
    user = await _user_by_email("derived@example.com")
    async with _db.SessionLocal() as s:
        u = await s.get(User, user.id)
        u.opaque_record = b"r" * 158
        await s.commit()
    monkeypatch.setattr(cli, "SessionLocal", _db.SessionLocal)

    async def wraps() -> list[bytes | None]:
        async with _db.SessionLocal() as s:
            return [k.wrapped_dek for k in await s.scalars(select(FamilyKey))]

    before = await wraps()
    new_key = base64.b64encode(os.urandom(32)).decode()
    with pytest.raises(SystemExit) as stopped:
        await cli._rewrap_master(argparse.Namespace(new_key=new_key))
    assert stopped.value.code == 1
    assert cli.REWRAP_MASTER_REFUSED in capsys.readouterr().err
    assert await wraps() == before


@pytest.mark.asyncio
async def test_rewrap_master_runs_once_the_khs_seed_is_pinned_and_moves_connector_keys(
    client, monkeypatch
):
    """With DM_KHS_SEED pinned the derived keys no longer depend on the master key, so the
    command runs, and a TNO connector credential's wrapped key moves to the new master key
    while its sealed bundle stays byte for byte."""
    import argparse

    from pydantic import SecretStr

    import app.db as _db
    import app.security.kms as kms_mod
    from app import cli
    from app.config import get_settings
    from app.models.integration import Integration
    from app.security.kms import LocalKMS
    from app.services import oauth_health

    body = await _register(client, "pinned@example.com")
    fid = await _unit_id(client, body["access_token"])
    user = await _user_by_email("pinned@example.com")
    old_kms = kms_mod.get_kms()
    aad_holder: dict[str, bytes] = {}
    async with _db.SessionLocal() as s:
        u = await s.get(User, user.id)
        u.opaque_record = b"r" * 158
        member_id = await s.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == uuid.UUID(str(fid)))
        )
        integ = Integration(
            family_id=uuid.UUID(str(fid)),
            member_id=member_id,
            provider="oura",
            connected_by_user_id=user.id,
            credentials_ciphertext=b"",
        )
        s.add(integ)
        await s.flush()
        aad = oauth_health.kms_credential_aad(integ.id)
        key = os.urandom(32)
        nonce = os.urandom(12)
        sealed = nonce + AESGCM(key).encrypt(nonce, b'{"access_token": "t"}', aad)
        integ.credentials_ciphertext = oauth_health.join_kms_credential(
            old_kms.wrap(key, aad=aad), sealed
        )
        aad_holder["aad"], aad_holder["sealed"] = aad, sealed
        integ_id = integ.id
        await s.commit()

    new_key = os.urandom(32)
    monkeypatch.setattr(cli, "SessionLocal", _db.SessionLocal)
    monkeypatch.setattr(
        get_settings(), "khs_seed", SecretStr(base64.b64encode(os.urandom(32)).decode())
    )
    await cli._rewrap_master(
        argparse.Namespace(new_key=base64.b64encode(new_key).decode(), accept_skipped=False)
    )

    async with _db.SessionLocal() as s:
        blob = (await s.get(Integration, integ_id)).credentials_ciphertext
    wrapped, sealed = oauth_health.split_kms_credential(blob)
    assert sealed == aad_holder["sealed"]
    moved = LocalKMS(new_key).unwrap(wrapped, aad=aad_holder["aad"])
    assert AESGCM(moved).decrypt(sealed[:12], sealed[12:], aad_holder["aad"]) == (
        b'{"access_token": "t"}'
    )
