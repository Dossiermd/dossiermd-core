"""DossierMD isolated 72-hour recovery escrow HSM (``recovery-hsm``).

Why this is a separate service from ``api`` and ``kms``:
* Holds ``Priv_Recovery`` (X-Wing private key) and an independent SQLite timer ledger.
* Stamps ``requested_at`` from its OWN clock — an attacker with ``api`` RCE + full Postgres
  write access CANNOT backdate ``password_reset_holds.release_at`` to bypass the 72-hour hold.
* Escrows **Tier-1 only** (``DK_Standard[32] || Priv_Vault_Seed[32]`` = 64 bytes) inside an
  owner- and email-bound v4 blob (``1,286`` bytes). ``DK_Private``, ``Priv_Vault_Private`` and
  ``VK_Journal`` are never escrowed.
* Verifies every v4 blob's magic, ``family_id``, ``owner_user_id``, and ``contact_hash`` at hold
  creation and stores the accepted blobs with the hold so release can never be fed swapped blobs.
* On release after ``now >= release_at``, re-encapsulates the 64-byte Tier-1 bundle directly to
  the client's X-Wing public key ``pub_client_rec`` so plaintext keys NEVER pass through ``api``
  RAM even during recovery. Release is repeatable until the hold is cancelled: every answer is
  sealed to the same ``pub_client_rec``, so a third party calling first gains nothing and
  costs the owner nothing.
* On a real deployment (production/staging, or any seed and token other than the published
  development pair) a hold releases only after its last ("24 hours left") warning was
  delivered; a hold whose warnings could not be sent waits (``_warnings_delivered``).
* Cancellation is strictly ``POST``-only (immune to SafeLinks / email link prefetchers) and
  reachable directly via ``POST /public/holds/cancel`` / ``POST /public/breakglass/veto``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import smtplib
import sqlite3
import ssl
import struct
import threading
import time
import unicodedata
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from email.message import EmailMessage
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

try:
    from app.security.xwing import (
        XWING_CT_LEN,
        XWING_PK_LEN,
        XWingKeyPair,
        validate_xwing_public_key,
        xwing_decaps,
        xwing_encaps,
        xwing_encaps_derand,
        xwing_keygen_derand,
    )
except ImportError:  # pragma: no cover - standalone container layout
    from recovery_hsm.xwing import (  # type: ignore[import-not-found,no-redef]
        XWING_CT_LEN,
        XWING_PK_LEN,
        XWingKeyPair,
        validate_xwing_public_key,
        xwing_decaps,
        xwing_encaps,
        xwing_encaps_derand,
        xwing_keygen_derand,
    )

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("recovery_hsm")

HOLD_SECONDS = 72 * 3600

# Twin of app/config.py ``environment``: an unknown value (a typo such as "prod") refuses to
# start rather than silently skipping the production checks.
if (os.getenv("DM_ENVIRONMENT") or "development").strip().lower() not in (
    "development",
    "test",
    "staging",
    "production",
):
    raise RuntimeError("DM_ENVIRONMENT must be development, test, staging or production")
TIER1_BUNDLE_LEN = 64  # dk_standard(32) || priv_vault_seed(32)
ESCROW_V4_MAGIC = b"DMRE\x04\x00"
ESCROW_V4_PT_LEN = 6 + 16 + 16 + 32 + 4 + TIER1_BUNDLE_LEN  # 138 bytes
ESCROW_V4_BLOB_LEN = XWING_CT_LEN + 12 + ESCROW_V4_PT_LEN + 16  # 1,286 bytes
ESCROW_BLOB_LEN = ESCROW_V4_BLOB_LEN
RELEASE_V4_BLOB_LEN = XWING_CT_LEN + 12 + TIER1_BUNDLE_LEN + 16  # 1,212 bytes

BREAKGLASS_V4_MAGIC = b"DMBG\x04\x00"
BREAKGLASS_V4_PT_LEN = 6 + 16 + 16 + 32 + 4 + 32  # 106 bytes
BREAKGLASS_V4_BLOB_LEN = XWING_CT_LEN + 12 + BREAKGLASS_V4_PT_LEN + 16  # 1,254 bytes
# v5 (ADR-0061): the same binding header plus the grant's key epoch, ahead of Share B. The
# share now protects only the emergency-copy key; v4 grants stay accepted beside it.
BREAKGLASS_V5_MAGIC = b"DMBG\x05\x00"
BREAKGLASS_V5_PT_LEN = 6 + 16 + 16 + 32 + 4 + 4 + 32  # 110 bytes
BREAKGLASS_V5_BLOB_LEN = XWING_CT_LEN + 12 + BREAKGLASS_V5_PT_LEN + 16  # 1,258 bytes

_MAX_BODY_BYTES = 256 * 1024  # 256 KiB cap (50 wrapped families is ~100 KiB)
_DEFAULT_DB_PATH = "/data/recovery-hsm.sqlite3"
_PUBLIC_RL_WINDOW_S = 60.0
_PUBLIC_RL_IP_CAP = 20
_PUBLIC_RL_ID_CAP = 10
# The limiter lives in memory and anyone can add keys to it, so it is swept and capped:
# past this many keys the least recently counted one is dropped.
_PUBLIC_RL_MAX_KEYS = 10_000
_WARNING_INTERVAL_S = 60.0
# A closed hold (cancelled, or released: the api's grant lives one hour) keeps its row, with the
# owner's address and the wrapped bundles, for one day so a late cancel link still answers; an
# open hold nobody finished is dropped seven days after its release time (the api prunes its
# own row then too). ``_purge_finished_holds`` runs with the warning loop.
_CLOSED_HOLD_PURGE_S = 24 * 3600
_EXPIRED_HOLD_PURGE_S = 7 * 24 * 3600
# A released emergency hold's key share is needed as long as its link can be replaced, which is up
# to 365 days. After this, or at once after a veto, the share is swapped for its hash. The row
# stays: a veto is final for the share it answered.
_BREAKGLASS_SHARE_PURGE_S = 400 * 24 * 3600
_SHARE_HASH_LEN = hashlib.sha256().digest_size
# A hold starts before the app has saved its request, so the app is not asked about a new one yet.
_BREAKGLASS_SETTLE_S = 3600
# docker-compose.yml's fallback seed. It is public, so the key it derives protects nothing.
_DEV_SEED = bytes(range(1, 33))


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(val: str) -> bytes:
    pad = "=" * ((4 - (len(val) % 4)) % 4)
    return base64.urlsafe_b64decode((val + pad).encode("ascii"))


def recovery_contact_hash(email: str) -> bytes:
    """Canonical contact hash bound into v4 recovery escrow and break-glass blobs."""
    norm = unicodedata.normalize("NFKC", email.strip().lower()).encode("utf-8")
    return hashlib.sha256(b"dm-recovery-contact-v1|" + norm).digest()


def warning_address(email: str) -> str:
    """The one address a hold's warnings go to, and the one its contact hash covers. The hash
    folds the address (NFKC); a warning must reach exactly that folded address, so an address
    that folding would change, or one with a control character, is refused (422)."""
    addr = email.strip().lower()
    if unicodedata.normalize("NFKC", addr) != addr or any(
        ord(ch) < 0x20 or ord(ch) == 0x7F for ch in addr
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid email")
    return addr


class _BodyCap:
    """Refuse request bodies exceeding 256 KiB before buffering."""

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
        if declared.isdigit() and (len(declared) > 6 or int(declared) > _MAX_BODY_BYTES):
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


def seal_tier1_to_recovery(
    pub_recovery: bytes,
    *,
    family_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    email: str,
    dk_standard: bytes,
    priv_vault_seed: bytes,
    min_delay_seconds: int = HOLD_SECONDS,
    _det_eseed: bytes | None = None,
    _det_nonce: bytes | None = None,
) -> bytes:
    """Client-side / test helper: X-Wing v4 seal Tier-1 keys (138B pt -> 1,286B blob)."""
    if len(pub_recovery) != XWING_PK_LEN:
        raise ValueError("invalid Pub_Recovery length")
    if len(dk_standard) != 32 or len(priv_vault_seed) != 32:
        raise ValueError("Tier-1 escrow expects 32B dk_standard + 32B priv_vault_seed")
    if not (0 <= min_delay_seconds <= 0xFFFFFFFF):
        raise ValueError("min_delay_seconds out of u32 range")
    fid_str = str(family_id).lower()
    uid_str = str(owner_user_id).lower()
    plaintext = (
        ESCROW_V4_MAGIC
        + family_id.bytes
        + owner_user_id.bytes
        + recovery_contact_hash(email)
        + struct.pack(">I", min_delay_seconds)
        + dk_standard
        + priv_vault_seed
    )
    if _det_eseed is not None:
        ct, ss = xwing_encaps_derand(pub_recovery, _det_eseed)
    else:
        ct, ss = xwing_encaps(pub_recovery)
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"dm-recovery-escrow-v4|{fid_str}".encode(),
    ).derive(ss)
    nonce = _det_nonce if _det_nonce is not None else os.urandom(12)
    aad = f"recovery-hsm:v4:{fid_str}:{uid_str}".encode()
    return ct + nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def unseal_tier1_from_recovery_release(
    client_rec_kp: XWingKeyPair, *, family_id: uuid.UUID, hold_id: str, sealed_bundle: bytes
) -> tuple[bytes, bytes]:
    """Client-side helper: open the re-encapsulated Tier-1 bundle returned after 72h."""
    if len(sealed_bundle) != RELEASE_V4_BLOB_LEN:
        raise ValueError("invalid released recovery bundle length")
    ct = sealed_bundle[:XWING_CT_LEN]
    nonce = sealed_bundle[XWING_CT_LEN : XWING_CT_LEN + 12]
    body = sealed_bundle[XWING_CT_LEN + 12 :]
    ss = xwing_decaps(ct, client_rec_kp)
    fid_str = str(family_id).lower()
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"dm-recovery-release-v4|{fid_str}|{hold_id}".encode(),
    ).derive(ss)
    aad = f"recovery-release:v4:{fid_str}:{hold_id}".encode()
    pt = AESGCM(key).decrypt(nonce, body, aad)
    return pt[:32], pt[32:]


def _published_dev_pair(seed: bytes, service_token: str) -> bool:
    """True only for the untouched development stack: the published seed AND the published
    ``dev-only`` token. Any other pair means an operator switched the feature on for real."""
    return hmac.compare_digest(seed, _DEV_SEED) and service_token.startswith("dev-only")


class RecoveryHsmState:
    """Isolated runtime state (keypair, SQLite ledger, injectable clock for unit tests)."""

    def __init__(
        self,
        *,
        seed: bytes,
        service_token: str,
        db_path: str = _DEFAULT_DB_PATH,
        clock: Any = time.time,
    ) -> None:
        if len(seed) != 32:
            raise RuntimeError("DM_RECOVERY_HSM_SEED must be 32 bytes")
        if len(service_token) < 32:
            raise RuntimeError("DM_RECOVERY_HSM_TOKEN must be at least 32 characters")
        env = (os.getenv("DM_ENVIRONMENT") or "").strip().lower()
        is_memory_db = (
            not db_path.strip() or db_path == ":memory:" or db_path.startswith("file::memory:")
        )
        if hmac.compare_digest(seed, _DEV_SEED) and (
            env in ("production", "staging") or not _published_dev_pair(seed, service_token)
        ):
            # Anyone can derive Priv_Recovery from the published seed. It is accepted only
            # beside the published development token, which production/staging refuse below.
            raise RuntimeError(
                "DM_RECOVERY_HSM_SEED is the published development seed; generate one with: "
                'python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"'
            )
        if env in ("production", "staging"):
            if is_memory_db:
                raise RuntimeError(
                    "DM_RECOVERY_HSM_DB_PATH must be a persistent file path in production/staging"
                )
            if service_token.startswith("dev-only"):
                raise RuntimeError(
                    "DM_RECOVERY_HSM_TOKEN must not use the dev-only default in production/staging"
                )
        # Anything but the published development pair is a real deployment, whatever
        # DM_ENVIRONMENT says: its holds need delivered warnings (``_delivery_required``).
        self.real_secrets = not _published_dev_pair(seed, service_token)
        self.keypair = xwing_keygen_derand(seed)
        self.token_bytes = service_token.encode("utf-8")
        self.clock = clock
        self.lock = threading.Lock()
        self._public_rl: dict[str, list[float]] = {}
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if not is_memory_db:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("PRAGMA secure_delete=ON")
            self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS recovery_holds (
                hold_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                email TEXT NOT NULL,
                pub_client_rec BLOB NOT NULL,
                blobs_json TEXT NOT NULL,
                cancel_token_hash BLOB NOT NULL,
                requested_at INTEGER NOT NULL,
                release_at INTEGER NOT NULL,
                day1_warned INTEGER NOT NULL DEFAULT 0,
                day2_warned INTEGER NOT NULL DEFAULT 0,
                cancelled_at INTEGER,
                cancel_reason TEXT,
                released_at INTEGER
            )
            """
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_recovery_holds_user ON recovery_holds(user_id)"
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS breakglass_holds (
                request_id TEXT PRIMARY KEY,
                grant_id TEXT NOT NULL,
                wrapped_share_b BLOB NOT NULL,
                cancel_token_hash BLOB NOT NULL,
                delay_seconds INTEGER NOT NULL,
                requested_at INTEGER NOT NULL,
                release_at INTEGER NOT NULL,
                vetoed_at INTEGER,
                released_at INTEGER,
                epoch INTEGER
            )
            """
        )
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(breakglass_holds)")}
        if "epoch" not in columns:  # a store created before the v5 frame
            self.conn.execute("ALTER TABLE breakglass_holds ADD COLUMN epoch INTEGER")
        if "owner_email" in columns:  # needed only for the warning that starts a hold
            self.conn.execute("ALTER TABLE breakglass_holds DROP COLUMN owner_email")
            self.conn.commit()
            self.conn.execute("VACUUM")  # the file keeps old values until it is rewritten
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_breakglass_holds_grant ON breakglass_holds(grant_id)"
        )
        self.conn.commit()

    def now(self) -> int:
        return int(self.clock())

    def check_public_rate_limit(self, key: str, cap: int) -> None:
        """Count one FAILED public attempt against ``key``; 429 once ``cap`` is reached.

        Only failures are counted. Behind a reverse proxy every caller shares one peer
        address, and a limiter that also refused valid links would let anyone lock an
        owner out of cancelling. The token is 256 random bits, so a guesser gains nothing
        from being allowed to keep failing.
        """
        now_f = float(self.clock())
        cutoff = now_f - _PUBLIC_RL_WINDOW_S
        with self.lock:
            hits = [t for t in self._public_rl.pop(key, []) if t > cutoff]
            if len(hits) >= cap:
                self._public_rl[key] = hits
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    "too many requests; try again later",
                    headers={"Retry-After": "60"},
                )
            hits.append(now_f)
            if len(self._public_rl) >= _PUBLIC_RL_MAX_KEYS:
                self._public_rl = {k: v for k, v in self._public_rl.items() if v[-1] > cutoff}
            while len(self._public_rl) >= _PUBLIC_RL_MAX_KEYS:
                # Keys are kept in the order they were last counted: the first is the oldest.
                del self._public_rl[next(iter(self._public_rl))]
            self._public_rl[key] = hits


def _public_rl_id(value: str) -> str | None:
    """A link's id as a limiter key: the canonical UUID, or None for anything else (the
    per-address limit still counts it), so junk ids cannot each claim a key of their own."""
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _decode_seed(raw: str) -> bytes:
    text = raw.strip()
    if not text:
        raise RuntimeError("DM_RECOVERY_HSM_SEED is required")
    for dec in (base64.b64decode, bytes.fromhex):
        try:
            b = dec(text)
        except Exception:  # noqa: BLE001, S112
            continue
        if len(b) == 32:
            return b
    raise RuntimeError("DM_RECOVERY_HSM_SEED must decode to 32 bytes")


class WarningUndelivered(Exception):
    """A warning email did not leave this service. ``reason`` is a fixed word, never an address."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _delivery_required(st: RecoveryHsmState) -> bool:
    """A real deployment never starts a hold on an undelivered first warning, and never
    releases one whose "24 hours left" warning was not delivered (``_warnings_delivered``).
    Real means production/staging, or any stack not on the published development seed and
    token pair (a self-hoster's compose defaults DM_ENVIRONMENT to development)."""
    env = (os.getenv("DM_ENVIRONMENT") or "").strip().lower()
    return env in ("production", "staging") or st.real_secrets


