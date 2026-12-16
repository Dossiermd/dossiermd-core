"""Unit tests for the encryption primitives (no database required)."""

from __future__ import annotations

import os

import pytest
from cryptography.exceptions import InvalidTag

from app.security.envelope import FamilyCipher, generate_dek
from app.security.kms import LocalKMS


def _cipher(family_id: str = "fam-1") -> FamilyCipher:
    return FamilyCipher(family_id=family_id, _dek=bytearray(generate_dek()))


def test_envelope_round_trip():
    c = _cipher()
    blob = c.encrypt_str("penicillin allergy", context=b"record:1")
    assert c.decrypt_str(blob, context=b"record:1") == "penicillin allergy"


def test_envelope_rejects_wrong_context():
    c = _cipher()
    blob = c.encrypt_str("secret", context=b"record:1")
    with pytest.raises(InvalidTag):
        c.decrypt_str(blob, context=b"record:2")


def test_envelope_nonce_is_random():
    c = _cipher()
    a = c.encrypt_str("same", context=b"x")
    b = c.encrypt_str("same", context=b"x")
    assert a != b  # GCM nonce makes ciphertext non-deterministic


def test_cipher_repr_never_reveals_the_dek():
    # The raw DEK must never render into a log line / f-string / exception frame — repr()
    # is the sneakiest leak. The field is repr-suppressed.
    dek = generate_dek()
    c = FamilyCipher(family_id="fam-1", _dek=bytearray(dek))
    text = f"{c!r} {c} {[c]} {{'k': c}}"
    assert dek.hex() not in text
    assert repr(dek) not in text
    assert "fam-1" in repr(c)  # family id is fine to show


def test_kms_wrap_unwrap_round_trip():
    kms = LocalKMS(os.urandom(32))
    dek = generate_dek()
    aad = b"family:abc"
    wrapped = kms.wrap(dek, aad=aad)
    assert wrapped != dek
    assert kms.unwrap(wrapped, aad=aad) == dek


def test_kms_unwrap_fails_for_other_family():
    kms = LocalKMS(os.urandom(32))
    wrapped = kms.wrap(generate_dek(), aad=b"family:abc")
    with pytest.raises(InvalidTag):
        kms.unwrap(wrapped, aad=b"family:xyz")


def test_local_kms_requires_256_bit_key():
    with pytest.raises(ValueError):
        LocalKMS(os.urandom(16))
