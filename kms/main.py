"""DossierMD key service — the master key lives here and nowhere else.

**Why this exists.** With ``DM_KMS_BACKEND=local`` the master key is an ``AESGCM`` object held
for the process lifetime by the API and worker — the same processes that parse attacker-supplied
PDFs, images and zips, hold a live database session, and carry every other credential. One RCE
there yielded the root of the whole system, permanently.

This service holds the key instead. The app asks it to wrap/unwrap a family DEK over the
deployment's **private network** (``http://kms:8002`` — an internal service with no public
route, exactly like the ``ai`` sidecar). An RCE in the API then yields a *service token*:
the attacker can ask for unwraps, which are rate-limited and logged here, rather than walking
away with the root key itself.

**Why not HashiCorp Vault.** Vault is the better product, but it needs persistent storage, an
unseal procedure and its own operations. Running it would mean either a new server tier or a
hosted Vault (a public-internet hop on the hot path). This keeps the key inside the
app's own private network with no new infrastructure.

**Wire-compatible with LocalKMS.** The wrap format is byte-identical to
``app/security/kms.py:LocalKMS`` — ``nonce(12) || AES-256-GCM(dek, aad)``. Switching an existing
deployment from ``local`` to ``service`` therefore needs **no re-wrap of stored DEKs**, unlike
Vault (whose ``vault:v1:…`` envelope is a different format).

**What this service deliberately does NOT have:** a database, a filesystem, document parsing,
outbound network access, or a public route. Its whole value is being small enough to reason
about.

**Detection lives here, not in the app.** An attacker inside the API controls the API's own logs
and audit rows, but not this process. So the tripwires for bulk key theft are here, logged under
the stable marker ``kms.alert`` for an operator's log alerting to match:

* **Callers.** With ``DM_KMS_WORKER_TOKEN`` set, the api and the worker present different tokens,
  so this service knows which one is asking. Only the api is internet-facing.
* **Spread.** A real user's request unwraps ONE family; bulk theft unwraps MANY. Distinct
  contexts per caller, per namespace (``family``, ``totp``, ``inbound_address``) and per window
  are counted: ``DM_KMS_API_SPREAD_ALERT`` raises an alert for any namespace, and the opt-in
  ``DM_KMS_API_SPREAD_LIMIT`` refuses NEW families (that namespace only) for the rest of the
  window. Both apply to the api caller only, because the
  worker's crons legitimately touch every family. The limit is off by default: one counter
  serves every tenant, so enough legitimate (or mass-registered) families active in one window
  would trip it for everyone. Each window's totals are logged (``kms.window``) so an operator
  can set the numbers, with headroom, from their own baseline.
* **Canaries.** ``DM_KMS_CANARY_FAMILIES`` lists units nobody uses (``dossiermd create-canary``).
  Any unwrap of one is an alert. Canaries never refuse: ``rewrap-master`` legitimately unwraps
  every family, and a refusal would abort it; a canary's key protects nothing anyway.
* **Fair admission.** Every wrap/unwrap is charged, under one lock, to bounded
  rolling-minute pools derived from the credential and the canonical AAD (``kms/budgets.py``):
  600 per family inside 5,400 patient operations, 540 identity operations (60 per TOTP user,
  per inbound login and per inbound address), and 60 for the readiness probe's own
  credential. A refusal is a 503 ``kms_busy`` with ``Retry-After``, never a 401/403.
* **Report.** ``GET /tripwires`` gives the worker the count of alarms raised since this process
  started, and no identifier. The log lines stay the record an attacker cannot edit.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import struct
import threading
import time
import uuid
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from kms.budgets import BudgetBusy, BudgetKey, Budgets, validate_global_limit
from kms.xwing import xwing_keygen_derand

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("kms")

_WRAP_NONCE_LEN = 12
_BOOT_ID = uuid.uuid4().hex
_MAX_AAD_BYTES = 128
# The largest real body, an unwrap of an inbound_address key, is under 200 bytes.
_MAX_BODY_BYTES = 4096

app = FastAPI(title="DossierMD KMS", docs_url=None, redoc_url=None, openapi_url=None)


class _BodyCap:
    """Refuse a body over the cap before anything can buffer it, chunked or not.

    A handler or a dependency is too late: FastAPI has read the whole body by then, and every
    token holder can reach this service.
    """

    def __init__(self, inner: ASGIApp) -> None:
        self._inner = inner

    @staticmethod
    async def _refuse(send: Send) -> None:
        body = json.dumps({"detail": "body too large"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length", b"").lstrip(b"0")
        # The length check comes first: int() refuses a value this long.
        if declared.isdigit() and (len(declared) > 4 or int(declared) > _MAX_BODY_BYTES):
            await self._refuse(send)
            return
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > _MAX_BODY_BYTES:
                await self._refuse(send)
                return
            chunks.append(chunk)
            if not message.get("more_body"):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": b"".join(chunks), "more_body": False}

        await self._inner(scope, replay, send)


app.add_middleware(_BodyCap)


# Twin of app/config.py MIN_DISTINCT_KEY_BYTES (this image ships without app/): a key with fewer
# distinct byte values — the all-zero key CI used to publish, any repeated byte or short
# repeating pattern — is refused in every environment. os.urandom(32) falls below it with
# probability under 2^-120, so a genuinely random key is never refused.
_MIN_DISTINCT_KEY_BYTES = 8


def _master_key() -> bytes:
    raw = (os.getenv("DM_MASTER_KEY") or "").strip()
    if not raw:
        raise RuntimeError("DM_MASTER_KEY is required")
    for decoder in (base64.b64decode, bytes.fromhex):
        try:
            key = decoder(raw)
        except Exception:  # noqa: BLE001, S112 - deliberately try the next encoding
            continue
        if len(key) == 32:
            if len(set(key)) < _MIN_DISTINCT_KEY_BYTES:
                # Word for word the app's refusal (app/config.py degenerate_master_key_problem):
                # under Compose this container is often the only one to report it, so it must
                # also say that existing data moves with rewrap-master BEFORE the key is
                # swapped, or a fresh key leaves every wrapped family key unreadable.
                raise RuntimeError(
                    "DM_MASTER_KEY is a degenerate key (fewer than "
                    f"{_MIN_DISTINCT_KEY_BYTES} distinct byte values, e.g. all zeros) and "
                    "protects nothing. Generate one with:\n"
                    '  python -c "import os,base64;'
                    'print(base64.b64encode(os.urandom(32)).decode())"'
                    "\nData already wrapped under the old key moves to the new one with "
                    "`python -m app.cli rewrap-master --new-key <new key>`."
                )
            return key
    raise RuntimeError("DM_MASTER_KEY must decode (base64 or hex) to exactly 32 bytes")


# Twin of app/config.py ``environment``: an unknown value (a typo such as "prod") refuses to
# start rather than silently skipping the production checks below.
if (os.getenv("DM_ENVIRONMENT") or "development").strip().lower() not in (
    "development",
    "test",
    "staging",
    "production",
):
    raise RuntimeError("DM_ENVIRONMENT must be development, test, staging or production")

_MASTER_BYTES = _master_key()
# Twin of app/config.py PUBLISHED_TEST_MASTER_KEY: the fixed key the tests and CI use is in
# the source, so a production or staging key service refuses it.
_PUBLISHED_TEST_MASTER_KEY = "DossierMDTestOnlyMasterKeyNotARealSecret000="
if (os.getenv("DM_ENVIRONMENT") or "").strip().lower() in (
    "production",
    "staging",
) and _MASTER_BYTES == base64.b64decode(_PUBLISHED_TEST_MASTER_KEY):
    raise RuntimeError(
        "DM_MASTER_KEY is the published test-only key. Generate one with:\n"
        '  python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"'
    )
_AES = AESGCM(_MASTER_BYTES)


def _tno_enforce() -> bool:
    return (os.environ.get("DM_TNO_MODE", "compat") or "").strip().lower() == "enforce"


def _hkdf32(ikm: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(ikm)


def _khs_seed() -> bytes:
    """The seed the sign-in and signing keys below derive from. Twin of app/config.py
    ``khs_seed_bytes``: ``DM_KHS_SEED`` when set (32 bytes, base64 or hex), else the master key.
    Pinning it lets the master key be rotated without changing any of these keys."""
    raw = (os.getenv("DM_KHS_SEED") or "").strip()
    if not raw:
        return _MASTER_BYTES
    for decoder in (base64.b64decode, bytes.fromhex):
        try:
            seed = decoder(raw)
        except Exception:  # noqa: BLE001, S112 - deliberately try the next encoding
            continue
        if len(seed) == 32 and len(set(seed)) >= _MIN_DISTINCT_KEY_BYTES:
            return seed
    raise RuntimeError("DM_KHS_SEED must decode (base64 or hex) to 32 random bytes")


_KHS_SEED_PINNED = bool((os.getenv("DM_KHS_SEED") or "").strip())
_KHS_SEED = _khs_seed()

# Stateless KHS subkeys derived from the KHS seed — never exported to API.
_OPRF_MASTER_SEED = _hkdf32(_KHS_SEED, b"dossiermd-khs-oprf-v1")
_OPAQUE_STATIC_SEED = _hkdf32(_KHS_SEED, b"dossiermd-khs-opaque-static-v1")
_PUB_VAULT_MAC_KEY = _hkdf32(_KHS_SEED, b"dossiermd-khs-pub-vault-mac-v1")
_IDENTITY_SIGN_KEY = Ed25519PrivateKey.from_private_bytes(
    _hkdf32(_KHS_SEED, b"dossiermd-khs-identity-ed25519-v1")
)
_IDENTITY_PUB_BYTES = _IDENTITY_SIGN_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
# Purely RAM-ephemeral root for hourly X-Wing grant epochs (never derived from DM_MASTER_KEY).
_GRANT_EPOCH_ROOT = os.urandom(32)
_TOKEN = (os.getenv("DM_KMS_SERVICE_TOKEN") or "").strip()
if not _TOKEN:
    raise RuntimeError("DM_KMS_SERVICE_TOKEN is required (shared secret with the API)")
if len(_TOKEN) < 32:
    raise RuntimeError("DM_KMS_SERVICE_TOKEN must be at least 32 characters")
# Optional second credential for the worker (and operator jobs). Without it one shared token
# serves every caller and this service cannot tell the internet-facing api apart.
_WORKER_TOKEN = (os.getenv("DM_KMS_WORKER_TOKEN") or "").strip()
if _WORKER_TOKEN and len(_WORKER_TOKEN) < 32:
    raise RuntimeError("DM_KMS_WORKER_TOKEN must be at least 32 characters")
if _WORKER_TOKEN and hmac.compare_digest(_WORKER_TOKEN.encode(), _TOKEN.encode()):
    raise RuntimeError("DM_KMS_WORKER_TOKEN must differ from DM_KMS_SERVICE_TOKEN")
# The readiness probe's own credential. It may ONLY wrap 32 zero bytes under the
# fixed ``readyz`` AAD, from its own 60-a-minute pool; it can never unwrap, never touch a
# patient AAD, and the service tokens cannot use the probe's reserve. The API alone holds it.
_PROBE_TOKEN = (os.getenv("DM_KMS_PROBE_TOKEN") or "").strip()
if len(_PROBE_TOKEN) < 32 or not _PROBE_TOKEN.isascii():
    raise RuntimeError("DM_KMS_PROBE_TOKEN is required: at least 32 ASCII characters")
if any(
    token and hmac.compare_digest(_PROBE_TOKEN.encode(), token.encode())
    for token in (_TOKEN, _WORKER_TOKEN)
):
    raise RuntimeError("DM_KMS_PROBE_TOKEN must differ from the service and worker tokens")
if (os.getenv("DM_ENVIRONMENT") or "").strip().lower() in ("production", "staging") and any(
    token.startswith("dev-only") for token in (_TOKEN, _WORKER_TOKEN, _PROBE_TOKEN) if token
):
    # docker-compose.yml's fallbacks are public, so they guard nothing in a hosted deployment.
    raise RuntimeError("a KMS token is the published development default; set real tokens")
if _tno_enforce() and not _WORKER_TOKEN:
    logger.warning(
        "kms.config DM_TNO_MODE=enforce without DM_KMS_WORKER_TOKEN: worker epoch seeds are "
        "served to the worker's own token only, so background work that opens worker "
        "tickets cannot run until the tokens are split"
    )
# Caller names as they appear in the log. "app" is the single shared token of a deployment that
# has not split its credentials; it gets the api's tripwires, since it IS the api's token.
_CALLERS: tuple[tuple[bytes, str], ...] = (
    ((_TOKEN.encode(), "api"), (_WORKER_TOKEN.encode(), "worker"))
    if _WORKER_TOKEN
    else ((_TOKEN.encode(), "app"),)
) + ((_PROBE_TOKEN.encode(), "probe"),)
_GUARDED_CALLERS = frozenset({"api", "app"})


def _int_env(name: str, default: int) -> int:
    value = int(os.getenv(name) or default)
    if value < 0:
        raise RuntimeError(f"{name} must not be negative")
    return value


_SPREAD_WINDOW = _int_env("DM_KMS_SPREAD_WINDOW_SECONDS", 600) or 600
# 0 turns either off. The alert default is far above a household self-host's whole unit count
# and well below "every family", so it fires on a sweep and stays quiet otherwise.
_SPREAD_ALERT = _int_env("DM_KMS_API_SPREAD_ALERT", 100)
_SPREAD_LIMIT = _int_env("DM_KMS_API_SPREAD_LIMIT", 0)
if _SPREAD_LIMIT and not _WORKER_TOKEN:
    # With one shared token the cap would throttle the worker's nightly crons, which
    # legitimately unwrap every family.
    raise RuntimeError(
        "DM_KMS_API_SPREAD_LIMIT needs DM_KMS_WORKER_TOKEN, so background jobs "
        "are not throttled by the api's cap"
    )


def _canaries(raw: str) -> frozenset[bytes]:
    try:
        return frozenset(
            f"family:{uuid.UUID(value.strip())}".encode()
            for value in raw.split(",")
            if value.strip()
        )
    except ValueError:
        raise RuntimeError("DM_KMS_CANARY_FAMILIES must be comma-separated unit ids") from None


_CANARIES = _canaries(os.getenv("DM_KMS_CANARY_FAMILIES") or "")

# Bounded, fair admission (kms/budgets.py) replaces the single global deque.
# DM_KMS_RATE_LIMIT_PER_MIN stays the GLOBAL ceiling (601..6000, default 6000); 600 of it is
# reserved for identity work (540) and the readiness probe (60), and one family may use 600.
_RATE_LIMIT = validate_global_limit(os.getenv("DM_KMS_RATE_LIMIT_PER_MIN"))
_BUDGETS = Budgets(global_limit=_RATE_LIMIT)


def _authorize(authorization: str | None) -> str:
    """Return the caller's name, or refuse."""
    scheme, _, supplied = (authorization or "").partition(" ")
    presented = supplied.strip().encode()
    # Constant-time, and every token is compared: a timing oracle on the token would hand over
    # the ability to ask for keys.
    caller = None
    for token, name in _CALLERS:
        if hmac.compare_digest(presented, token):
            caller = name
    if scheme.lower() != "bearer" or not presented or caller is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad token")
    return caller


