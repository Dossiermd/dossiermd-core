"""Remove a document's own password on upload.

Hospitals and clinics frequently send **password-protected PDFs** (and sometimes
Office docs). Rather than make the user re-enter that password every time they
view the file, we decrypt it once at upload and store the plaintext — which is
then encrypted at rest under the family DEK like any other document. The
*document* password is used transiently here and is **never stored**.

This is consistent with the server's existing trust model: it already handles the
decrypted content (encrypts it under the DEK, can index it). Detection is by file
content (magic bytes), not extension, so a mislabelled file is still handled.
"""

from __future__ import annotations

import io
from collections.abc import Buffer

from parser_runner.contract import ParserCode, ParserFailure

_PDF_MAGIC = b"%PDF"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # encrypted Office / legacy .doc/.xls


class WrongPassword(Exception):
    """The supplied password did not decrypt the file."""


class DecryptionUnsupported(Exception):
    """The file is protected in a way we can't currently remove."""


def detect_protected_kind(data: bytes) -> str | None:
    """Return ``'pdf'``/``'office'`` if a (non-zip) file needs a password, else None."""
    if data[:4] == _PDF_MAGIC:
        return "pdf" if _pdf_encrypted(data) else None
    if data[:8] == _OLE_MAGIC:
        return "office" if _office_encrypted(data) else None
    return None


class _BudgetedSink(io.BytesIO):
    """Charge decoder writes before retaining plaintext in memory."""

    def __init__(self, max_output_bytes: int):
        super().__init__()
        self.maximum = max_output_bytes
        self.used_bytes = 0

    def write(self, data: Buffer, /) -> int:
        size = memoryview(data).nbytes
        self.used_bytes += size
        if self.used_bytes > self.maximum or self.tell() + size > self.maximum:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        return super().write(data)


def decrypt_file(data: bytes, password: str, kind: str, *, max_output_bytes: int) -> bytes:
    if kind == "pdf":
        return _decrypt_pdf(data, password, max_output_bytes=max_output_bytes)
    if kind == "office":
        return _decrypt_office(data, password, max_output_bytes=max_output_bytes)
    raise DecryptionUnsupported(f"cannot decrypt {kind!r}")


def _pdf_encrypted(data: bytes) -> bool:
    import pikepdf

    try:
        with pikepdf.open(io.BytesIO(data)):
            return False  # opened without a password (not encrypted, or empty user pw)
    except pikepdf.PasswordError:
        return True
    except Exception:
        return False  # not a parseable PDF — let normal handling deal with it


def _decrypt_pdf(data: bytes, password: str, *, max_output_bytes: int) -> bytes:
    import pikepdf

    try:
        with pikepdf.open(io.BytesIO(data), password=password) as pdf:
            out = _BudgetedSink(max_output_bytes)
            pdf.save(out)  # saved without encryption
            return out.getvalue()
    except pikepdf.PasswordError as exc:
        raise WrongPassword() from exc


def _office_encrypted(data: bytes) -> bool:
    import msoffcrypto

    try:
        return msoffcrypto.OfficeFile(io.BytesIO(data)).is_encrypted()
    except Exception:
        return False


def _decrypt_office(data: bytes, password: str, *, max_output_bytes: int) -> bytes:
    import msoffcrypto

    office = msoffcrypto.OfficeFile(io.BytesIO(data))
    out = _BudgetedSink(max_output_bytes)
    try:
        office.load_key(password=password)
        office.decrypt(out)
    except ParserFailure:
        raise
    except Exception as exc:  # msoffcrypto raises on a bad key
        raise WrongPassword() from exc
    return out.getvalue()
