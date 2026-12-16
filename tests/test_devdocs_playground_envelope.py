"""The docs site's encryption lab reproduces the server's envelope byte for byte.

The lab (devdocs/src/components/playground/encryption/envelope.ts) wraps and encrypts in the
reader's browser with Web Crypto. Its fixed vectors live in vectors.json beside it (a vitest
keeps that file in step with envelope.ts). This module checks them with the real code:

* the real LocalKMS unwraps the lab's wrapped data keys, and, given the same nonce, wraps to the
  same bytes;
* the real FamilyCipher decrypts the lab's field blobs and, given the same nonce, encrypts to the
  same bytes; its HKDF subkey matches the lab's;
* every failure the lab shows (another family, another record, two fields of one record
  swapped, a changed byte, a version byte turned to 1) is an InvalidTag here too;
* the lab's two rotations behave as the server's do;
* the Python snippet the lab offers runs and prints the plaintext.

If this fails after a change to app/security, the lab no longer tells the truth: change
envelope.ts to match and regenerate vectors.json (UPDATE_VECTORS=1, see its "note").
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from app.security import envelope as envelope_module
from app.security import kms as kms_module
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad
from app.security.kms import LocalKMS

_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "devdocs/src/components/playground/encryption/vectors.json"
)
V = json.loads(_FIXTURE.read_text())
IN = V["inputs"]


def _b(hex_str: str) -> bytes:
    return bytes.fromhex(hex_str)


def _ctx(record_id: str, column: str = "title_ciphertext") -> bytes:
    return field_aad("record", record_id, column)


def _wrap_aad(family_id: str) -> bytes:
    return f"family:{family_id}".encode()


def _cipher(family_id: str, dek_hex: str) -> FamilyCipher:
    return FamilyCipher(family_id=family_id, _dek=bytearray(_b(dek_hex)))


def _fixed_urandom(monkeypatch: pytest.MonkeyPatch, module: object, nonce_hex: str) -> None:
    nonce = _b(nonce_hex)

    def fake(n: int) -> bytes:
        assert n == len(nonce)
        return nonce

    monkeypatch.setattr(module.os, "urandom", fake)  # type: ignore[attr-defined]


def test_local_kms_unwraps_the_labs_wrapped_keys() -> None:
    kms = LocalKMS(_b(IN["master_key"]))
    assert kms.unwrap(_b(V["wrapped_dek_a"]), aad=_wrap_aad(IN["family_a"])) == _b(IN["dek_a"])
    assert kms.unwrap(_b(V["wrapped_dek_b"]), aad=_wrap_aad(IN["family_b"])) == _b(IN["dek_b"])


def test_local_kms_wraps_to_the_same_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixed_urandom(monkeypatch, kms_module, V["nonces"]["wrapA"])
    wrapped = LocalKMS(_b(IN["master_key"])).wrap(_b(IN["dek_a"]), aad=_wrap_aad(IN["family_a"]))
    assert wrapped.hex() == V["wrapped_dek_a"]


def test_a_wrapped_key_is_bound_to_its_family() -> None:
    with pytest.raises(InvalidTag):
        LocalKMS(_b(IN["master_key"])).unwrap(_b(V["wrapped_dek_a"]), aad=_wrap_aad(IN["family_b"]))


def test_family_cipher_derives_the_same_subkey() -> None:
    cipher = _cipher(IN["family_a"], IN["dek_a"])
    aad = f"{IN['family_a']}|record:{IN['record_1']}|title_ciphertext".encode()
    assert cipher._subkey(aad).hex() == V["subkey_a_record_1"]


def test_family_cipher_decrypts_the_labs_blobs() -> None:
    cipher = _cipher(IN["family_a"], IN["dek_a"])
    assert cipher.decrypt_str(_b(V["title_blob"]), context=_ctx(IN["record_1"])) == IN["title"]
    body_ctx = _ctx(IN["record_1"], "body_ciphertext")
    assert cipher.decrypt_str(_b(V["body_blob"]), context=body_ctx) == IN["body"]


def test_family_cipher_encrypts_to_the_same_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert envelope_module.ENVELOPE_VERSION == 2
    _fixed_urandom(monkeypatch, envelope_module, V["nonces"]["title"])
    blob = _cipher(IN["family_a"], IN["dek_a"]).encrypt_str(
        IN["title"], context=_ctx(IN["record_1"])
    )
    assert blob.hex() == V["title_blob"]


@pytest.mark.parametrize(
    ("family_id", "dek", "record_id", "blob"),
    [
        ("family_b", "dek_b", "record_1", "title_blob"),  # moved to another family
        ("family_a", "dek_b", "record_1", "title_blob"),  # another family's key alone
        ("family_b", "dek_a", "record_1", "title_blob"),  # another family's context alone
        ("family_a", "dek_a", "record_2", "title_blob"),  # moved to another record
        ("family_a", "dek_a", "record_1", "flipped_title_blob"),  # one ciphertext byte changed
        ("family_a", "dek_a", "record_1", "version_1_title_blob"),  # version byte 2 -> 1
    ],
)
def test_what_the_lab_shows_failing_fails_here(
    family_id: str, dek: str, record_id: str, blob: str
) -> None:
    with pytest.raises(InvalidTag):
        _cipher(IN[family_id], IN[dek]).decrypt(
            _b(V[blob]), context=_ctx(IN[record_id]), expected=True
        )


def test_two_fields_of_one_record_do_not_share_a_context() -> None:
    # The lab's "swap two fields" experiment: the context names the column (ADR-0067), so the
    # notes blob read as the title fails, and the title blob read as the notes fails.
    cipher = _cipher(IN["family_a"], IN["dek_a"])
    with pytest.raises(InvalidTag):
        cipher.decrypt(_b(V["body_blob"]), context=_ctx(IN["record_1"]), expected=True)
    with pytest.raises(InvalidTag):
        cipher.decrypt(
            _b(V["title_blob"]), context=_ctx(IN["record_1"], "body_ciphertext"), expected=True
        )


def test_master_key_rotation_rewraps_and_leaves_the_field_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    new = LocalKMS(_b(IN["new_master_key"]))
    old = LocalKMS(_b(IN["master_key"]))
    aad = _wrap_aad(IN["family_a"])
    assert new.unwrap(_b(V["rewrapped_dek_a"]), aad=aad) == _b(IN["dek_a"])
    with pytest.raises(InvalidTag):
        old.unwrap(_b(V["rewrapped_dek_a"]), aad=aad)
    # The same field blob still decrypts with the unchanged DEK.
    cipher = FamilyCipher(
        family_id=IN["family_a"], _dek=bytearray(new.unwrap(_b(V["rewrapped_dek_a"]), aad=aad))
    )
    assert cipher.decrypt_str(_b(V["title_blob"]), context=_ctx(IN["record_1"])) == IN["title"]
    _fixed_urandom(monkeypatch, kms_module, V["nonces"]["rewrapB"])
    assert new.wrap(_b(IN["dek_b"]), aad=_wrap_aad(IN["family_b"])).hex() == V["rewrapped_dek_b"]


def test_dek_rotation_reencrypts(monkeypatch: pytest.MonkeyPatch) -> None:
    kms = LocalKMS(_b(IN["master_key"]))
    aad = _wrap_aad(IN["family_a"])
    assert kms.unwrap(_b(V["rotated_wrapped_dek_a"]), aad=aad) == _b(IN["new_dek_a"])
    new_cipher = _cipher(IN["family_a"], IN["new_dek_a"])
    ctx = _ctx(IN["record_1"])
    assert new_cipher.decrypt_str(_b(V["rotated_title_blob"]), context=ctx) == IN["title"]
    with pytest.raises(InvalidTag):
        new_cipher.decrypt(_b(V["title_blob"]), context=ctx, expected=True)
    _fixed_urandom(monkeypatch, envelope_module, V["nonces"]["rotTitle"])
    assert new_cipher.encrypt_str(IN["title"], context=ctx).hex() == V["rotated_title_blob"]


def test_the_labs_python_check_runs() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(V["python_check"], "python_check", "exec"), {})  # noqa: S102
    assert out.getvalue() == IN["title"] + "\n"


def test_urandom_is_restored() -> None:
    # The monkeypatches above are scoped to their tests.
    assert len({os.urandom(12) for _ in range(3)}) == 3