def _caller(authorization: str | None = Header(None)) -> str:
    """A dependency, so an unknown credential is refused before the body is even validated."""
    return _authorize(authorization)


def _busy(retry_after_seconds: int) -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"code": "kms_busy", "message": "This is busy."},
        headers={"Retry-After": str(retry_after_seconds), "Cache-Control": "no-store"},
    )


def _canonical_uuid(text: str) -> uuid.UUID | None:
    """Only the lower-case hyphenated form: no URN, braces, bare hex or upper case."""
    try:
        value = uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        return None
    return value if str(value) == text else None


_PROBE_AAD = b"readyz"
_SENSOR_AAD = b"secops:sensor-probe"


def _forbidden() -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, "not for this token")


def classify_aad(
    aad: bytes,
    *,
    credential: Literal["service", "probe"],
    operation: Literal["wrap", "unwrap"],
    owner_id: str | None,
) -> BudgetKey:
    """The budget bucket an authenticated request is charged to.

    Derived from the credential and the canonical AAD alone — never from a header, a body
    "class" or the caller's say-so. The AAD used for AES is never rewritten. Anything that is
    not one of the closed shapes is refused before AES or any keyed state.
    """
    if credential == "probe":
        if operation != "wrap" or aad != _PROBE_AAD or owner_id is not None:
            raise _forbidden()
        return BudgetKey("probe", None)
    if aad == _PROBE_AAD:
        raise _forbidden()  # the service token cannot spend the probe reserve
    namespace, sep, rest = aad.decode("ascii").partition(":")
    if aad == _SENSOR_AAD:
        if owner_id is not None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request")
        return BudgetKey("sensor", None)
    subject = _canonical_uuid(rest) if sep else None
    if subject is None or namespace not in (
        "family",
        "totp",
        "inbound_address",
        "integration_cred",
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid aad")
    if namespace == "family" and _tno_enforce():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "tno_enforce_forbids_family_dek")
    if namespace == "inbound_address":
        owner = _canonical_uuid(owner_id) if owner_id is not None else None
        if owner is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request")
        return BudgetKey("inbound", owner, subject)
    if owner_id is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request")
    return BudgetKey("family" if namespace == "family" else "totp", subject)


