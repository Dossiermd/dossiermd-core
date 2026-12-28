"""Recovery-phrase tests (pure crypto, no database).

The phrase underpins both account recovery and portable backup/restore, so its round-trip and
failure modes are worth pinning down.
"""

from __future__ import annotations

import os
import uuid

import pytest
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.security import recovery
from app.security.opaque import unwrap_recovery_v4, wrap_recovery_v4


def test_recovery_code_round_trip():
    fam, keys, code = uuid.uuid4(), os.urandom(128), recovery.generate_recovery_code()
    _salt, wrapped = wrap_recovery_v4(fam, code, keys)
    assert unwrap_recovery_v4(fam, code, wrapped) == keys


def test_wrong_recovery_code_fails():
    fam = uuid.uuid4()
    _salt, wrapped = wrap_recovery_v4(fam, recovery.generate_recovery_code(), os.urandom(128))
    with pytest.raises(InvalidTag):
        unwrap_recovery_v4(fam, recovery.generate_recovery_code(), wrapped)


def test_recovery_code_is_case_and_whitespace_insensitive():
    fam, keys, code = uuid.uuid4(), os.urandom(128), recovery.generate_recovery_code()
    _salt, wrapped = wrap_recovery_v4(fam, code, keys)
    # Upper-cased, padded, and double-spaced: should normalize to the same key.
    messy = "  " + "   ".join(code.upper().split()) + "  "
    assert unwrap_recovery_v4(fam, messy, wrapped) == keys


def test_recovery_wrap_bound_to_family():
    code = recovery.generate_recovery_code()
    _salt, wrapped = wrap_recovery_v4(uuid.uuid4(), code, os.urandom(128))
    with pytest.raises(InvalidTag):
        unwrap_recovery_v4(uuid.uuid4(), code, wrapped)


async def test_recovery_key_is_argon2id_at_the_published_parameters():
    """The published numbers, written out here, open a new wrap without the app's own KDF."""
    fam, keys = uuid.uuid4(), os.urandom(128)
    with await recovery.prepare_recovery_wrap(fam) as prepared:
        code = prepared.phrase
        salt, wrapped = prepared.seal(keys)
    key = hash_secret_raw(
        code.encode(),
        salt,
        time_cost=2,
        memory_cost=19 * 1024,
        parallelism=1,
        hash_len=32,
        type=Type.ID,
    )
    assert wrapped[:17] == b"\x04" + salt
    aad = f"dm-recovery-v4:{fam}".encode()
    assert AESGCM(key).decrypt(wrapped[17:29], wrapped[29:], aad) == keys


def test_recovery_code_is_a_24_word_mnemonic():
    words = recovery.generate_recovery_code().split(" ")
    assert len(words) == 24  # 256 bits of entropy, the same bar as a family key
    assert all(w.isalpha() and w.islower() for w in words)