def _send_direct_warning(to_email: str, subject: str, body: str) -> None:
    """Send one warning over this service's own SMTP connection, or raise ``WarningUndelivered``.

    Reads the same ``DM_SMTP_*`` / ``DM_EMAIL_FROM`` names as the application, so one ``.env``
    configures both.
    """
    smtp_host = (os.getenv("DM_SMTP_HOST") or "").strip()
    if not smtp_host:
        raise WarningUndelivered("smtp_not_configured")
    smtp_port = int(os.getenv("DM_SMTP_PORT") or "587")
    use_tls = (os.getenv("DM_SMTP_USE_TLS") or "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    smtp_user = (os.getenv("DM_SMTP_USERNAME") or "").strip()
    smtp_password = os.getenv("DM_SMTP_PASSWORD") or ""
    sender = (os.getenv("DM_EMAIL_FROM") or "security@dossiermd.local").strip()
    try:
        # Inside the ``try``: a header the email library refuses (a malformed stored address)
        # is an undelivered warning like any other, never an exception that escapes.
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(smtp_host, smtp_port, timeout=5.0) as smtp:
            smtp.ehlo()
            if use_tls:
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            if smtp_user:
                smtp.login(smtp_user, smtp_password)
            smtp.send_message(msg)
    except Exception:  # noqa: BLE001
        logger.warning("recovery_hsm.smtp_warning_failed")
        raise WarningUndelivered("smtp_send_failed") from None


def _deliver_first_warning(st: RecoveryHsmState, to_email: str, subject: str, body: str) -> None:
    """Send the warning that opens a hold, BEFORE the hold is written.

    On a real deployment (``_delivery_required``) an undelivered warning refuses the hold (503
    ``recovery_warning_undeliverable``), so no row exists that the owner was never told
    about. On the published development pair the hold proceeds, as that stack has no relay.
    """
    try:
        _send_direct_warning(to_email, subject, body)
    except WarningUndelivered as exc:
        if _delivery_required(st):
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                {
                    "code": "recovery_warning_undeliverable",
                    "message": "The warning email could not be sent, so no hold was started.",
                },
            ) from None
        logger.warning("recovery_hsm.first_warning_not_sent reason=%s", exc.reason)