def _admit(key: BudgetKey) -> None:
    try:
        _BUDGETS.admit(key)
    except BudgetBusy as busy:
        logger.warning("kms.busy class=%s retry_after=%d", key.kind, busy.retry_after_seconds)
        raise _busy(busy.retry_after_seconds) from None


class _Spread:
    """Distinct unwrap contexts per (caller, namespace) in the current fixed window.

    The namespace is the AAD prefix: ``family``, ``totp``, ``inbound_address``, and ``other``
    for anything else. Each is counted and alerted on separately, so a sweep of 2FA secrets is
    as visible as a sweep of family keys, while ordinary 2FA sign-ins never push the family
    count towards the hard limit.
    """

    def __init__(self) -> None:
        self.window: int | None = None
        self.contexts: dict[tuple[str, str], set[bytes]] = {}
        self.unwraps: dict[tuple[str, str], int] = {}
        self.capped: set[str] = set()


_spread = _Spread()
# Sync endpoints run on a thread pool: check-then-add must not interleave.
_spread_lock = threading.Lock()

_NAMESPACES = frozenset({"family", "totp", "inbound_address"})
# Alarms raised by this process, never a running count: "has a tripwire fired" is all a reader
# of the report learns. All three move only under _spread_lock.
_canary_alarms = {"api": 0, "worker": 0, "app": 0}
_spread_alarms = {"family": 0, "totp": 0, "inbound_address": 0, "other": 0}
_spread_limit_alarms = {"family": 0}


