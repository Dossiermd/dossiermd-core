"""The docs site's encryption lab reproduces the server's field envelope byte for byte.

The lab (devdocs/src/components/playground/encryption/envelope.ts) encrypts in the reader's
browser with Web Crypto. Its fixed vectors live in vectors.json beside it (a vitest keeps that
file in step with envelope.ts). This module checks them with the real FamilyCipher:

* it decrypts the lab's blobs, standard and private, and, given the same nonce, encrypts to the
  same bytes;
* every failure the lab shows (another family, another record, two fields of one record swapped,
  a changed byte, another key slot, key epoch or version) is an InvalidTag here too;
* the lab's key change behaves as the server's does;
* the Python snippet the lab offers runs and prints the plaintext.

If this fails after a change to app/security, the lab no longer tells the truth: change
envelope.ts to match and regenerate vectors.json (UPDATE_VECTORS=1, see its "note").
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag

from app.security import envelope as envelope_module
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad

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


def _cipher(family_id: str, keys: dict[str, Any]) -> FamilyCipher:
    return FamilyCipher(
        family_id=family_id,
        _dek=bytearray(_b(keys["standard"])),
        _dk_private=bytearray(_b(keys["private"])),
        key_epoch=keys["epoch"],
        strict_versioned=True,
    )


def _fixed_urandom(monkeypatch: pytest.MonkeyPatch, nonce_hex: str) -> None:
    nonce = _b(nonce_hex)

    def fake(n: int) -> bytes:
        assert n == len(nonce)
        return nonce

    monkeypatch.setattr(envelope_module.os, "urandom", fake)


@pytest.mark.parametrize(
    ("blob", "column", "text"),
    [
        ("title_blob", "title_ciphertext", "title"),
        ("private_title_blob", "title_ciphertext", "title"),
        ("body_blob", "body_ciphertext", "body"),
    ],
)
def test_family_cipher_decrypts_the_labs_blobs(blob: str, column: str, text: str) -> None:
    cipher = _cipher(IN["family_a"], IN["keys_a"])
    assert cipher.decrypt_str(_b(V[blob]), context=_ctx(IN["record_1"], column)) == IN[text]


@pytest.mark.parametrize(
    ("private", "nonce", "blob"),
    [(False, "title", "title_blob"), (True, "privateTitle", "private_title_blob")],
)
def test_family_cipher_encrypts_to_the_same_bytes(
    private: bool, nonce: str, blob: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixed_urandom(monkeypatch, V["nonces"][nonce])
    sealed = _cipher(IN["family_a"], IN["keys_a"]).encrypt_str(
        IN["title"], context=_ctx(IN["record_1"]), private=private
    )
    assert sealed.hex() == V[blob]


@pytest.mark.parametrize(
    ("family_id", "keys", "record_id", "blob"),
    [
        ("family_b", "keys_b", "record_1", "title_blob"),  # moved to another family
        ("family_a", "keys_b", "record_1", "title_blob"),  # another family's keys alone
        ("family_b", "keys_a", "record_1", "title_blob"),  # another family's context alone
        ("family_a", "keys_a", "record_2", "title_blob"),  # moved to another record
        ("family_a", "keys_a", "record_1", "flipped_title_blob"),  # one ciphertext byte changed
        ("family_a", "keys_a", "record_1", "relabelled_slot_blob"),  # standard -> private
        ("family_a", "keys_a", "record_1", "relabelled_epoch_blob"),  # epoch 1 -> 2
        ("family_a", "keys_a", "record_1", "version_1_title_blob"),  # version 0x21 -> 1
        ("family_a", "keys_a", "record_1", "version_2_title_blob"),  # version 0x21 -> 2
    ],
)
def test_what_the_lab_shows_failing_fails_here(
    family_id: str, keys: str, record_id: str, blob: str
) -> None:
    with pytest.raises(InvalidTag):
        _cipher(IN[family_id], IN[keys]).decrypt(
            _b(V[blob]), context=_ctx(IN[record_id]), expected=True
        )


def test_two_fields_of_one_record_do_not_share_a_context() -> None:
    # The lab's "swap two fields" experiment: the context names the column (ADR-0067), so the
    # notes blob read as the title fails, and the title blob read as the notes fails.
    cipher = _cipher(IN["family_a"], IN["keys_a"])
    with pytest.raises(InvalidTag):
        cipher.decrypt(_b(V["body_blob"]), context=_ctx(IN["record_1"]), expected=True)
    with pytest.raises(InvalidTag):
        cipher.decrypt(
            _b(V["title_blob"]), context=_ctx(IN["record_1"], "body_ciphertext"), expected=True
        )


def test_a_key_change_reencrypts(monkeypatch: pytest.MonkeyPatch) -> None:
    changed = _cipher(IN["family_a"], IN["new_keys_a"])
    ctx = _ctx(IN["record_1"])
    assert changed.decrypt_str(_b(V["changed_title_blob"]), context=ctx) == IN["title"]
    with pytest.raises(InvalidTag):
        changed.decrypt(_b(V["title_blob"]), context=ctx, expected=True)
    _fixed_urandom(monkeypatch, V["nonces"]["changedTitle"])
    assert changed.encrypt_str(IN["title"], context=ctx).hex() == V["changed_title_blob"]


def test_the_labs_python_check_runs() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(V["python_check"], "python_check", "exec"), {})  # noqa: S102
    assert out.getvalue() == IN["title"] + "\n"