def _warnings_delivered(st: RecoveryHsmState, day2_warned: int) -> bool:
    """True when the hold may release as far as the owner's warnings go. On a real deployment
    the "24 hours left" warning must have been delivered (a failed send is retried by the
    tick and the release waits for it). The development pair may have no relay at all."""
    return bool(day2_warned) or not _delivery_required(st)


def _utc_text(epoch: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(epoch)))


def _web_base_url() -> str:
    return (os.getenv("DM_WEB_BASE_URL") or "").strip().rstrip("/")


class WrappedFamilyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: str = Field(max_length=36)
    recovery_hsm_wrapped: str = Field(max_length=2400)


class CreateHoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(max_length=36)
    email: str = Field(min_length=3, max_length=320)
    pub_client_rec: str = Field(max_length=1800)  # base64 of 1,216B X-Wing pk
    families: list[WrappedFamilyIn] = Field(min_length=1, max_length=50)
    # A RELEASED hold has handed its keys to a device that may still be finishing the reset.
    # A new hold replaces a released hold only when the api names it here (its grant is
    # gone); any other open released hold refuses the create (409), checked atomically.
    supersede_released_hold_id: str | None = Field(default=None, max_length=36)


class ValidateEscrowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(max_length=36)
    email: str = Field(min_length=3, max_length=320)
    families: list[WrappedFamilyIn] = Field(min_length=1, max_length=50)


class CancelHoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A fixed word from the api (it lands in this service's log and database), never free text.
    reason: str = Field(default="owner_cancelled", pattern=r"^[a-z0-9_:-]{1,64}$")


class PublicCancelHoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hold_id: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


class ReleaseHoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_user_id: str = Field(min_length=1, max_length=64)


class BreakglassStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=36, max_length=36)
    grant_id: str = Field(min_length=36, max_length=36)
    wrapped_share_b: str = Field(max_length=2400)
    owner_email: str = Field(min_length=3, max_length=320)
    # Present for a v5 Share B (ADR-0061): the key epoch it is bound to, part of its AAD.
    epoch: int | None = Field(default=None, ge=1, le=2**31 - 1)
    # Present for a v5 Share B: the login the api vouches for (the one whose address it
    # sends), checked against the frame's owner id.
    owner_user_id: str | None = Field(default=None, min_length=36, max_length=36)


class BreakglassReleaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grant_id: str = Field(min_length=36, max_length=36)


class PublicVetoBreakglassIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


def _parse_uuid(value: str, field_name: str = "uuid") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}") from exc


def _parse_b64(value: str, field_name: str = "base64") -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}") from exc


def _unseal_escrow_v4(
    st: RecoveryHsmState,
    *,
    wrapped: bytes,
    expected_family_id: uuid.UUID,
    expected_user_id: uuid.UUID,
    expected_contact_hash: bytes | None = None,
) -> tuple[int, bytearray]:
    """Unseal and verify a v4 recovery escrow blob -> ``(min_delay_seconds, tier1_pt[64])``."""
    if len(wrapped) != ESCROW_V4_BLOB_LEN:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid escrow blob")
    fid_str = str(expected_family_id).lower()
    uid_str = str(expected_user_id).lower()
    ct = wrapped[:XWING_CT_LEN]
    nonce = wrapped[XWING_CT_LEN : XWING_CT_LEN + 12]
    ciphertext = wrapped[XWING_CT_LEN + 12 :]
    ss_in = xwing_decaps(ct, st.keypair)
    key_in = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"dm-recovery-escrow-v4|{fid_str}".encode(),
    ).derive(ss_in)
    aad_in = f"recovery-hsm:v4:{fid_str}:{uid_str}".encode()
    try:
        pt = bytearray(AESGCM(key_in).decrypt(nonce, ciphertext, aad_in))
    except InvalidTag:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid escrow blob") from None
    try:
        if len(pt) != ESCROW_V4_PT_LEN or bytes(pt[:6]) != ESCROW_V4_MAGIC:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid escrow blob")
        if bytes(pt[6:22]) != expected_family_id.bytes:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "escrow family_id mismatch")
        if bytes(pt[22:38]) != expected_user_id.bytes:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "escrow owner mismatch")
        if expected_contact_hash is not None and not hmac.compare_digest(
            bytes(pt[38:70]), expected_contact_hash
        ):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "escrow contact_hash mismatch"
            )
        (min_delay_seconds,) = struct.unpack(">I", bytes(pt[70:74]))
        tier1_pt = bytearray(pt[74:138])
        return min_delay_seconds, tier1_pt
    finally:
        pt[:] = b"\x00" * len(pt)


