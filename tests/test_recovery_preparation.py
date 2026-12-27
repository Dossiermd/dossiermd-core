"""Recovery KDF preparation never needs a live key or database transaction."""

import os
import uuid

import pytest

from app.security import recovery
from app.security.opaque import unwrap_recovery_v4

pytestmark = pytest.mark.security_foundation


async def test_prepared_recovery_round_trip_without_locked_kdf(monkeypatch):
    family_id, keys = uuid.uuid4(), os.urandom(128)
    prepared = await recovery.prepare_recovery_wrap(family_id)
    phrase = prepared.phrase

    def forbidden(*args, **kwargs):
        pytest.fail("AES apply phase called Argon2")

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "derive_recovery_key", forbidden)
        _salt, wrapped = prepared.seal(keys)
    assert unwrap_recovery_v4(family_id, phrase, wrapped) == keys
    prepared.close()
    prepared.close()
    assert not any(prepared.derived_key) and prepared.phrase == ""
    with pytest.raises(RuntimeError):
        prepared.seal(keys)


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
