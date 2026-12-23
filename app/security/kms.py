"""Key Management Service abstraction.

The KMS is the *root of trust*: it wraps (encrypts) and unwraps (decrypts) each
family's data-encryption key (DEK). The application never sees the KMS master
key material directly — it only asks the KMS to wrap/unwrap.

This indirection is deliberate. The ``local`` backend keeps the master key in
process memory (sourced from ``DM_MASTER_KEY``), which is fine for self-hosting.
The ``service`` backend keeps it in a separate key service (``kms/``), so it never
touches this process's memory.
"""

from __future__ import annotations

import abc
import base64
import binascii
import os
from typing import TYPE_CHECKING, Any
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import get_settings

if TYPE_CHECKING:  # pragma: no cover - typing only
    import httpx

_WRAP_NONCE_LEN = 12

# The key service (uvicorn) closes a connection idle for 5 s, which is also httpx's default: a
# request sent at that moment meets the close and fails. Our pools drop theirs well before it.
KEY_SERVICE_IDLE_SECONDS = 2.0


class KMSBusy(Exception):
    """The key service refused for want of budget: retry after the wait.

    Not an HTTP error and not an authentication answer: it carries no request, response or
    credential, and its text is the fixed code ``kms_busy``. The API turns it into a JSON 503
    with ``Retry-After`` (never a 401/403, so no client ends a session on it); workers retry it
    within their existing bounds; the CLI prints a fixed diagnostic. Never retried implicitly.
    """

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("kms_busy")
        self.retry_after_seconds = retry_after_seconds

    def __str__(self) -> str:
        return "kms_busy"


def _retry_after_seconds(raw: str | None) -> int:
    """Positive delta-seconds clamped to 1..60; anything else (absent, a date, junk) is 1."""
    text = (raw or "").strip()
    if not text or len(text) > 6 or not text.isascii() or not text.isdigit():
        return 1
    return min(60, max(1, int(text)))


def master_key_from_string(raw: str) -> bytes:
    """Decode a 32-byte master key from a base64 or hex string.

    Mirrors ``Settings.master_key_bytes`` so operator tooling (e.g. the
    ``rewrap-master`` CLI, which loads a *new* master key that is not yet the
    configured one) can construct a :class:`LocalKMS` from an explicit key
    without reaching into config internals."""
    raw = raw.strip()
    if not raw:
        raise ValueError("master key is empty")
    for decoder in (base64.b64decode, bytes.fromhex):
        try:
            key = decoder(raw)
        except (binascii.Error, ValueError):
            continue
        if len(key) == 32:
            return key
    raise ValueError("master key must decode (base64 or hex) to exactly 32 bytes")


def is_integrity_failure(exc: BaseException) -> bool:
    """A wrapped key that failed authentication, as opposed to a KMS that could not answer.

    The ``kms/`` service answers 400 ONLY on ``InvalidTag`` (a structural refusal is 422).
    Only the unwrap call itself counts, and every other status is an outage.
    """
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        return exc.request.url.path.endswith("/unwrap") and exc.response.status_code == 400
    return isinstance(exc, InvalidTag)


