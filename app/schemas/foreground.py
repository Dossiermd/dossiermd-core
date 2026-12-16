"""Declared refusals for foreground document preparation.

A preview reads stored extraction only. When there is none, it refuses with a typed 409
rather than starting OCR in the request; the client offers an explicit "Prepare this
document" action, which queues one durable, version-deduplicated parse.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

EXTRACTION_NOT_READY_CODE: Literal["extraction_not_ready"] = "extraction_not_ready"
EXTRACTION_NOT_READY_MESSAGE = "Text is not ready. Prepare this document to extract readings."


class ExtractionNotReadyDetail(BaseModel):
    code: Literal["extraction_not_ready"]
    message: str


class ExtractionNotReadyOut(BaseModel):
    detail: ExtractionNotReadyDetail


#: The bounded foreground admission refusals a client turns into a retry deadline.
ForegroundCode = Literal[
    "kdf_busy",
    "zip_busy",
    "parser_busy",
    "parser_unavailable",
    "security_store_unavailable",
    "kms_busy",
]

#: The key service refused for want of budget. Retryable, never a session end.
KMS_BUSY_CODE: Literal["kms_busy"] = "kms_busy"
KMS_BUSY_MESSAGE = "This is busy."


def kms_busy_headers(retry_after_seconds: int) -> dict[str, str]:
    return {"Retry-After": str(retry_after_seconds), "Cache-Control": "no-store"}


class ForegroundErrorDetail(BaseModel):
    code: ForegroundCode
    message: str


class ForegroundErrorOut(BaseModel):
    detail: ForegroundErrorDetail


#: Declared on every route whose request runs admitted KDF work (password mints, schedule
#: passwords, archive passphrases). The wait always comes from ``Retry-After``.
FOREGROUND_KDF_RESPONSES: dict[int | str, dict[str, Any]] = {
    503: {
        "model": ForegroundErrorOut,
        "description": (
            "The shared security-check lane is busy (kdf_busy) or its store is unavailable "
            "(security_store_unavailable); retry after Retry-After. Nothing was created."
        ),
    }
}


#: Declared on every route that builds a ZIP (backup, archive, document collections).
FOREGROUND_ZIP_RESPONSES: dict[int | str, dict[str, Any]] = {
    503: {
        "model": ForegroundErrorOut,
        "description": (
            "This family or this server is already building files (zip_busy), or the build "
            "lease store is unavailable (security_store_unavailable); retry after Retry-After. "
            "Nothing was built."
        ),
    }
}

#: The archive download: an optional passphrase derive (KDF) and then the ZIP build.
FOREGROUND_ARCHIVE_RESPONSES: dict[int | str, dict[str, Any]] = {
    503: {
        "model": ForegroundErrorOut,
        "description": (
            "The security-check lane is busy (kdf_busy), a ZIP build is busy (zip_busy), or "
            "an admission store is unavailable (security_store_unavailable); retry after "
            "Retry-After. Nothing was built."
        ),
    }
}
