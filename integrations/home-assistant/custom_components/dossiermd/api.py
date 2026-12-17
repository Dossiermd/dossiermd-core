# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Thin async client for the DossierMD public developer API (`/api/v1`).

Authenticates with a personal access token (`Authorization: Bearer dmk_...`) minted in
Settings -> Advanced -> Developer on the web or Settings -> Advanced -> API keys
on Android or iOS. Every call is scope-checked server-side and audited against that
token, so this client never needs — and never handles — a password or a key.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import aiohttp

from .const import API_PREFIX, normalize_base_url

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

__all__ = [
    "DossierMDAuthError",
    "DossierMDClient",
    "DossierMDError",
    "DossierMDRateLimitError",
    "DossierMDScopeError",
    "gather_optional",
    "normalize_base_url",
]


class DossierMDError(Exception):
    """Any failure talking to the API."""


class DossierMDAuthError(DossierMDError):
    """The token is missing, revoked, or expired (HTTP 401) — the user must re-auth."""


class DossierMDScopeError(DossierMDError):
    """The token is valid but was not granted this endpoint's scope (HTTP 403).

    Distinct from `DossierMDAuthError` on purpose: a narrowly-scoped token is a
    perfectly good configuration, so the affected domain is skipped rather than the
    whole integration being sent to the reauth flow.
    """


class DossierMDRateLimitError(DossierMDError):
    """The token's rate limit is exhausted (HTTP 429)."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class DossierMDClient:
    """One instance per config entry (one token, one bound family)."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, api_key: str) -> None:
        self._session = session
        self._base = normalize_base_url(base_url)
        self._key = api_key

    @property
    def base_url(self) -> str:
        return self._base

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        url = f"{self._base}{API_PREFIX}{path}"
        request_headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        # Drop unset query params rather than sending `None` (aiohttp rejects them).
        clean_params = {k: v for k, v in params.items() if v is not None} if params else None
        try:
            async with self._session.request(
                method,
                url,
                params=clean_params,
                json=json,
                headers=request_headers,
                timeout=REQUEST_TIMEOUT,
                # A redirect would carry the API key to wherever it points.
                allow_redirects=False,
            ) as response:
                if response.status == 429:
                    retry_after = response.headers.get("Retry-After")
                    raise DossierMDRateLimitError(
                        "rate limit exceeded for this API key",
                        int(retry_after) if retry_after and retry_after.isdigit() else None,
                    )
                body: Any = None
                if response.content_type == "application/json":
                    body = await response.json()
                if response.status == 401:
                    raise DossierMDAuthError(_error_message(body) or "token rejected")
                if response.status == 403:
                    raise DossierMDScopeError(_error_message(body) or "insufficient scope")
                if response.status >= 300:
                    raise DossierMDError(
                        _error_message(body) or f"HTTP {response.status} from {path}"
                    )
                return body
        except TimeoutError as err:
            raise DossierMDError(f"timed out talking to {self._base}") from err
        except aiohttp.ClientError as err:
            raise DossierMDError(f"cannot reach {self._base}: {err}") from err

    # --- reads ---------------------------------------------------------------

    async def whoami(self) -> dict[str, Any]:
        return await self._request("GET", "/whoami")

    async def members(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/members")

    async def latest_measurements(self, active_days: int) -> list[dict[str, Any]]:
        """The newest reading of every active series — one request per refresh.

        Deliberately not `GET /measurements`: a windowed read re-decrypts a dense
        series' whole history every poll, and a most-recent-N read is swamped by the
        densest series (a CGM would bury a monthly weigh-in).
        """
        return await self._request(
            "GET", "/measurements/latest", params={"active_days": active_days}
        )

    async def events(
        self, start: str | None = None, end: str | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        return await self._request(
            "GET", "/events", params={"start": start, "end": end, "limit": limit}
        )

    async def supplements(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/supplements")

    async def labs(self, limit: int = 25) -> list[dict[str, Any]]:
        return await self._request("GET", "/labs", params={"limit": limit})

    # --- writes --------------------------------------------------------------

    async def log_measurement(
        self, payload: dict[str, Any], idempotency_key: str | None = None
    ) -> dict[str, Any]:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return await self._request("POST", "/measurements", json=payload, headers=headers)

    async def log_dose(self, supplement_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        segment = quote(str(supplement_id), safe="")
        if segment in ("", ".", ".."):
            raise DossierMDError("not a supplement id")
        path = f"/supplements/{segment}/log"
        return await self._request("POST", path, json=payload)

    async def create_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/events", json=payload)


def _error_message(body: Any) -> str | None:
    """Pull the message out of the public API's stable error shape
    (`{"error": {"code", "message"}}`), tolerating a non-JSON body."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str):
                return message
        detail = body.get("detail")
        if isinstance(detail, str):
            return detail
    return None


async def gather_optional(**calls: Any) -> dict[str, Any]:
    """Run independent reads concurrently, tolerating a missing scope on any one of them.

    A token scoped to only some domains (say `measurements:read`) must still produce a
    working integration: the endpoints it can't reach 403, and those results come back as
    `None`. A 401 still propagates — that's a dead token, not a narrow one.
    """
    keys = list(calls)
    results = await asyncio.gather(*(calls[k] for k in keys), return_exceptions=True)
    out: dict[str, Any] = {}
    for key, result in zip(keys, results, strict=True):
        if isinstance(result, DossierMDScopeError):
            # Semgrep: logs the server's scope refusal, never the token.
            # nosemgrep: python-logger-credential-disclosure
            _LOGGER.debug("dossiermd: token lacks the scope for %s (%s)", key, result)
            out[key] = None
        elif isinstance(result, BaseException):
            raise result
        else:
            out[key] = result
    return out
