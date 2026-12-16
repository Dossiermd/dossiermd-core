# ruff: noqa: F811
"""Master rewrap releases family locks and resumes durable partial progress."""

import uuid

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import event, select

from app.models.family_key import FamilyKey
from app.security.kms import LocalKMS
from app.security.rotation import _family_aad, rewrap_all_families
from tests.test_family_crypto_transactions import db_session  # noqa: F401


async def seed_keys(session, count, kms):
    deks = {uuid.UUID(int=i + 1): bytes([i % 256]) * 32 for i in range(count)}
    session.add_all(
        FamilyKey(family_id=fid, wrapped_dek=kms.wrap(dek, aad=_family_aad(fid)))
        for fid, dek in deks.items()
    )
    await session.commit()
    return deks


async def test_many_families_commit_with_only_one_crypto_lock(db_session):
    old = LocalKMS(b"1" * 32)
    new = LocalKMS(b"2" * 32)
    deks = await seed_keys(db_session, 130, old)
    held_at_commit = []

    def observe(session):
        held_at_commit.append(set(session.info.get("family_crypto_locks", {})))

    event.listen(db_session.sync_session, "before_commit", observe)
    try:
        assert await rewrap_all_families(db_session, old, new) == len(deks)
    finally:
        event.remove(db_session.sync_session, "before_commit", observe)
    assert all(len(held) <= 1 for held in held_at_commit)
    assert set().union(*held_at_commit) == set(deks)
    assert not db_session.info.get("family_crypto_locks")
    for row in await db_session.scalars(select(FamilyKey)):
        assert new.unwrap(row.wrapped_dek, aad=_family_aad(row.family_id)) == deks[row.family_id]
        with pytest.raises(InvalidTag):
            old.unwrap(row.wrapped_dek, aad=_family_aad(row.family_id))


async def test_interrupted_rewrap_resumes_and_verifies_completed_families(db_session):
    old = LocalKMS(b"1" * 32)

    class InterruptedKMS(LocalKMS):
        calls = 0

        async def wrap_async(self, dek, *, aad, owner_id=None):
            self.calls += 1
            if self.calls == 4:
                raise RuntimeError("interrupted key service")
            return await super().wrap_async(dek, aad=aad)

    new = InterruptedKMS(b"2" * 32)
    deks = await seed_keys(db_session, 8, old)
    with pytest.raises(RuntimeError, match="interrupted key service"):
        await rewrap_all_families(db_session, old, new)
    await db_session.rollback()
    completed = {}
    for row in await db_session.scalars(select(FamilyKey)):
        aad = _family_aad(row.family_id)
        readable = []
        for key in (old, new):
            try:
                readable.append(key.unwrap(row.wrapped_dek, aad=aad))
            except InvalidTag:
                pass
        assert readable == [deks[row.family_id]]  # Exactly one key, no lost DEKs.
        try:
            new.unwrap(row.wrapped_dek, aad=aad)
            completed[row.family_id] = row.wrapped_dek
        except InvalidTag:
            pass
    assert len(completed) == 3
    assert await rewrap_all_families(db_session, old, new) == 5
    assert await rewrap_all_families(db_session, old, new) == 0
    for row in await db_session.scalars(select(FamilyKey)):
        assert new.unwrap(row.wrapped_dek, aad=_family_aad(row.family_id)) == deks[row.family_id]
        if row.family_id in completed:
            assert row.wrapped_dek == completed[row.family_id]


async def test_rewrap_accepts_a_new_backend_with_a_different_envelope(db_session):
    import base64

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from app.security.kms import VaultKMS

    old = LocalKMS(b"1" * 32)
    inner = LocalKMS(b"2" * 32)

    class AsciiEnvelopeKMS(VaultKMS):
        async def wrap_async(self, dek, *, aad, owner_id=None):
            return b"vault:v1:" + base64.b64encode(inner.wrap(dek, aad=aad))

        async def unwrap_async(self, wrapped, *, aad, owner_id=None):
            # Exercise Vault's actual input framing without a network service.
            payload = self._payload("decrypt", wrapped, aad)
            if not payload["ciphertext"].startswith("vault:v1:"):
                raise InvalidTag
            return inner.unwrap(base64.b64decode(wrapped[9:]), aad=aad)

    new = AsciiEnvelopeKMS(addr="https://kms.invalid", key_name="test", token="synthetic")
    fid = uuid.uuid4()
    dek = b"D" * 32
    # A normal binary AES envelope cannot be decoded as Vault's UTF-8 frame.
    nonce = b"\xff" * 12
    wrapped = nonce + AESGCM(b"1" * 32).encrypt(nonce, dek, _family_aad(fid))
    db_session.add(FamilyKey(family_id=fid, wrapped_dek=wrapped))
    await db_session.commit()
    assert await rewrap_all_families(db_session, old, new) == 1
    assert await rewrap_all_families(db_session, old, new) == 0
    row = await db_session.scalar(select(FamilyKey))
    assert await new.unwrap_async(row.wrapped_dek, aad=_family_aad(fid)) == dek