class KMS(abc.ABC):
    """Wraps and unwraps data-encryption keys.

    ``aad`` (additional authenticated data) binds a wrapped key to its context
    — we pass the family id, so a wrapped DEK stolen from one family's row
    cannot be unwrapped against another family.
    """

    # ``owner_id`` is admission metadata only: the trusted login that owns an
    # inbound address, so the key service can bound per-login work. It never changes the
    # ciphertext; backends without per-owner admission ignore it.
    @abc.abstractmethod
    def wrap(self, dek: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes: ...

    @abc.abstractmethod
    def unwrap(self, wrapped: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes: ...

    # Async variants. A local, in-process KMS is microseconds, so the default just calls the
    # sync path — but a REMOTE KMS is a network round trip, and the crypto boundary is opened
    # on the event loop for every unit of work. Without these, one call would stall every
    # other request on the worker. Remote backends override with a genuinely async client.
    async def wrap_async(self, dek: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes:
        if owner_id is None:
            return self.wrap(dek, aad=aad)
        return self.wrap(dek, aad=aad, owner_id=owner_id)

    async def unwrap_async(
        self, wrapped: bytes, *, aad: bytes, owner_id: UUID | None = None
    ) -> bytes:
        if owner_id is None:
            return self.unwrap(wrapped, aad=aad)
        return self.unwrap(wrapped, aad=aad, owner_id=owner_id)


class LocalKMS(KMS):
    """AES-256-GCM key wrapping using an in-process master key."""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("master key must be exactly 32 bytes (AES-256)")
        self._aes = AESGCM(master_key)

    def wrap(self, dek: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes:
        nonce = os.urandom(_WRAP_NONCE_LEN)
        return nonce + self._aes.encrypt(nonce, dek, aad)

    def unwrap(self, wrapped: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes:
        nonce, ciphertext = wrapped[:_WRAP_NONCE_LEN], wrapped[_WRAP_NONCE_LEN:]
        return self._aes.decrypt(nonce, ciphertext, aad)


def _is_busy_body(r: httpx.Response) -> bool:
    if len(r.content) > 1024:
        return False
    try:
        body = r.json()
    except ValueError:
        return False
    detail = body.get("detail") if isinstance(body, dict) else None
    return isinstance(detail, dict) and detail.get("code") == "kms_busy"


def busy_refusal(r: httpx.Response) -> KMSBusy | None:
    """The key service's budget refusal with its wait, or None for any other answer."""
    if r.status_code == 429 or (r.status_code == 503 and _is_busy_body(r)):
        return KMSBusy(_retry_after_seconds(r.headers.get("Retry-After")))
    return None


class ServiceKMS(KMS):
    """The in-deployment key service (``kms/``) — the master key lives in ITS process, not ours.

    This answers "get the key out of the app process" on a platform where the app can't join
    a VPC, where an outside key service would put a public hop on the hot path. But the app's
    components address each other **by name over the app's private network** (the `ai` sidecar
    is already an internal-only component reached at ``http://ai:8001``). So the key service is
    just another internal component: ``http://kms:8002``, no public route, same region, same
    app, no new infrastructure.

    Blast radius: an RCE in the API or worker yields the *service token*, not the key. The
    attacker can ask for unwraps — which the key service rate-limits and logs, and which they
    cannot reconfigure from inside the API — instead of reading the root key out of memory once
    and keeping it forever.

    **The wrap format is byte-identical to :class:`LocalKMS`** (``nonce||AES-256-GCM``), because
    the service uses the same primitive on the same key. Moving an existing deployment from
    ``local`` to ``service`` therefore needs **no re-wrap of stored DEKs**.
    """

    def __init__(self, *, url: str, token: str, timeout: float = 5.0) -> None:
        if not url:
            raise ValueError("kms_service_url is required for the service KMS backend")
        if not token:
            raise ValueError("kms_service_token is required for the service KMS backend")
        self._url = url.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._client: httpx.Client | None = None
        self._aclient: httpx.AsyncClient | None = None
        self._aclient_loop: object | None = None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    # Pooled clients: this is the hot path (one call per crypto boundary open), so a client per
    # call would add a TCP handshake to every request that touches encrypted data.
    def _sync_client(self) -> httpx.Client:
        import httpx

        if self._client is None:
            self._client = httpx.Client(
                timeout=self._timeout,
                limits=httpx.Limits(
                    max_keepalive_connections=20,
                    max_connections=100,
                    keepalive_expiry=KEY_SERVICE_IDLE_SECONDS,
                ),
            )
        return self._client

    def _async_client(self) -> httpx.AsyncClient:
        import asyncio

        import httpx

        loop = asyncio.get_running_loop()
        if self._aclient is None or self._aclient_loop is not loop:
            self._aclient = httpx.AsyncClient(
                timeout=self._timeout,
                limits=httpx.Limits(
                    max_keepalive_connections=20,
                    max_connections=100,
                    keepalive_expiry=KEY_SERVICE_IDLE_SECONDS,
                ),
            )
            self._aclient_loop = loop
        return self._aclient

    @staticmethod
    def _body(field: str, value: bytes, aad: bytes, owner_id: UUID | None) -> dict[str, str]:
        body = {field: base64.b64encode(value).decode(), "aad": base64.b64encode(aad).decode()}
        if owner_id is not None:
            body["owner_id"] = str(owner_id)
        return body

    @staticmethod
    def _answer(r: httpx.Response, field: str) -> bytes:
        """One decoder for all four calls: a budget refusal becomes :class:`KMSBusy` BEFORE
        ``raise_for_status``; every other status keeps its operational meaning (an upstream
        401/403 is a deployment fault here, never a patient's session rejection)."""
        if (busy := busy_refusal(r)) is not None:
            raise busy
        r.raise_for_status()
        return base64.b64decode(r.json()[field])

    def wrap(self, dek: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes:
        r = self._sync_client().post(
            f"{self._url}/wrap", json=self._body("dek", dek, aad, owner_id), headers=self._headers()
        )
        return self._answer(r, "wrapped")

    def unwrap(self, wrapped: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes:
        r = self._sync_client().post(
            f"{self._url}/unwrap",
            json=self._body("wrapped", wrapped, aad, owner_id),
            headers=self._headers(),
        )
        return self._answer(r, "dek")

    async def wrap_async(self, dek: bytes, *, aad: bytes, owner_id: UUID | None = None) -> bytes:
        r = await self._async_client().post(
            f"{self._url}/wrap", json=self._body("dek", dek, aad, owner_id), headers=self._headers()
        )
        return self._answer(r, "wrapped")

    async def unwrap_async(
        self, wrapped: bytes, *, aad: bytes, owner_id: UUID | None = None
    ) -> bytes:
        r = await self._async_client().post(
            f"{self._url}/unwrap",
            json=self._body("wrapped", wrapped, aad, owner_id),
            headers=self._headers(),
        )
        return self._answer(r, "dek")

    async def tripwires_async(self) -> dict[str, Any]:
        """The key service's alarm counts (kms/main.py); the api's token is refused."""
        r = await self._async_client().get(f"{self._url}/tripwires", headers=self._headers())
        r.raise_for_status()
        report: dict[str, Any] = r.json()
        return report

    async def khs_seed_pinned_async(self) -> bool:
        """Whether the key service pins DM_KHS_SEED (kms/main.py); the api's token is refused."""
        r = await self._async_client().get(f"{self._url}/khs-seed", headers=self._headers())
        r.raise_for_status()
        return r.json().get("pinned") is True


_kms: KMS | None = None


def get_kms() -> KMS:
    """Return the process-wide KMS instance for the configured backend."""
    global _kms
    if _kms is not None:
        return _kms
    settings = get_settings()
    if settings.kms_backend == "local":
        _kms = LocalKMS(settings.master_key_bytes())
    elif settings.kms_backend == "service":
        _kms = ServiceKMS(
            url=settings.kms_service_url,
            token=settings.kms_service_token.get_secret_value(),
            timeout=settings.kms_service_timeout_seconds,
        )
    else:
        raise NotImplementedError(f"KMS backend {settings.kms_backend!r} not implemented")
    return _kms


_readiness_kms: KMS | None = None


def get_readiness_kms() -> KMS:
    """The KMS the API's readiness probe asks.

    Service mode: an INDEPENDENT client holding the probe credential, which the key service
    lets wrap only 32 zero bytes under ``readyz`` from its own reserved pool — never the
    ordinary service token, with no fallback to it. Local: the ordinary instance, which
    is never probed.
    """
    global _readiness_kms
    if _readiness_kms is not None:
        return _readiness_kms
    settings = get_settings()
    if settings.kms_backend == "service":
        _readiness_kms = ServiceKMS(
            url=settings.kms_service_url,
            token=settings.kms_probe_token.get_secret_value(),
            timeout=settings.kms_service_timeout_seconds,
        )
    else:
        _readiness_kms = get_kms()
    return _readiness_kms


def reset_kms_cache() -> None:
    """Drop the process-wide KMS singletons (tests + operator tooling that swaps backends)."""
    global _kms, _readiness_kms
    _kms = None
    _readiness_kms = None