def _unseal_breakglass_v4(
    st: RecoveryHsmState,
    *,
    wrapped: bytes,
    expected_grant_id: uuid.UUID,
    expected_contact_hash: bytes | None = None,
    epoch: int | None = None,
    expected_owner_id: uuid.UUID | None = None,
) -> tuple[int, bytearray]:
    """Unseal and verify a break-glass Share B blob -> ``(min_delay_seconds, share_b[32])``.

    v4 when ``epoch`` is None; v5 (ADR-0061) when it is given, whose AAD and frame both carry
    the epoch, which must match."""
    v5 = epoch is not None
    if len(wrapped) != (BREAKGLASS_V5_BLOB_LEN if v5 else BREAKGLASS_V4_BLOB_LEN):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid wrapped_share_b")
    gid_str = str(expected_grant_id).lower()
    ct = wrapped[:XWING_CT_LEN]
    nonce = wrapped[XWING_CT_LEN : XWING_CT_LEN + 12]
    enc = wrapped[XWING_CT_LEN + 12 :]
    ss = xwing_decaps(ct, st.keypair)
    aad = (f"dm-bg-share-b-v5|{gid_str}|{epoch}" if v5 else f"dm-bg-share-b-v4|{gid_str}").encode(
        "ascii"
    )
    wrap_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-xwing-keywrap-v3|" + aad,
    ).derive(ss)
    try:
        pt = bytearray(AESGCM(wrap_key).decrypt(nonce, enc, aad))
    except InvalidTag:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid wrapped_share_b"
        ) from None
    try:
        expected_len, magic = (
            (BREAKGLASS_V5_PT_LEN, BREAKGLASS_V5_MAGIC)
            if v5
            else (BREAKGLASS_V4_PT_LEN, BREAKGLASS_V4_MAGIC)
        )
        if len(pt) != expected_len or bytes(pt[:6]) != magic:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid wrapped_share_b")
        if bytes(pt[6:22]) != expected_grant_id.bytes:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "breakglass grant_id mismatch"
            )
        if expected_contact_hash is not None and not hmac.compare_digest(
            bytes(pt[38:70]), expected_contact_hash
        ):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "breakglass contact_hash mismatch"
            )
        if expected_owner_id is not None and not hmac.compare_digest(
            bytes(pt[22:38]), expected_owner_id.bytes
        ):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "breakglass owner_id mismatch"
            )
        (min_delay_seconds,) = struct.unpack(">I", bytes(pt[70:74]))
        if v5:
            (framed_epoch,) = struct.unpack(">I", bytes(pt[74:78]))
            if framed_epoch != epoch:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "breakglass epoch mismatch"
                )
            return min_delay_seconds, bytearray(pt[78:110])
        share_b = bytearray(pt[74:106])
        return min_delay_seconds, share_b
    finally:
        pt[:] = b"\x00" * len(pt)


def _run_tick_warnings(st: RecoveryHsmState) -> int:
    """Send the day-1/day-2 warnings that are due; return how many were delivered.

    A warning is marked sent only after it was delivered, so a failed send is retried on the
    next tick, and an unexpected failure for one hold never stops the others. The one exception
    is the published development pair with no SMTP relay at all, where nothing can ever be
    delivered and retrying would only log.
    """
    # (hold_id, columns to mark, email, subject, body)
    due: list[tuple[str, str, str, str, str]] = []
    with st.lock:
        now = st.now()
        rows = st.conn.execute(
            """
            SELECT hold_id, email, requested_at, release_at, day1_warned, day2_warned
            FROM recovery_holds
            WHERE cancelled_at IS NULL AND released_at IS NULL
            """
        ).fetchall()
    for hold_id, email, requested_at, release_at, d1, d2 in rows:
        elapsed = now - int(requested_at)
        msg_body = (
            "Someone started a 72-hour recovery of your DossierMD account using the reset "
            "link sent to this address. Unless it is cancelled, on "
            f"{_utc_text(release_at)} your family encryption keys will be released to the "
            "device that asked, and that device can then set a new password.\n\n"
            "If this wasn't you, cancel it now: open the cancel link in the first email we "
            "sent about this recovery, or sign in and cancel the waiting reset from the banner "
            "on the Security page."
        )
        if elapsed >= 48 * 3600 and not d2:
            # Also covers a day-1 warning that never went out: the later one replaces it.
            due.append(
                (
                    hold_id,
                    "day1_warned = 1, day2_warned = 1",
                    email,
                    "24 hours left before DossierMD vault recovery completes",
                    msg_body,
                )
            )
        elif elapsed >= 24 * 3600 and not d1:
            due.append(
                (
                    hold_id,
                    "day1_warned = 1",
                    email,
                    "48 hours left before DossierMD vault recovery completes",
                    msg_body,
                )
            )
    delivered = 0
    for hold_id, columns, to_email, subject, msg_body in due:
        try:
            _send_direct_warning(to_email, subject, msg_body)
        except WarningUndelivered as exc:
            if _delivery_required(st) or exc.reason != "smtp_not_configured":
                logger.warning(
                    "recovery_hsm.warning_retry_next_tick hold_id=%s reason=%s",
                    hold_id,
                    exc.reason,
                )
                continue
        except Exception as exc:  # noqa: BLE001 - one hold never stops the others' warnings
            # The exception class only: its text could carry the address.
            logger.warning(
                "recovery_hsm.warning_retry_next_tick hold_id=%s error=%s",
                hold_id,
                type(exc).__name__,
            )
            continue
        else:
            delivered += 1
        with st.lock:
            # Semgrep: columns is one of two fixed strings; hold_id is bound.
            # nosemgrep: sqlalchemy-execute-raw-query
            st.conn.execute(
                f"UPDATE recovery_holds SET {columns} WHERE hold_id = ?",  # noqa: S608 - fixed text
                (hold_id,),
            )
            st.conn.commit()
    return delivered


def _drop_breakglass_shares(st: RecoveryHsmState, condition: str, value: int | str) -> int:
    """Swap the key share of the matching emergency holds for its hash. The caller holds the
    lock and commits."""
    rows = st.conn.execute(
        "SELECT request_id, wrapped_share_b FROM breakglass_holds "  # noqa: S608 (fixed text)
        f"WHERE length(wrapped_share_b) > ? AND ({condition})",
        (_SHARE_HASH_LEN, value),
    ).fetchall()
    for row in rows:
        st.conn.execute(
            "UPDATE breakglass_holds SET wrapped_share_b = ? WHERE request_id = ?",
            (hashlib.sha256(row["wrapped_share_b"]).digest(), row["request_id"]),
        )
    return len(rows)