def _namespace(aad: bytes) -> str:
    prefix = aad.partition(b":")[0].decode("ascii", "replace")
    return prefix if prefix in _NAMESPACES else "other"


def _check_spread(caller: str, aad: bytes) -> None:
    with _spread_lock:
        _check_spread_locked(caller, aad)


def _check_spread_locked(caller: str, aad: bytes) -> None:
    window = int(time.time() // _SPREAD_WINDOW)
    if window != _spread.window:
        # Logged when the next call arrives, so a quiet service logs nothing at all.
        for name, namespace in sorted(_spread.contexts):
            logger.info(
                "kms.window caller=%s namespace=%s contexts=%d unwraps=%d window_seconds=%d",
                name,
                namespace,
                len(_spread.contexts[(name, namespace)]),
                _spread.unwraps.get((name, namespace), 0),
                _SPREAD_WINDOW,
            )
        _spread.contexts.clear()
        _spread.unwraps.clear()
        _spread.capped.clear()
        _spread.window = window
    namespace = _namespace(aad)
    key = (caller, namespace)
    seen = _spread.contexts.setdefault(key, set())
    guarded = caller in _GUARDED_CALLERS
    if aad not in seen:
        # The hard limit covers family keys only: per-user contexts (a 2FA sign-in's totp:<user>)
        # follow sign-in volume, and counting them would let ordinary logins deny service.
        if guarded and namespace == "family" and _SPREAD_LIMIT and len(seen) >= _SPREAD_LIMIT:
            if caller not in _spread.capped:
                _spread.capped.add(caller)
                _spread_limit_alarms[namespace] += 1
                logger.critical(
                    "kms.alert spread_limit caller=%s namespace=%s contexts=%d limit=%d "
                    "window_seconds=%d - refusing new families until the window ends",
                    caller,
                    namespace,
                    len(seen),
                    _SPREAD_LIMIT,
                    _SPREAD_WINDOW,
                )
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "rate limited", headers={"Retry-After": "60"}
            )
        seen.add(aad)
        if guarded and _SPREAD_ALERT and len(seen) == _SPREAD_ALERT:
            _spread_alarms[namespace] += 1
            logger.critical(
                "kms.alert spread caller=%s namespace=%s contexts=%d window_seconds=%d",
                caller,
                namespace,
                len(seen),
                _SPREAD_WINDOW,
            )
    _spread.unwraps[key] = _spread.unwraps.get(key, 0) + 1


