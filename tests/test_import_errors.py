"""A failed catalog import shows the operator console a closed message, never the raw error.

``last_error`` is readable by the support role: an exception's text can carry a resolved
internal address or a pre-signed URL's query token.
"""

from __future__ import annotations

import zipfile

import httpx
import pytest

from app.services import import_errors
from app.services.import_errors import import_error_message

_SIGNED = "https://bucket.example/dump.zip?X-Amz-Signature=SECRETSIG&X-Amz-Credential=AKIA"


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", _SIGNED)
    return httpx.HTTPStatusError(
        f"Client error for url {_SIGNED}", request=request, response=httpx.Response(code)
    )


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_status_error(403), "The download failed: the server answered HTTP 403."),
        (httpx.ConnectTimeout(f"timed out {_SIGNED}"), import_errors.TIMED_OUT),
        (httpx.ConnectError(f"refused {_SIGNED}"), import_errors.UNREACHABLE),
        (
            ValueError("import URL resolves to a non-public address (10.0.0.7) — blocked"),
            import_errors.REFUSED_ADDRESS,
        ),
        (ValueError("cannot resolve import host: db.internal"), import_errors.REFUSED_ADDRESS),
        (zipfile.BadZipFile("File is not a zip file"), import_errors.UNREADABLE),
        (OSError(f"{_SIGNED}: Not a gzipped file"), import_errors.UNREADABLE),
        (RuntimeError(f"boom at {_SIGNED}"), import_errors.FAILED),
        (
            ValueError("no .txt data file found inside the zip"),
            "no .txt data file found inside the zip",
        ),
    ],
)
def test_the_message_is_closed(exc, expected):
    message = import_error_message(exc)
    assert message == expected
    for secret in ("SECRETSIG", "AKIA", "10.0.0.7", "db.internal", "bucket.example"):
        assert secret not in message
