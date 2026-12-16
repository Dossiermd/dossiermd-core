"""Recovery KDF preparation never needs a live DEK or database transaction."""

import contextlib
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


@pytest.mark.parametrize("code", ["55P03", "40001"])
async def test_rotation_maps_only_lock_timeout_to_its_busy_failure(monkeypatch, code):
    from sqlalchemy.exc import OperationalError

    from app.security import rotation
    from app.security.principal import Principal

    family_id = uuid.uuid4()
    prepared = await recovery.prepare_recovery_wrap(family_id)
    error = type("SyntheticDatabaseError", (Exception,), {"sqlstate": code})("synthetic")

    async def acquire(*args, **kwargs):
        raise OperationalError("synthetic lock", {}, error)

    monkeypatch.setattr(rotation, "acquire_family_crypto_lock", acquire)
    with pytest.raises(RuntimeError if code == "55P03" else OperationalError) as refused:
        await rotation.rotate_family_dek(
            _PreflightSession(None), family_id, Principal.worker("test"), prepared=prepared
        )
    if code == "55P03":
        assert "busy" in str(refused.value)
    assert prepared._closed and not any(prepared.derived_key)


class _PreflightSession:
    """Only what the rotation's custody preflight reads before it takes the family lock."""

    def __init__(self, custody_mode):
        self.custody_mode = custody_mode
        self.no_autoflush = contextlib.nullcontext()

    def in_transaction(self):
        return True

    async def scalar(self, _statement):
        return self.custody_mode


@pytest.mark.parametrize("outcome", ["client-key family", "preflight read fails"])
async def test_rotation_erases_prepared_material_when_the_preflight_refuses(outcome):
    """The custody preflight runs before the scope that owns the prepared phrase and key. A
    client-key family (refused) or a failed read must still erase them."""
    from app.security import rotation
    from app.security.boundary import CUSTODY_TNO_V3
    from app.security.principal import Principal

    family_id = uuid.uuid4()
    prepared = await recovery.prepare_recovery_wrap(family_id)
    session = _PreflightSession(CUSTODY_TNO_V3)
    if outcome == "preflight read fails":

        async def broken(_statement):
            raise ConnectionError("synthetic database failure")

        session.scalar = broken
    with pytest.raises(RuntimeError if outcome == "client-key family" else ConnectionError):
        await rotation.rotate_family_dek(
            session, family_id, Principal.worker("test"), prepared=prepared
        )
    assert prepared._closed and not any(prepared.derived_key)
