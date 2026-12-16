"""What a failed catalog import shows in the operator console.

The status row's ``last_error`` is read by every operator role, ``support`` included, so it
holds only a closed set of messages: never the raw exception, which can carry a resolved
internal address or a pre-signed download URL with its query token.
"""

from __future__ import annotations

import json
import zipfile

import httpx

#: The importers' own refusals, which name nothing but the file's shape.
_OWN_MESSAGES = frozenset(
    {
        "a URL is required here; local file paths are only allowed via the CLI",
        "USDA over URL must be the release .zip or a .jsonl/.jsonl.gz file.",
        "no .json data file found inside the USDA zip",
        "no .txt data file found inside the zip",
        "no .json/.jsonl data file found inside the zip",
        "only http:// or https:// URLs may be imported",
        "import URL has no host",
    }
)
UNREADABLE = "The file could not be read."
REFUSED_ADDRESS = "That address cannot be imported from: it is not public or did not resolve."
UNREACHABLE = "The source could not be reached."
TIMED_OUT = "The download timed out."
FAILED = "The import failed. The worker log has the details."


def import_error_message(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"The download failed: the server answered HTTP {exc.response.status_code}."
    if isinstance(exc, httpx.TimeoutException):
        return TIMED_OUT
    if isinstance(exc, httpx.HTTPError):
        return UNREACHABLE
    if isinstance(
        exc, (zipfile.BadZipFile, EOFError, OSError, UnicodeDecodeError, json.JSONDecodeError)
    ):
        return UNREADABLE
    if isinstance(exc, ValueError):
        message = str(exc)
        if message in _OWN_MESSAGES:
            return message
        if message.startswith(("import URL resolves", "cannot resolve import host")):
            return REFUSED_ADDRESS
    return FAILED