def _decode_aad(encoded: str) -> bytes:
    """The AAD reaches the one log an attacker cannot edit and the spread sets, so a newline
    could forge a line there and an unbounded value could exhaust memory."""
    try:
        aad = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid aad") from None
    if not 1 <= len(aad) <= _MAX_AAD_BYTES or not all(0x21 <= byte <= 0x7E for byte in aad):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid aad")
    return aad


class WrapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dek: str = Field(max_length=44)  # base64 of exactly 32 bytes
    aad: str = Field(max_length=172)  # base64 of at most 128 bytes
    owner_id: str | None = Field(default=None, max_length=36)  # inbound_address only


class UnwrapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wrapped: str = Field(max_length=80)  # nonce(12) || 32-byte key || tag(16)
    aad: str = Field(max_length=172)
    owner_id: str | None = Field(default=None, max_length=36)


@app.exception_handler(RequestValidationError)
async def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Fixed and source-free: Pydantic's default echoes the submitted input."""
    return JSONResponse({"detail": "invalid request"}, status_code=422)


def _b64(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request") from None


@app.get("/health")
def health() -> dict[str, object]:
    """Liveness only — deliberately reveals nothing about the key."""
    return {"status": "ok", "rate_limit_per_min": _RATE_LIMIT}


@app.get("/tripwires")
def tripwires(caller: str = Depends(_caller)) -> dict[str, Any]:
    """Never rate limited: an attacker past the unwrap limit must not blind this reader."""
    if caller in ("api", "probe"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not for this token")
    with _spread_lock:
        canary = dict(_canary_alarms)
        spread = dict(_spread_alarms)
        spread_limit = dict(_spread_limit_alarms)
    if caller == "app":
        # The worker's crons count as guarded traffic behind one token, so a spread count
        # would be a false alarm, and this token is also the internet-facing api's.
        return {"boot_id": _BOOT_ID, "canary": canary, "config": {"split_tokens": False}}
    return {
        "boot_id": _BOOT_ID,
        "canary": canary,
        "spread": spread,
        "spread_limit": spread_limit,
        "config": {
            "split_tokens": True,
            "canaries_configured": bool(_CANARIES),
            "spread_alert_on": bool(_SPREAD_ALERT),
            "spread_limit_on": bool(_SPREAD_LIMIT),
        },
    }


@app.get("/khs-seed")
def khs_seed_status(caller: str = Depends(_caller)) -> dict[str, bool]:
    """Whether DM_KHS_SEED is pinned, so the sign-in and signing keys survive a master-key
    swap. ``rewrap-master`` (run on the worker) refuses otherwise. Says nothing about the seed."""
    if caller in ("api", "probe"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not for this token")
    return {"pinned": _KHS_SEED_PINNED}


def _credential(caller: str) -> Literal["service", "probe"]:
    return "probe" if caller == "probe" else "service"


@app.post("/wrap")
def wrap(body: WrapIn, request: Request, caller: str = Depends(_caller)) -> dict[str, str]:
    """Order (binding): authenticate → validate canonical input → admit → AES."""
    dek = _b64(body.dek)
    aad = _decode_aad(body.aad)
    if len(dek) != 32:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "dek must be 32 bytes")
    key = classify_aad(
        aad, credential=_credential(caller), operation="wrap", owner_id=body.owner_id
    )
    if key.kind == "probe" and dek != bytes(32):
        raise _forbidden()  # the probe proves the path, it never wraps a real value
    _admit(key)
    nonce = os.urandom(_WRAP_NONCE_LEN)
    wrapped = nonce + _AES.encrypt(nonce, dek, aad)
    # The AAD is validated and canonical (an id, Tier-0): safe to log, and the audit trail.
    logger.info(
        "wrap aad=%s caller=%s class=%s peer=%s",
        aad.decode("ascii"),
        caller,
        key.kind,
        request.client.host if request.client else "?",
    )
    return {"wrapped": base64.b64encode(wrapped).decode()}


@app.post("/unwrap")
def unwrap(body: UnwrapIn, request: Request, caller: str = Depends(_caller)) -> dict[str, str]:
    # DM_TNO_MODE=enforce refuses the ``family`` namespace only, in classify_aad (403
    # ``tno_enforce_forbids_family_dek``). TOTP secrets, Email-in address tokens, connector
    # credentials and the sensor probe are not family DEKs and keep unwrapping.
    raw = _b64(body.wrapped)
    aad = _decode_aad(body.aad)
    key = classify_aad(
        aad, credential=_credential(caller), operation="unwrap", owner_id=body.owner_id
    )
    peer = request.client.host if request.client else "?"
    if aad in _CANARIES:
        # Nothing legitimate reads a canary outside a master-key rewrap. Alert, then answer as
        # usual: a distinct response would tell the attacker which units to skip.
        with _spread_lock:
            _canary_alarms[caller] += 1
        logger.critical(
            "kms.alert canary aad=%s caller=%s peer=%s",
            aad.decode("ascii"),
            caller,
            peer,
        )
    _check_spread(caller, aad)
    # Admitted before AES: a correct AAD with a bad tag still spends its owner's operation.
    _admit(key)
    nonce, ciphertext = raw[:_WRAP_NONCE_LEN], raw[_WRAP_NONCE_LEN:]
    try:
        dek = _AES.decrypt(nonce, ciphertext, aad)
    except InvalidTag:
        # Either a corrupted wrap or an attempt to unwrap one family's DEK under another's
        # AAD. Both are worth seeing in the log.
        logger.warning("unwrap FAILED aad=%s caller=%s", aad.decode("ascii"), caller)
        # 400 is reserved for InvalidTag: the app's is_integrity_failure (and _dec_totp's
        # legacy fallback) read it as a real integrity failure. Structure is 422.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "unwrap failed") from None
    logger.info(
        "unwrap aad=%s caller=%s class=%s peer=%s", aad.decode("ascii"), caller, key.kind, peer
    )
    return {"dek": base64.b64encode(dek).decode()}


# ---------------------------------------------------------------------------
# TNO v3 Key-Hierarchy Coordinator (KHS) endpoints
# ---------------------------------------------------------------------------
_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_P256_A = _P256_P - 3
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_SQRT_EXP = (_P256_P + 1) // 4
_OPRF_SCALAR_DST = b"HashToScalar-OPRFV1-\x00-P256-SHA256"
_EPOCH_SIG_PREFIX = b"dm-grant-epoch-v1|"
_EPOCH_TTL_SECONDS = 3600


def _require_service_caller(caller: str) -> None:
    if caller == "probe":
        raise _forbidden()


def _p256_decompress(raw: bytes) -> tuple[int, int]:
    if len(raw) != 33 or raw[0] not in (0x02, 0x03):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid point")
    x = int.from_bytes(raw[1:], "big")
    if x >= _P256_P:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid point")
    rhs = (pow(x, 3, _P256_P) + _P256_A * x + _P256_B) % _P256_P
    y = 0 if rhs == 0 else pow(rhs, _SQRT_EXP, _P256_P)
    if (y * y) % _P256_P != rhs:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid point")
    if (y & 1) != (raw[0] & 1):
        y = _P256_P - y
    return (x, y)


def _p256_const_time_mul(k: int, raw_sec1: bytes) -> bytes:
    """Multiply SEC1 compressed P-256 point ``raw_sec1`` by ``k`` via OpenSSL constant-time ECDH."""
    scalar = k % _P256_N
    if scalar == 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid point")
    x1, y1 = _p256_decompress(raw_sec1)
    try:
        peer_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw_sec1)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid point") from None
    if scalar == 1:
        return raw_sec1
    if scalar == _P256_N - 1:
        return bytes([raw_sec1[0] ^ 1]) + raw_sec1[1:]
    x_q_bytes = ec.derive_private_key(scalar, ec.SECP256R1()).exchange(ec.ECDH(), peer_pub)
    x_r_bytes = ec.derive_private_key(scalar + 1, ec.SECP256R1()).exchange(ec.ECDH(), peer_pub)
    x_q = int.from_bytes(x_q_bytes, "big")
    x_r = int.from_bytes(x_r_bytes, "big")
    rhs = (pow(x_q, 3, _P256_P) + _P256_A * x_q + _P256_B) % _P256_P
    y_cand = pow(rhs, _SQRT_EXP, _P256_P)
    dx_inv = pow((x_q - x1) % _P256_P, _P256_P - 2, _P256_P)
    lam = ((y_cand - y1) * dx_inv) % _P256_P
    y_q = y_cand if (lam * lam - x_q - x1) % _P256_P == x_r else (_P256_P - y_cand) % _P256_P
    return bytes([0x03 if (y_q & 1) else 0x02]) + x_q_bytes


def _hash_to_scalar(seed: bytes, info: bytes) -> int:
    dst_prime = _OPRF_SCALAR_DST + bytes([len(_OPRF_SCALAR_DST)])
    z_pad = b"\x00" * 64
    counter = 0
    while True:
        msg = seed + struct.pack(">H", len(info)) + info + bytes([counter])
        b0 = hashlib.sha256(z_pad + msg + b"\x00\x30\x00" + dst_prime).digest()
        b1 = hashlib.sha256(b0 + b"\x01" + dst_prime).digest()
        b2 = hashlib.sha256(
            bytes(a ^ b for a, b in zip(b0, b1, strict=True)) + b"\x02" + dst_prime
        ).digest()
        s = int.from_bytes((b1 + b2)[:48], "big") % _P256_N
        if s != 0:
            return s
        counter += 1


class OprfEvaluateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_ref: str = Field(min_length=1, max_length=128)
    cred_version: int = Field(default=1, ge=1, le=1_000_000)
    blinded_element: str = Field(max_length=64)  # base64 of 33-byte SEC1 P-256 point
    client_eph_pub: str | None = Field(default=None, max_length=64)
    is_dummy: bool = False


class PubVaultMacIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: str = Field(max_length=36)
    key_epoch: int = Field(default=1, ge=1, le=65535)
    slot: int = Field(default=1, ge=0, le=255)
    pub_key: str | None = Field(default=None, max_length=1800)
    pub_vault: str | None = Field(default=None, max_length=1800)
    expected_mac: str | None = Field(default=None, max_length=64)


def _oprf_evaluate(body: OprfEvaluateIn) -> dict[str, str | None]:
    raw_blinded = _b64(body.blinded_element)
    raw_eph = _b64(body.client_eph_pub) if body.client_eph_pub is not None else None
    domain = b"dummy:" if body.is_dummy else b"user:"
    info = domain + body.user_ref.encode("utf-8") + f"|v={body.cred_version}".encode("ascii")
    oprf_scalar = _hash_to_scalar(_OPRF_MASTER_SEED, info)
    static_scalar = _hash_to_scalar(_OPAQUE_STATIC_SEED, info)
    evaluated = _p256_const_time_mul(oprf_scalar, raw_blinded)
    server_pub = (
        ec.derive_private_key(static_scalar, ec.SECP256R1())
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.CompressedPoint)
    )
    dh2_b64: str | None = None
    if raw_eph is not None:
        _p256_decompress(raw_eph)
        try:
            peer_eph = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw_eph)
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid point") from None
        dh2_bytes = ec.derive_private_key(static_scalar, ec.SECP256R1()).exchange(
            ec.ECDH(), peer_eph
        )
        dh2_b64 = base64.b64encode(dh2_bytes).decode()
    return {
        "evaluated_element": base64.b64encode(evaluated).decode(),
        "server_public_key": base64.b64encode(server_pub).decode(),
        "dh2": dh2_b64,
    }