def _purge_finished_holds(st: RecoveryHsmState) -> int:
    """Delete holds that can no longer do anything: cancelled or released more than
    ``_CLOSED_HOLD_PURGE_S`` ago, or past ``release_at`` by ``_EXPIRED_HOLD_PURGE_S``.
    An emergency hold keeps its row but loses its key share once vetoed, or
    ``_BREAKGLASS_SHARE_PURGE_S`` after its last release.
    Returns how many holds were deleted or emptied."""
    with st.lock:
        now = st.now()
        cur = st.conn.execute(
            """
            DELETE FROM recovery_holds
            WHERE (cancelled_at IS NOT NULL AND cancelled_at <= ?)
               OR (released_at IS NOT NULL AND released_at <= ?)
               OR release_at <= ?
            """,
            (now - _CLOSED_HOLD_PURGE_S, now - _CLOSED_HOLD_PURGE_S, now - _EXPIRED_HOLD_PURGE_S),
        )
        purged = int(cur.rowcount or 0)
        purged += _drop_breakglass_shares(
            st,
            "vetoed_at IS NOT NULL OR released_at <= ?",
            now - _BREAKGLASS_SHARE_PURGE_S,
        )
        st.conn.commit()
        if purged:  # the log file still holds the old values until it is emptied
            st.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    if purged:
        logger.info("recovery_hsm.holds_purged count=%d", purged)
    return purged


