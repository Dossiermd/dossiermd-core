#!/usr/bin/env python3
# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""DossierMD MCP bridge: stdio on one side, the DossierMD MCP endpoint on the other.

Some MCP clients (Claude Desktop's config file) only start local "stdio" servers. This script
is one: the client writes one JSON-RPC message per line to its stdin, the script POSTs each line
to ``DOSSIERMD_MCP_URL`` with ``Authorization: Bearer $DOSSIERMD_MCP_TOKEN``, and writes the
answer to stdout as one line. A notification (no ``id``) gets no answer. Diagnostics go to
stderr and never contain the token.

It holds no keys and opens no database: it only relays to the HTTP endpoint, which does all
the checking. It holds exactly one credential, so it talks to one server: the patient connector
(``…/api/v1/mcp`` with a ``dmc_`` token).

Python 3.9 or later, standard library only. Setup: integrations/mcp/README.md.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import sys
import urllib.error
import urllib.request
from typing import IO, Any
from urllib.parse import urlsplit

URL_ENV = "DOSSIERMD_MCP_URL"
TOKEN_ENV = "DOSSIERMD_MCP_TOKEN"  # noqa: S105 - the variable's name, not a secret

# A prompt render or a wide read can take a while; past this the request fails for that id.
TIMEOUT_SECONDS = 120.0
# The server's answers are bounded well below this; anything larger is refused, not buffered.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

# JSON-RPC's implementation-defined server-error range, for errors the bridge itself reports.
BRIDGE_ERROR = -32000

USER_AGENT = "dossiermd-mcp-bridge/1.0"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib would resend the Authorization header to the new host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> str | None:
    """Why ``url`` is refused, or None. https anywhere; plain http only to this computer."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return "is not a valid URL"
    if not host:
        return "has no host"
    if parts.username is not None or parts.password is not None:
        return "must not contain a user name or password; the token goes in DOSSIERMD_MCP_TOKEN"
    if parts.scheme == "https":
        return None
    if parts.scheme == "http" and _is_loopback(host):
        return None
    return "must start with https:// (plain http is allowed only for localhost)"


def check_token(token: str) -> str | None:
    """Why ``token`` is refused, or None. Never echoes the token."""
    if not token:
        return "is empty"
    if any(ord(c) < 0x21 or ord(c) > 0x7E for c in token):
        return "contains spaces or characters a token never has"
    return None


def _say(stderr: IO[str], message: str) -> None:
    stderr.write(f"dossiermd-mcp-bridge: {message}\n")
    stderr.flush()


def _error(rid: Any, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": BRIDGE_ERROR, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": error}


def _retry_after(value: str | None) -> int | None:
    if value is not None and value.strip().isdigit():
        return int(value.strip())
    return None


def _read_bounded(response: Any) -> bytes | None:
    """The body, or None when it is larger than ``MAX_RESPONSE_BYTES``."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk: bytes = response.read(65536)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            return None
        chunks.append(chunk)


def _json_rpc_error_body(body: bytes | None, rid: Any) -> dict[str, Any] | None:
    """The server's own JSON-RPC error in ``body``, with the request's id when it sent none."""
    if not body:
        return None
    try:
        doc = json.loads(body)
    except ValueError:
        return None
    if not isinstance(doc, dict) or doc.get("jsonrpc") != "2.0":
        return None
    error = doc.get("error")
    if not isinstance(error, dict) or not isinstance(error.get("code"), int):
        return None
    if doc.get("id") is None:
        doc["id"] = rid  # e.g. a 413 or 400 the server answered before it read the id
    return doc


class Bridge:
    def __init__(self, url: str, token: str, stdout: IO[str], stderr: IO[str]) -> None:
        self._url = url
        self._token = token
        self._stdout = stdout
        self._stderr = stderr
        self._protocol_version: str | None = None

    def _write(self, doc: dict[str, Any]) -> None:
        self._stdout.write(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._stdout.flush()

    def _post(self, line: bytes) -> tuple[int, dict[str, str], bytes | None]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": USER_AGENT,
        }
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        request = urllib.request.Request(self._url, data=line, headers=headers, method="POST")  # noqa: S310 - scheme checked by check_url at start
        try:
            with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
                return response.status, dict(response.headers.items()), _read_bounded(response)
        except urllib.error.HTTPError as exc:
            try:
                body = _read_bounded(exc) if exc.fp is not None else b""
            finally:
                exc.close()
            return exc.code, dict((exc.headers or {}).items()), body

    def handle(self, line: bytes) -> None:
        """Relay one line; answer the client for a request, never for a notification."""
        rid: Any = None
        method: Any = None
        expects_answer = True  # a line that does not parse gets the server's parse error
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if isinstance(message, dict):
            method = message.get("method")
            rid = message.get("id")
            # A notification (no id), or a response the client sends back: nothing to answer.
            expects_answer = "id" in message and isinstance(method, str)

        try:
            status, headers, body = self._post(line)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", None) or type(exc).__name__
            _say(self._stderr, f"could not reach DossierMD ({reason})")
            if expects_answer:
                self._write(_error(rid, "Could not reach DossierMD. Check the connection."))
            return

        lowered = {k.lower(): v for k, v in headers.items()}
        if body is None:
            _say(self._stderr, f"DossierMD's answer was larger than {MAX_RESPONSE_BYTES} bytes")
            if expects_answer:
                self._write(_error(rid, "DossierMD's answer was too large to relay."))
            return

        if status == 202:
            if expects_answer:
                self._write(_error(rid, "DossierMD accepted the message but sent no answer."))
            return

        if 200 <= status < 300:
            try:
                doc = json.loads(body)
            except ValueError:
                doc = None
            if not isinstance(doc, dict):
                _say(self._stderr, f"DossierMD answered HTTP {status} with something not JSON")
                if expects_answer:
                    self._write(_error(rid, "DossierMD sent an answer the bridge can't read."))
                return
            if method == "initialize":
                result = doc.get("result")
                version = result.get("protocolVersion") if isinstance(result, dict) else None
                if isinstance(version, str) and version.isprintable() and len(version) < 32:
                    self._protocol_version = version
            if expects_answer:
                self._write(doc)
            return

        self._refused(status, lowered, body, rid, expects_answer)

    def _refused(
        self, status: int, headers: dict[str, str], body: bytes, rid: Any, expects_answer: bool
    ) -> None:
        data: dict[str, Any] = {"http_status": status}
        if status == 401:
            hint = (
                " The server asks the client to sign in again."
                if headers.get("www-authenticate")
                else ""
            )
            _say(
                self._stderr,
                "DossierMD refused the token (HTTP 401): it is invalid, expired or revoked. "
                f"Create a new one and update {TOKEN_ENV}.{hint}",
            )
            message = "DossierMD refused the token: it is invalid, expired or revoked."
        elif status == 429:
            wait = _retry_after(headers.get("retry-after"))
            if wait is not None:
                data["retry_after_seconds"] = wait
            after = f" Try again in {wait} seconds." if wait is not None else " Try again later."
            _say(self._stderr, f"DossierMD is rate limiting this token (HTTP 429).{after}")
            message = "Too many requests to DossierMD." + after
        elif status == 404:
            _say(
                self._stderr,
                f"DossierMD answered HTTP 404. Check {URL_ENV}; the connector may also be "
                "switched off for this family.",
            )
            message = "DossierMD has no MCP endpoint at this address, or it is switched off."
        elif status == 403:
            _say(self._stderr, "DossierMD refused the request (HTTP 403).")
            message = "DossierMD refused the request."
        elif 300 <= status < 400:
            _say(self._stderr, f"DossierMD answered with a redirect (HTTP {status}); not followed")
            message = f"DossierMD answered with a redirect. Check {URL_ENV}."
        else:
            _say(self._stderr, f"DossierMD answered HTTP {status}")
            message = f"DossierMD answered HTTP {status}."
        if not expects_answer:
            return
        passed = _json_rpc_error_body(body, rid)
        self._write(passed if passed is not None else _error(rid, message, data))


def main(
    stdin: IO[bytes] | None = None,
    stdout: IO[str] | None = None,
    stderr: IO[str] | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    environ = environ if environ is not None else dict(os.environ)

    url = environ.get(URL_ENV, "").strip()
    token = environ.get(TOKEN_ENV, "").strip()
    if not url or not token:
        missing = [name for name, value in ((URL_ENV, url), (TOKEN_ENV, token)) if not value]
        _say(stderr, f"set {' and '.join(missing)} before starting the bridge")
        return 2
    url_problem = check_url(url)
    if url_problem:
        _say(stderr, f"{URL_ENV} {url_problem}")
        return 2
    token_problem = check_token(token)
    if token_problem:
        _say(stderr, f"{TOKEN_ENV} {token_problem}")
        return 2

    bridge = Bridge(url, token, stdout, stderr)
    try:
        for raw in stdin:
            line = raw.strip()
            if line:
                bridge.handle(line)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