@app.post("/oprf/evaluate")
def oprf_evaluate_endpoint(
    body: OprfEvaluateIn, caller: str = Depends(_caller)
) -> dict[str, str | None]:
    """Evaluate blinded OPRF element (and optional 3DH static share) without exporting scalars."""
    _require_service_caller(caller)
    oprf_owner = uuid.UUID(
        bytes=hmac.new(
            _OPRF_MASTER_SEED,
            b"oprf-budget:" + body.user_ref.encode("utf-8"),
            hashlib.sha256,
        ).digest()[:16]
    )
    _admit(BudgetKey("oprf", oprf_owner))
    return _oprf_evaluate(body)


_GRANT_SLOT_CACHE: dict[int, dict[str, str | int]] = {}
_EPOCH_CACHE_LOCK = threading.Lock()


def _epoch_slot(bucket: int) -> dict[str, str | int]:
    with _EPOCH_CACHE_LOCK:
        cached = _GRANT_SLOT_CACHE.get(bucket)
        if cached is not None:
            return cached
        seed = _hkdf32(_GRANT_EPOCH_ROOT, f"grant-epoch:{bucket}".encode("ascii"))
        kid = hashlib.sha256(b"grant-kid:" + seed).hexdigest()[:16]
        issued_at = bucket * _EPOCH_TTL_SECONDS
        expires_at = issued_at + _EPOCH_TTL_SECONDS * 2
        kp = xwing_keygen_derand(seed)
        try:
            pub = kp.public_key
        finally:
            kp.zeroize()
        msg = (
            _EPOCH_SIG_PREFIX
            + kid.encode("ascii")
            + struct.pack(">QQ", issued_at, expires_at)
            + pub
        )
        sig = _IDENTITY_SIGN_KEY.sign(msg)
        slot: dict[str, str | int] = {
            "kid": kid,
            "seed": base64.b64encode(seed).decode("ascii"),
            "issued_at": issued_at,
            "expires_at": expires_at,
            "public_key": base64.b64encode(pub).decode("ascii"),
            "issuer_public_key": base64.b64encode(_IDENTITY_PUB_BYTES).decode("ascii"),
            "signature": base64.b64encode(sig).decode("ascii"),
        }
        for stale in [b for b in _GRANT_SLOT_CACHE if b < bucket - 1]:
            _GRANT_SLOT_CACHE.pop(stale, None)
        _GRANT_SLOT_CACHE[bucket] = slot
        return slot