def create_recovery_hsm_app(state: RecoveryHsmState | None = None) -> FastAPI:
    def _disabled() -> bool:
        """Off until configured: with neither a seed nor a token in the environment the service
        starts, reports ``disabled`` on /health and answers every other path with 503. A
        default install runs this container without the optional feature, so it must not
        crash-loop. Half a configuration (one of the two set) still fails as before."""
        return (
            state is None
            and not (os.getenv("DM_RECOVERY_HSM_SEED") or "").strip()
            and not (os.getenv("DM_RECOVERY_HSM_TOKEN") or "").strip()
        )

    def _state() -> RecoveryHsmState:
        nonlocal state
        if _disabled():
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "recovery service disabled")
        if state is None:
            state = RecoveryHsmState(
                seed=_decode_seed(os.getenv("DM_RECOVERY_HSM_SEED") or ""),
                service_token=(os.getenv("DM_RECOVERY_HSM_TOKEN") or "").strip(),
                db_path=(os.getenv("DM_RECOVERY_HSM_DB_PATH") or _DEFAULT_DB_PATH).strip(),
            )
        return state

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        env = (os.getenv("DM_ENVIRONMENT") or "").strip().lower()
        bg_task: asyncio.Task[None] | None = None
        if _disabled():
            logger.info("recovery_hsm.disabled")
        elif (
            state is not None
            or env in ("production", "staging")
            or (os.getenv("DM_RECOVERY_HSM_SEED") or "").strip()
        ):
            st = _state()

            async def _warning_loop() -> None:
                while True:
                    await asyncio.sleep(_WARNING_INTERVAL_S)
                    try:
                        await asyncio.to_thread(_run_tick_warnings, st)
                    except Exception:  # noqa: BLE001
                        logger.warning("recovery_hsm.warning_loop_failed")
                    try:
                        await asyncio.to_thread(_purge_finished_holds, st)
                    except Exception:  # noqa: BLE001
                        logger.warning("recovery_hsm.purge_failed")

            bg_task = asyncio.create_task(_warning_loop())
        try:
            yield
        finally:
            if bg_task is not None:
                bg_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bg_task

    app = FastAPI(
        title="DossierMD Recovery HSM",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    app.add_middleware(_BodyCap)

    def _auth(authorization: str | None = Header(None)) -> RecoveryHsmState:
        st = _state()
        scheme, _, supplied = (authorization or "").partition(" ")
        if (
            scheme.lower() != "bearer"
            or not supplied
            or not hmac.compare_digest(supplied.strip().encode("utf-8"), st.token_bytes)
        ):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad token")
        return st

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "disabled" if _disabled() else "ok"}

    @app.get("/public-key")
    def get_public_key(st: RecoveryHsmState = Depends(_auth)) -> dict[str, str]:
        return {"pub_recovery": base64.b64encode(st.keypair.public_key).decode("ascii")}

    @app.post("/escrow/validate")
    def validate_escrow(
        body: ValidateEscrowIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, Any]:
        uid = _parse_uuid(body.user_id, "user_id")
        expected_contact = recovery_contact_hash(warning_address(body.email))
        seen: set[str] = set()
        for item in body.families:
            fid = _parse_uuid(item.family_id, "family_id")
            fid_str = str(fid).lower()
            if fid_str in seen:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "duplicate family_id")
            seen.add(fid_str)
            wrapped = _parse_b64(item.recovery_hsm_wrapped, "recovery_hsm_wrapped")
            _, tier1_pt = _unseal_escrow_v4(
                st,
                wrapped=wrapped,
                expected_family_id=fid,
                expected_user_id=uid,
                expected_contact_hash=expected_contact,
            )
            tier1_pt[:] = b"\x00" * len(tier1_pt)
        return {"valid": True, "count": len(body.families)}

    @app.post("/holds", status_code=status.HTTP_201_CREATED)
    def create_hold(
        body: CreateHoldIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, str | int]:
        uid = _parse_uuid(body.user_id, "user_id")
        uid_str = str(uid).lower()
        pub_rec = _parse_b64(body.pub_client_rec, "pub_client_rec")
        if len(pub_rec) != XWING_PK_LEN:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid pub_client_rec")
        try:
            validate_xwing_public_key(pub_rec)
        except ValueError as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid pub_client_rec"
            ) from exc

        email = warning_address(body.email)
        expected_contact = recovery_contact_hash(email)
        accepted_blobs: list[dict[str, str]] = []
        max_delay = HOLD_SECONDS
        seen: set[str] = set()
        for item in body.families:
            fid = _parse_uuid(item.family_id, "family_id")
            fid_str = str(fid).lower()
            if fid_str in seen:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "duplicate family_id")
            seen.add(fid_str)
            wrapped = _parse_b64(item.recovery_hsm_wrapped, "recovery_hsm_wrapped")
            min_delay, tier1_pt = _unseal_escrow_v4(
                st,
                wrapped=wrapped,
                expected_family_id=fid,
                expected_user_id=uid,
                expected_contact_hash=expected_contact,
            )
            tier1_pt[:] = b"\x00" * len(tier1_pt)
            if min_delay > max_delay:
                max_delay = min_delay
            accepted_blobs.append(
                {
                    "family_id": fid_str,
                    "recovery_hsm_wrapped": base64.b64encode(wrapped).decode("ascii"),
                }
            )

        uid_open = (
            "SELECT hold_id, released_at FROM recovery_holds "
            "WHERE user_id = ? AND cancelled_at IS NULL"
        )
        named = (
            str(_parse_uuid(body.supersede_released_hold_id, "supersede_released_hold_id"))
            if body.supersede_released_hold_id is not None
            else None
        )

        def unnamed_release(rows: list[Any]) -> bool:
            return any(r["released_at"] is not None and r["hold_id"] != named for r in rows)

        with st.lock:
            open_rows = st.conn.execute(uid_open, (uid_str,)).fetchall()
        if unnamed_release(open_rows):
            # Refused before the owner is mailed about a hold that would not be written.
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {"code": "released_hold_open", "message": "a released hold is still open"},
            )
        replaces_earlier = bool(open_rows)
        hold_id = str(uuid.uuid4())
        cancel_token = os.urandom(32)
        cancel_token_hash = hashlib.sha256(cancel_token).digest()
        blobs_json = json.dumps(accepted_blobs, separators=(",", ":"))
        now = st.now()
        release_at = now + max_delay
        cancel_link = (
            f"{_web_base_url()}/recovery/cancel#h={hold_id}&t={_b64u_encode(cancel_token)}"
        )
        # The warning goes first: a hold the owner could not be told about is never written,
        # and an earlier hold is superseded only by one that was announced.
        if replaces_earlier:
            subject = (
                "A new 72-hour account recovery replaced an earlier one on your DossierMD account"
            )
            lead = (
                "A NEW 72-hour recovery of your DossierMD account was just requested, from "
                "another device or with another reset link sent to this address. It replaces "
                "the EARLIER recovery request on your account, which no longer applies. "
            )
        else:
            subject = "72-hour account recovery requested on your DossierMD account"
            lead = (
                "Someone used the reset link sent to this address to start a 72-hour recovery "
                "of your DossierMD account. "
            )
        _deliver_first_warning(
            st,
            email,
            subject,
            lead + "Unless it is cancelled, on "
            f"{_utc_text(release_at)} your family encryption keys will be released to the "
            "device that asked, and that device can then set a new password. Until then "
            "nothing changes.\n\n"
            f"If this wasn't you, cancel it before then: {cancel_link}",
        )
        with st.lock:
            # Again under the lock a release also takes: a hold released since the check
            # above stays, and this one is not written.
            rows_now = st.conn.execute(uid_open, (uid_str,)).fetchall()
            if unnamed_release(rows_now):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {"code": "released_hold_open", "message": "a released hold is still open"},
                )
            st.conn.execute(
                """
                UPDATE recovery_holds
                SET cancelled_at = ?, cancel_reason = 'superseded'
                WHERE user_id = ? AND cancelled_at IS NULL
                """,
                (now, uid_str),
            )
            st.conn.execute(
                """
                INSERT INTO recovery_holds
                (hold_id, user_id, email, pub_client_rec, blobs_json, cancel_token_hash,
                 requested_at, release_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hold_id,
                    uid_str,
                    email,
                    pub_rec,
                    blobs_json,
                    cancel_token_hash,
                    now,
                    release_at,
                ),
            )
            st.conn.commit()
        logger.info("recovery_hsm.hold_created hold_id=%s user_id=%s", hold_id, uid_str)
        return {"hold_id": hold_id, "requested_at": now, "release_at": release_at}

    @app.post("/public/holds/cancel")
    def public_cancel_hold(body: PublicCancelHoldIn, request: Request) -> dict[str, str]:
        st = _state()
        client_ip = request.client.host if request.client else "unknown"

        def refuse() -> HTTPException:
            st.check_public_rate_limit(f"hold:ip:{client_ip}", _PUBLIC_RL_IP_CAP)
            if (link_id := _public_rl_id(body.hold_id)) is not None:
                st.check_public_rate_limit(f"hold:id:{link_id}", _PUBLIC_RL_ID_CAP)
            return HTTPException(status.HTTP_400_BAD_REQUEST, "invalid cancel link")

        try:
            raw_token = _b64u_decode(body.token)
        except Exception:  # noqa: BLE001
            raise refuse() from None
        if len(raw_token) != 32:
            raise refuse()
        supplied_hash = hashlib.sha256(raw_token).digest()
        with st.lock:
            row = st.conn.execute(
                "SELECT cancel_token_hash, cancelled_at, cancel_reason, released_at "
                "FROM recovery_holds WHERE hold_id = ?",
                (body.hold_id,),
            ).fetchone()
            valid = row is not None and hmac.compare_digest(
                bytes(row["cancel_token_hash"]), supplied_hash
            )
            if valid and row["cancelled_at"] is None:
                st.conn.execute(
                    """
                    UPDATE recovery_holds
                    SET cancelled_at = ?, cancel_reason = 'public_cancel_link'
                    WHERE hold_id = ? AND cancelled_at IS NULL
                    """,
                    (st.now(), body.hold_id),
                )
                st.conn.commit()
                logger.info("recovery_hsm.hold_cancelled_public hold_id=%s", body.hold_id)
        if not valid:
            raise refuse()  # outside the lock: the limiter takes it too
        # Say what the cancel could still stop. After a release it only refuses the reset that
        # the released keys were for; a hold a newer request replaced stops nothing.
        if row["released_at"] is not None:
            return {"status": "already_released"}
        if row["cancel_reason"] == "superseded":
            return {"status": "superseded"}
        return {"status": "cancelled"}

    @app.post("/holds/{hold_id}/cancel")
    def cancel_hold(
        hold_id: str, body: CancelHoldIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, bool]:
        with st.lock:
            now = st.now()
            cur = st.conn.execute(
                """
                UPDATE recovery_holds
                SET cancelled_at = ?, cancel_reason = ?
                WHERE hold_id = ? AND cancelled_at IS NULL
                """,
                (now, body.reason, hold_id),
            )
            st.conn.commit()
        cancelled = bool(cur.rowcount)
        if cancelled:
            logger.info("recovery_hsm.hold_cancelled hold_id=%s reason=%s", hold_id, body.reason)
        return {"cancelled": cancelled}

    @app.post("/holds/cancel-by-user/{user_id}")
    def cancel_user_holds(
        user_id: str, body: CancelHoldIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, int]:
        uid = str(_parse_uuid(user_id, "user_id")).lower()
        with st.lock:
            now = st.now()
            cur = st.conn.execute(
                """
                UPDATE recovery_holds
                SET cancelled_at = ?, cancel_reason = ?
                WHERE user_id = ? AND cancelled_at IS NULL
                """,
                (now, body.reason, uid),
            )
            st.conn.commit()
        count = int(cur.rowcount or 0)
        if count:
            logger.info("recovery_hsm.user_holds_cancelled user_id=%s count=%d", uid, count)
        return {"cancelled_count": count}

    @app.delete("/holds/by-user/{user_id}")
    def purge_user_holds(user_id: str, st: RecoveryHsmState = Depends(_auth)) -> dict[str, int]:
        uid = str(_parse_uuid(user_id, "user_id")).lower()
        with st.lock:
            cur = st.conn.execute(
                "DELETE FROM recovery_holds WHERE user_id = ?",
                (uid,),
            )
            st.conn.commit()
        purged = int(cur.rowcount or 0)
        if purged:
            logger.info("recovery_hsm.user_holds_purged user_id=%s count=%d", uid, purged)
        return {"purged_count": purged}

    @app.get("/holds/{hold_id}/status")
    def hold_status(
        hold_id: str, expected_user_id: str, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, str]:
        """Whether a hold is still open, and whether it has released, WITHOUT touching key
        material (no unseal, no re-seal, no release log). 404 for no such hold or another
        login's; 409 once cancelled."""
        expected_uid = str(_parse_uuid(expected_user_id, "expected_user_id")).lower()
        with st.lock:
            row = st.conn.execute(
                "SELECT user_id, cancelled_at, released_at FROM recovery_holds WHERE hold_id = ?",
                (hold_id,),
            ).fetchone()
        if row is None or not hmac.compare_digest(str(row["user_id"]).lower(), expected_uid):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "hold not found")
        if row["cancelled_at"] is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "hold was cancelled")
        return {"status": "released" if row["released_at"] is not None else "waiting"}

    @app.delete("/holds/{hold_id}")
    def complete_hold(hold_id: str, st: RecoveryHsmState = Depends(_auth)) -> dict[str, bool]:
        """The api finished the reset this hold released for: the row (address, device key,
        wrapped bundles) goes now. Idempotent."""
        with st.lock:
            cur = st.conn.execute("DELETE FROM recovery_holds WHERE hold_id = ?", (hold_id,))
            st.conn.commit()
        purged = bool(cur.rowcount)
        if purged:
            logger.info("recovery_hsm.hold_completed hold_id=%s", hold_id)
        return {"purged": purged}

    @app.delete("/holds/by-family/{family_id}")
    def purge_family_holds(family_id: str, st: RecoveryHsmState = Depends(_auth)) -> dict[str, int]:
        """A family was erased: its wrapped bundle leaves every hold. A hold that covered only
        that family is deleted outright; a hold that still covers others keeps them."""
        fid = str(_parse_uuid(family_id, "family_id")).lower()
        touched = 0
        with st.lock:
            rows = st.conn.execute(
                "SELECT hold_id, blobs_json FROM recovery_holds WHERE instr(blobs_json, ?) > 0",
                (fid,),
            ).fetchall()
            for row in rows:
                blobs = [b for b in json.loads(row["blobs_json"]) if b["family_id"] != fid]
                if blobs:
                    st.conn.execute(
                        "UPDATE recovery_holds SET blobs_json = ? WHERE hold_id = ?",
                        (json.dumps(blobs, separators=(",", ":")), row["hold_id"]),
                    )
                else:
                    st.conn.execute(
                        "DELETE FROM recovery_holds WHERE hold_id = ?", (row["hold_id"],)
                    )
                touched += 1
            st.conn.commit()
        if touched:
            logger.info("recovery_hsm.family_holds_purged count=%d", touched)
        return {"purged_count": touched}

    @app.post("/holds/tick-warnings")
    def tick_warnings(st: RecoveryHsmState = Depends(_auth)) -> dict[str, int]:
        return {"warnings_sent": _run_tick_warnings(st)}

    @app.post("/holds/{hold_id}/release")
    def release_hold(
        hold_id: str, body: ReleaseHoldIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, Any]:
        expected_uid = _parse_uuid(body.expected_user_id, "expected_user_id")
        with st.lock:
            now = st.now()
            row = st.conn.execute(
                """
                SELECT user_id, pub_client_rec, blobs_json, requested_at, release_at,
                       cancelled_at, released_at, day2_warned
                FROM recovery_holds WHERE hold_id = ?
                """,
                (hold_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "hold not found")
            if not hmac.compare_digest(str(row["user_id"]).lower(), str(expected_uid).lower()):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "hold user mismatch")
            (
                user_id,
                pub_client_rec,
                blobs_json,
                requested_at,
                release_at,
                cancelled_at,
                released_at,
                day2_warned,
            ) = row
            if cancelled_at is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "hold was cancelled")
            # A released hold answers again (re-sealed to the same key) until it is cancelled.
            if (
                now < int(requested_at) + HOLD_SECONDS
                or now < int(release_at)
                or (released_at is None and not _warnings_delivered(st, day2_warned))
            ):
                raise HTTPException(
                    status.HTTP_425_TOO_EARLY,
                    {
                        "code": "recovery_hold_pending",
                        "release_at": int(release_at),
                        "remaining_seconds": max(int(release_at) - now, 0),
                    },
                )
            stored_families: list[dict[str, str]] = json.loads(blobs_json)
            released_bundles: list[dict[str, str]] = []
            for item in stored_families:
                fid = _parse_uuid(item["family_id"], "family_id")
                fid_str = str(fid).lower()
                wrapped = _parse_b64(item["recovery_hsm_wrapped"], "recovery_hsm_wrapped")
                _, tier1_pt = _unseal_escrow_v4(
                    st,
                    wrapped=wrapped,
                    expected_family_id=fid,
                    expected_user_id=expected_uid,
                )
                try:
                    ct_out, ss_out = xwing_encaps(bytes(pub_client_rec))
                    key_out = HKDF(
                        algorithm=hashes.SHA256(),
                        length=32,
                        salt=None,
                        info=f"dm-recovery-release-v4|{fid_str}|{hold_id}".encode(),
                    ).derive(ss_out)
                    nonce_out = os.urandom(12)
                    aad_out = f"recovery-release:v4:{fid_str}:{hold_id}".encode()
                    re_sealed = (
                        ct_out
                        + nonce_out
                        + AESGCM(key_out).encrypt(nonce_out, bytes(tier1_pt), aad_out)
                    )
                    released_bundles.append(
                        {
                            "family_id": fid_str,
                            "sealed_bundle": _b64u_encode(bytes(re_sealed)),
                        }
                    )
                finally:
                    tier1_pt[:] = b"\x00" * len(tier1_pt)
            st.conn.execute(
                "UPDATE recovery_holds SET released_at = COALESCE(released_at, ?) "
                "WHERE hold_id = ?",
                (now, hold_id),
            )
            st.conn.commit()
        logger.info("recovery_hsm.hold_released hold_id=%s user_id=%s", hold_id, user_id)
        return {
            "hold_id": hold_id,
            "families": released_bundles,
            "pub_client_rec": base64.b64encode(bytes(pub_client_rec)).decode("ascii"),
        }

    @app.post("/breakglass/start", status_code=status.HTTP_201_CREATED)
    def start_breakglass_hold(
        body: BreakglassStartIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, str | int]:
        rid = str(_parse_uuid(body.request_id, "request_id")).lower()
        gid_uuid = _parse_uuid(body.grant_id, "grant_id")
        gid = str(gid_uuid).lower()
        wrapped = _parse_b64(body.wrapped_share_b, "wrapped_share_b")
        owner_email = warning_address(body.owner_email)
        expected_contact = recovery_contact_hash(owner_email)
        min_delay, share_b = _unseal_breakglass_v4(
            st,
            wrapped=wrapped,
            expected_grant_id=gid_uuid,
            expected_contact_hash=expected_contact,
            epoch=body.epoch,
            expected_owner_id=(
                None
                if body.owner_user_id is None
                else _parse_uuid(body.owner_user_id, "owner_user_id")
            ),
        )
        share_b[:] = b"\x00" * len(share_b)
        delay_seconds = max(60, int(min_delay))
        veto_token = os.urandom(32)
        veto_token_hash = hashlib.sha256(veto_token).digest()

        def existing_or_refuse() -> dict[str, str | int] | None:
            """Under ``st.lock``: the earlier answer for this request id, a refusal, or None."""
            existing_req = st.conn.execute(
                "SELECT grant_id, requested_at, release_at FROM breakglass_holds "
                "WHERE request_id = ?",
                (rid,),
            ).fetchone()
            if existing_req is not None:
                if existing_req["grant_id"] != gid:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT, "request_id bound to different grant_id"
                    )
                return {
                    "request_id": rid,
                    "requested_at": int(existing_req["requested_at"]),
                    "release_at": int(existing_req["release_at"]),
                }
            active_for_grant = st.conn.execute(
                "SELECT request_id FROM breakglass_holds "
                "WHERE grant_id = ? AND vetoed_at IS NULL AND released_at IS NULL "
                "AND length(wrapped_share_b) > ?",  # without its share the hold was ended
                (gid, _SHARE_HASH_LEN),
            ).fetchone()
            if active_for_grant is not None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "active breakglass hold already exists for grant"
                )
            # An owner's veto is final for the sealed grant it answered: the same Share B blob
            # is never timed again. Only a blob the owner seals afresh (emergency access
            # switched off and on again) starts a new hold.
            vetoed = st.conn.execute(
                "SELECT 1 FROM breakglass_holds "
                "WHERE grant_id = ? AND vetoed_at IS NOT NULL AND wrapped_share_b IN (?, ?)",
                (gid, wrapped, hashlib.sha256(wrapped).digest()),
            ).fetchone()
            if vetoed is not None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {
                        "code": "breakglass_grant_vetoed",
                        "message": "The owner vetoed this grant; it must be sealed again.",
                    },
                )
            return None

        with st.lock:
            now = st.now()
            earlier = existing_or_refuse()
        if earlier is not None:
            return earlier
        release_at = now + delay_seconds
        veto_link = (
            f"{_web_base_url()}/recovery/cancel"
            f"?kind=breakglass#r={rid}&t={_b64u_encode(veto_token)}"
        )
        # As for a recovery hold: the owner is told first, and no hold is written otherwise.
        _deliver_first_warning(
            st,
            owner_email,
            "Emergency break-glass access requested on your DossierMD account",
            f"An emergency access timer has started. Release unix timestamp: {release_at}.\n"
            f"If this was not authorised, veto immediately: {veto_link}",
        )
        with st.lock:
            # The lock was released for the send, so a concurrent start may have landed.
            earlier = existing_or_refuse()
            if earlier is not None:
                return earlier
            st.conn.execute(
                """
                INSERT INTO breakglass_holds
                (request_id, grant_id, wrapped_share_b, cancel_token_hash,
                 delay_seconds, requested_at, release_at, epoch)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    gid,
                    wrapped,
                    veto_token_hash,
                    delay_seconds,
                    now,
                    release_at,
                    body.epoch,
                ),
            )
            st.conn.commit()
        return {
            "request_id": rid,
            "requested_at": now,
            "release_at": release_at,
        }

    @app.post("/public/breakglass/veto")
    def public_veto_breakglass(body: PublicVetoBreakglassIn, request: Request) -> dict[str, str]:
        st = _state()
        client_ip = request.client.host if request.client else "unknown"

        def refuse() -> HTTPException:
            st.check_public_rate_limit(f"bg:ip:{client_ip}", _PUBLIC_RL_IP_CAP)
            if (link_id := _public_rl_id(body.request_id)) is not None:
                st.check_public_rate_limit(f"bg:id:{link_id}", _PUBLIC_RL_ID_CAP)
            return HTTPException(status.HTTP_400_BAD_REQUEST, "invalid veto link")

        try:
            raw_token = _b64u_decode(body.token)
        except Exception:  # noqa: BLE001
            raise refuse() from None
        if len(raw_token) != 32:
            raise refuse()
        supplied_hash = hashlib.sha256(raw_token).digest()
        with st.lock:
            row = st.conn.execute(
                "SELECT grant_id, cancel_token_hash, requested_at "
                "FROM breakglass_holds WHERE request_id = ?",
                (body.request_id.strip().lower(),),
            ).fetchone()
            valid = row is not None and hmac.compare_digest(
                bytes(row["cancel_token_hash"]), supplied_hash
            )
            released = False
            if valid:
                # The whole grant, also through the link of a request a newer one replaced. A
                # released hold too: the app may have failed to save that release and would ask
                # for the share again. If it did save it, the contact keeps the link they have but
                # can't replace it. The answer still says that a share left this service.
                st.conn.execute(
                    "UPDATE breakglass_holds SET vetoed_at = ? "
                    "WHERE grant_id = ? AND vetoed_at IS NULL",
                    (st.now(), row["grant_id"]),
                )
                released = (
                    st.conn.execute(
                        "SELECT 1 FROM breakglass_holds WHERE grant_id = ? "
                        "AND requested_at >= ? AND released_at IS NOT NULL",
                        (row["grant_id"], row["requested_at"]),
                    ).fetchone()
                    is not None
                )
                st.conn.commit()
                logger.info(
                    "recovery_hsm.breakglass_vetoed_public request_id=%s",
                    _public_rl_id(body.request_id),
                )
        if not valid:
            raise refuse()  # outside the lock: the limiter takes it too
        return {"status": "already_released" if released else "vetoed"}

    @app.get("/breakglass/holds")
    def breakglass_holds_with_share(st: RecoveryHsmState = Depends(_auth)) -> dict[str, list[str]]:
        """The requests whose key share is still kept, for the app to say which ones ended."""
        with st.lock:
            rows = st.conn.execute(
                "SELECT request_id FROM breakglass_holds "
                "WHERE length(wrapped_share_b) > ? AND requested_at <= ?",
                (_SHARE_HASH_LEN, st.now() - _BREAKGLASS_SETTLE_S),
            ).fetchall()
        return {"request_ids": [row["request_id"] for row in rows]}

    def end_holds(st: RecoveryHsmState, condition: str, value: str) -> dict[str, bool]:
        """The access is over and nobody declined it: the share goes, and the same share may be
        timed again for a new request."""
        with st.lock:
            ended = _drop_breakglass_shares(st, condition, value)
            st.conn.commit()
            if ended:
                st.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {"ended": bool(ended)}

    @app.post("/breakglass/{request_id}/end")
    def end_breakglass_hold(
        request_id: str, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, bool]:
        rid = str(_parse_uuid(request_id, "request_id")).lower()
        return end_holds(st, "request_id = ?", rid)

    @app.post("/breakglass/grants/{grant_id}/end")
    def end_breakglass_by_grant(
        grant_id: str, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, bool]:
        gid = str(_parse_uuid(grant_id, "grant_id")).lower()
        return end_holds(st, "grant_id = ? AND vetoed_at IS NULL AND released_at IS NULL", gid)

    @app.post("/breakglass/{request_id}/veto")
    def veto_breakglass_hold(
        request_id: str, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, bool]:
        """The app declines only a request it has not released. So a release the service knows
        about never reached anyone, and the veto counts for it too."""
        rid = str(_parse_uuid(request_id, "request_id")).lower()
        with st.lock:
            cur = st.conn.execute(
                "UPDATE breakglass_holds SET vetoed_at = ? "
                "WHERE request_id = ? AND vetoed_at IS NULL",
                (st.now(), rid),
            )
            st.conn.commit()
        return {"vetoed": bool(cur.rowcount)}

    @app.post("/breakglass/grants/{grant_id}/veto")
    def veto_breakglass_by_grant(
        grant_id: str, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, bool]:
        gid = str(_parse_uuid(grant_id, "grant_id")).lower()
        with st.lock:
            cur = st.conn.execute(
                "UPDATE breakglass_holds SET vetoed_at = ? "
                "WHERE grant_id = ? AND vetoed_at IS NULL AND released_at IS NULL",
                (st.now(), gid),
            )
            st.conn.commit()
        return {"vetoed": bool(cur.rowcount)}

    @app.post("/breakglass/{request_id}/release")
    def release_breakglass_share_b(
        request_id: str, body: BreakglassReleaseIn, st: RecoveryHsmState = Depends(_auth)
    ) -> dict[str, str]:
        rid = str(_parse_uuid(request_id, "request_id")).lower()
        gid_uuid = _parse_uuid(body.grant_id, "grant_id")
        gid = str(gid_uuid).lower()
        with st.lock:
            now = st.now()
            row = st.conn.execute(
                """
                SELECT grant_id, wrapped_share_b, delay_seconds, requested_at, release_at,
                       vetoed_at, epoch
                FROM breakglass_holds WHERE request_id = ?
                """,
                (rid,),
            ).fetchone()
            if row is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "breakglass hold not found")
            (
                stored_gid,
                wrapped_blob,
                delay_seconds,
                requested_at,
                release_at,
                vetoed_at,
                stored_epoch,
            ) = row
            if stored_gid != gid:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "grant mismatch")
            if vetoed_at is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "breakglass hold vetoed")
            if len(wrapped_blob) == _SHARE_HASH_LEN:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "breakglass hold not found")
            if now < int(release_at) or now < int(requested_at) + int(delay_seconds):
                raise HTTPException(
                    status.HTTP_425_TOO_EARLY,
                    {
                        "code": "breakglass_hold_pending",
                        "release_at": int(release_at),
                        "remaining_seconds": int(release_at) - now,
                    },
                )
            _, share_b = _unseal_breakglass_v4(
                st,
                wrapped=bytes(wrapped_blob),
                expected_grant_id=gid_uuid,
                epoch=None if stored_epoch is None else int(stored_epoch),
            )
            try:
                encoded = base64.b64encode(bytes(share_b)).decode("ascii")
            finally:
                share_b[:] = b"\x00" * len(share_b)
            st.conn.execute(
                "UPDATE breakglass_holds SET released_at = ? WHERE request_id = ?",
                (now, rid),
            )
            st.conn.commit()
        return {"share_b": encoded}

    return app


app = create_recovery_hsm_app()
