"""Recovery KDF preparation never needs a live DEK or database transaction."""

import os
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.security import recovery
from app.security.envelope import generate_dek

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("legacy", [False, True])
async def test_prepared_recovery_round_trip_without_locked_kdf(monkeypatch, legacy):
    family_id, dek = uuid.uuid4(), generate_dek()
    prepared = await recovery.prepare_recovery_wrap(family_id)
    phrase = prepared.phrase
    salt, wrapped = recovery.wrap_dek_prepared(dek, prepared)
    if legacy:
        # A legacy nonce beginning with a known version must take the auth fallback.
        nonce = b"\x01" + os.urandom(11)
        wrapped = nonce + AESGCM(prepared.derived_key).encrypt(
            nonce, dek, f"recovery:family:{family_id}".encode()
        )
    unwrapping = await recovery.prepare_recovery_unwrap(family_id, phrase, salt, wrapped)

    def forbidden(*args, **kwargs):
        pytest.fail("AES apply phase called Argon2")

    monkeypatch.setattr(recovery, "_derive_key", forbidden)
    assert recovery.unwrap_dek_prepared(unwrapping) == dek
    assert recovery.wrap_dek_prepared(dek, prepared)[0] == salt
    prepared.close()
    prepared.close()
    unwrapping.close()
    assert not any(prepared.derived_key)
    assert all(not any(key) for key in unwrapping.derived_keys.values())
    with pytest.raises(RuntimeError):
        recovery.wrap_dek_prepared(dek, prepared)
    with pytest.raises(RuntimeError):
        recovery.unwrap_dek_prepared(unwrapping)


async def test_prepared_wrong_phrase_cannot_unwrap():
    family_id = uuid.uuid4()
    with await recovery.prepare_recovery_wrap(family_id) as prepared:
        salt, wrapped = recovery.wrap_dek_prepared(generate_dek(), prepared)
    with await recovery.prepare_recovery_unwrap(
        family_id, recovery.generate_recovery_code(), salt, wrapped
    ) as prepared:
        with pytest.raises(InvalidTag):
            recovery.unwrap_dek_prepared(prepared)


async def test_admission_failure_after_derivation_zeroes_the_discarded_material(monkeypatch):
    produced = []
    real_run = recovery.run_kdf

    async def fail_after_work(operation, **kwargs):
        material = await real_run(operation, **kwargs)
        produced.append(material)
        raise ConnectionError("synthetic admission lease loss")

    monkeypatch.setattr(recovery, "run_kdf", fail_after_work)
    with pytest.raises(ConnectionError):
        await recovery.prepare_recovery_wrap(uuid.uuid4())
    assert produced[0]._closed
    assert not any(produced[0].derived_key)


async def test_reconstruction_lock_failure_zeroes_prepared_unwrap(monkeypatch):
    from app.security import boundary

    family_id = uuid.uuid4()
    with await recovery.prepare_recovery_wrap(family_id) as wrap:
        salt, wrapped = recovery.wrap_dek_prepared(generate_dek(), wrap)
        prepared = await recovery.prepare_recovery_unwrap(family_id, wrap.phrase, salt, wrapped)

    async def unavailable(*args, **kwargs):
        raise TimeoutError("synthetic lock timeout")

    monkeypatch.setattr(boundary, "acquire_family_crypto_lock", unavailable)
    with pytest.raises(TimeoutError):
        await boundary.rewrap_from_recovery(
            None,
            family_id,
            "",
            wrapped_recovery_dek=wrapped,
            recovery_salt=salt,
            prepared=prepared,
        )
    assert prepared._closed
    assert all(not any(key) for key in prepared.derived_keys.values())