@app.get("/grant-epochs")
def get_grant_epochs(caller: str = Depends(_caller)) -> dict[str, Any]:
    """Return cluster-shared RAM-derived pre-signed X-Wing grant epochs (current + previous)."""
    _require_service_caller(caller)
    bucket = int(time.time() // _EPOCH_TTL_SECONDS)
    return {
        "current": _epoch_slot(bucket),
        "previous": _epoch_slot(bucket - 1),
        "issuer_public_key": base64.b64encode(_IDENTITY_PUB_BYTES).decode("ascii"),
    }


def compute_pub_vault_mac(
    family_id: uuid.UUID,
    key_epoch: int,
    slot: int,
    pub_key: bytes,
) -> bytes:
    """Compute the ``Server_Seal_Key`` HMAC over ``(family_id, key_epoch, slot, pub_key)``."""
    msg = (
        b"pub_vault|"
        + family_id.bytes
        + int(key_epoch).to_bytes(2, "big")
        + bytes([int(slot)])
        + pub_key
    )
    return hmac.new(_PUB_VAULT_MAC_KEY, msg, hashlib.sha256).digest()


@app.post("/pub-vault/mac")
def pub_vault_mac_endpoint(
    body: PubVaultMacIn, caller: str = Depends(_caller)
) -> dict[str, str | bool]:
    """Compute or verify the Server_Seal_Key MAC authenticating ``FamilyKey.pub_vault``."""
    _require_service_caller(caller)
    fam_uuid = _canonical_uuid(body.family_id)
    raw_b64 = body.pub_key if body.pub_key is not None else body.pub_vault
    if fam_uuid is None or raw_b64 is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request")
    _admit(BudgetKey("family", fam_uuid))
    pv = _b64(raw_b64)
    if len(pv) != 1216:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request")
    mac = compute_pub_vault_mac(fam_uuid, body.key_epoch, body.slot, pv)
    if body.expected_mac is not None:
        expected = _b64(body.expected_mac)
        return {"valid": hmac.compare_digest(mac, expected)}
    return {"mac": base64.b64encode(mac).decode("ascii"), "valid": True}


_WORKER_EPOCH_TTL_SECONDS = 7200
_WORKER_SEED_CACHE: dict[int, bytearray] = {}
_WORKER_SLOT_CACHE: dict[int, dict[str, str | int]] = {}
_WORKER_PUB_SLOT_CACHE: dict[int, dict[str, str | int]] = {}


def _zeroize_bytes(buf: bytearray) -> None:
    for i in range(len(buf)):
        buf[i] = 0


def _ensure_worker_epoch_locked(bucket: int) -> tuple[dict[str, str | int], dict[str, str | int]]:
    cached_slot = _WORKER_SLOT_CACHE.get(bucket)
    cached_pub = _WORKER_PUB_SLOT_CACHE.get(bucket)
    if cached_slot is not None and cached_pub is not None:
        return cached_slot, cached_pub
    # Independent 32B CSPRNG seed per epoch (never deterministically derived from a master seed)
    # so compromising a later epoch cannot recover expired worker epochs.
    seed_buf = bytearray(os.urandom(32))
    seed_bytes = bytes(seed_buf)
    kid = hashlib.sha256(b"worker-kid:" + seed_bytes).hexdigest()[:16]
    issued_at = bucket * _WORKER_EPOCH_TTL_SECONDS
    expires_at = issued_at + _WORKER_EPOCH_TTL_SECONDS * 2
    kp = xwing_keygen_derand(seed_bytes)
    try:
        pub_b64 = base64.b64encode(kp.public_key).decode("ascii")
    finally:
        kp.zeroize()
    slot: dict[str, str | int] = {
        "kid": kid,
        "seed": base64.b64encode(seed_bytes).decode("ascii"),
        "issued_at": issued_at,
        "expires_at": expires_at,
    }
    pub_slot: dict[str, str | int] = {
        "kid": kid,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "public_key": pub_b64,
    }
    for stale in [b for b in list(_WORKER_SEED_CACHE) if b < bucket - 1]:
        old_seed = _WORKER_SEED_CACHE.pop(stale, None)
        if old_seed is not None:
            _zeroize_bytes(old_seed)
        _WORKER_SLOT_CACHE.pop(stale, None)
        _WORKER_PUB_SLOT_CACHE.pop(stale, None)
    _WORKER_SEED_CACHE[bucket] = seed_buf
    _WORKER_SLOT_CACHE[bucket] = slot
    _WORKER_PUB_SLOT_CACHE[bucket] = pub_slot
    return slot, pub_slot


def _worker_epoch_slot(bucket: int) -> dict[str, str | int]:
    with _EPOCH_CACHE_LOCK:
        slot, _ = _ensure_worker_epoch_locked(bucket)
        return slot


@app.get("/worker-epochs")
def get_worker_epochs(caller: str = Depends(_caller)) -> dict[str, Any]:
    """Return cluster RAM worker epoch seeds, to the ``worker`` caller only.

    ``app`` is the single shared token of a deployment without ``DM_KMS_WORKER_TOKEN``, which
    is also the internet-facing api's token, so it gets the public half only
    (``/worker-epochs/public``). Worker tickets therefore need the split worker token.
    """
    if caller != "worker":
        raise _forbidden()
    bucket = int(time.time() // _WORKER_EPOCH_TTL_SECONDS)
    return {
        "current": _worker_epoch_slot(bucket),
        "previous": _worker_epoch_slot(bucket - 1),
    }


@app.get("/worker-epochs/public")
def get_worker_epoch_public(caller: str = Depends(_caller)) -> dict[str, str | int]:
    """Return ``Pub_Worker_Epoch`` for ``api`` sealing without exposing worker private seeds."""
    _require_service_caller(caller)
    bucket = int(time.time() // _WORKER_EPOCH_TTL_SECONDS)
    with _EPOCH_CACHE_LOCK:
        _, pub_slot = _ensure_worker_epoch_locked(bucket)
        return pub_slot
