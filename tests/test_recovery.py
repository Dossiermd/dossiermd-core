"""Recovery-key tests (pure crypto, no database).

This mechanism underpins both account recovery and portable backup/restore, so
its round-trip and failure modes are worth pinning down.
"""

from __future__ import annotations

import uuid

import pytest
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.security import recovery
from app.security.envelope import generate_dek


def test_recovery_code_round_trip():
    fam = uuid.uuid4()
    dek = generate_dek()
    code = recovery.generate_recovery_code()

    salt, wrapped = recovery.wrap_dek(dek, code, fam)
    assert recovery.unwrap_dek(wrapped, code, salt, fam) == dek


def test_wrong_recovery_code_fails():
    fam = uuid.uuid4()
    salt, wrapped = recovery.wrap_dek(generate_dek(), recovery.generate_recovery_code(), fam)
    with pytest.raises(InvalidTag):
        recovery.unwrap_dek(wrapped, recovery.generate_recovery_code(), salt, fam)


def test_recovery_code_is_case_and_whitespace_insensitive():
    fam = uuid.uuid4()
    dek = generate_dek()
    code = recovery.generate_recovery_code()
    salt, wrapped = recovery.wrap_dek(dek, code, fam)
    # Upper-cased, padded, and double-spaced — should normalize to the same key.
    messy = "  " + "   ".join(code.upper().split()) + "  "
    assert recovery.unwrap_dek(wrapped, messy, salt, fam) == dek


def test_recovery_wrap_bound_to_family():
    dek = generate_dek()
    code = recovery.generate_recovery_code()
    salt, wrapped = recovery.wrap_dek(dek, code, uuid.uuid4())
    with pytest.raises(InvalidTag):
        recovery.unwrap_dek(wrapped, code, salt, uuid.uuid4())


def test_recovery_key_is_argon2id_at_the_published_parameters():
    """The published numbers, written out here, open a new wrap without the app's own KDF."""
    fam, dek, code = uuid.uuid4(), generate_dek(), recovery.generate_recovery_code()
    salt, wrapped = recovery.wrap_dek(dek, code, fam)
    key = hash_secret_raw(
        code.encode(),
        salt,
        time_cost=3,
        memory_cost=64 * 1024,
        parallelism=4,
        hash_len=32,
        type=Type.ID,
    )
    assert (
        AESGCM(key).decrypt(wrapped[1:13], wrapped[13:], f"recovery:family:{fam}".encode()) == dek
    )


def test_recovery_code_is_a_24_word_mnemonic():
    code = recovery.generate_recovery_code()
    words = code.split(" ")
    assert len(words) == 24  # 256 bits of entropy — matches the DEK / capability-token bar
    assert all(w.isalpha() and w.islower() for w in words)
    assert recovery.is_valid_recovery_code(code)


def test_invalid_phrase_is_rejected():
    assert not recovery.is_valid_recovery_code("not actually a real recovery phrase at all")
    assert not recovery.is_valid_recovery_code("")


def test_new_wrap_is_versioned_and_legacy_wrap_still_unwraps():
    """Crypto-agility: a new wrap carries a leading KDF-version byte; a LEGACY unversioned
    wrap (nonce||ct, KDF v1) — as written before this change and as embedded in older
    backups — must still unwrap via the dual-read fallback."""
    fam = uuid.uuid4()
    dek = generate_dek()
    code = recovery.generate_recovery_code()

    # New framing round-trips, and the leading byte is the current KDF version.
    salt, wrapped = recovery.wrap_dek(dek, code, fam)
    assert wrapped[0] == recovery._CURRENT_KDF_VERSION
    assert recovery.unwrap_dek(wrapped, code, salt, fam) == dek

    # Simulate a legacy unversioned wrap: nonce||ct with no version byte, KDF v1.
    import os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    legacy_salt = os.urandom(recovery._SALT_LEN)
    key = recovery._derive_key(code, legacy_salt, 1)
    nonce = os.urandom(recovery._NONCE_LEN)
    legacy_wrapped = nonce + AESGCM(key).encrypt(nonce, dek, recovery._aad(fam))
    assert recovery.unwrap_dek(legacy_wrapped, code, legacy_salt, fam) == dek
