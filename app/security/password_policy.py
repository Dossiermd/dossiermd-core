"""Local policy for new patient credentials, independent of Argon2 authentication."""

from __future__ import annotations

import hashlib
import json
import re
import string
import unicodedata
from functools import cache
from pathlib import Path
from typing import Literal

PASSWORD_POLICY_VERSION = 1
PasswordPolicyCode = Literal["password_too_common", "password_contains_context", "password_length"]


class PasswordPolicyError(ValueError):
    def __init__(self, code: PasswordPolicyCode) -> None:
        self.code = code
        super().__init__(code)


def load_password_corpus(data_dir: Path) -> frozenset[bytes]:
    """Strictly verify packaged bytes before accepting any entries, in every environment."""
    try:
        manifest = json.loads((data_dir / "common_passwords.manifest.json").read_bytes())
        asset = (data_dir / "common_passwords.sha256").read_bytes()
        license_bytes = (data_dir / "common_passwords.LICENSE").read_bytes()
        if (
            manifest["schema_version"] != 1
            or manifest["password_policy_version"] != PASSWORD_POLICY_VERSION
            or manifest["output_sha256"] != hashlib.sha256(asset).hexdigest()
            or manifest["license_sha256"] != hashlib.sha256(license_bytes).hexdigest()
            or manifest["output_bytes"] != len(asset)
        ):
            raise ValueError
        rows = asset.splitlines(keepends=True)
        if not rows or len(rows) != manifest["entry_count"]:
            raise ValueError
        previous = b""
        digests = set()
        for row in rows:
            if re.fullmatch(rb"[0-9a-f]{64}\n", row) is None or row <= previous:
                raise ValueError
            digests.add(bytes.fromhex(row[:-1].decode("ascii")))
            previous = row
        return frozenset(digests)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("password corpus unavailable or corrupt") from None


@cache
def common_password_hashes() -> frozenset[bytes]:
    return load_password_corpus(Path(__file__).with_name("data"))


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def _context_words(email: str, display_name: str) -> set[str]:
    words = {"dossier", "dossiermd"}
    for value in (email.split("@", 1)[0], display_name):
        run = ""
        for char in _normalize(value) + " ":
            if unicodedata.category(char)[0] in "LN":
                run += char
            else:
                if len(run) >= 4:
                    words.add(run)
                run = ""
    return words


def _context_only(candidate: str, words: set[str]) -> bool:
    # Index-based reachability allows overlapping words and numeric context tokens.
    reachable: list[set[bool]] = [set() for _ in range(len(candidate) + 1)]
    reachable[0].add(False)
    for index, char in enumerate(candidate):
        if not reachable[index]:
            continue
        if (
            char.isdigit()
            or char.isspace()
            or char in string.punctuation
            or unicodedata.category(char)[0] == "P"
        ):
            reachable[index + 1].update(reachable[index])
        for word in words:
            if candidate.startswith(word, index):
                reachable[index + len(word)].add(True)
    return True in reachable[-1]


def validate_new_password(candidate: str, *, email: str, display_name: str) -> None:
    try:
        length_ok = 12 <= len(candidate) <= 256 and len(candidate.encode("utf-8")) <= 1024
    except UnicodeEncodeError:
        length_ok = False
    if not length_ok:
        raise PasswordPolicyError("password_length")
    normalized = _normalize(candidate)
    hashes = common_password_hashes()
    if any(
        hashlib.sha256(variant.encode("utf-8")).digest() in hashes
        for variant in (normalized, normalized.strip())
    ):
        raise PasswordPolicyError("password_too_common")
    if _context_only(normalized, _context_words(email, display_name)):
        raise PasswordPolicyError("password_contains_context")
