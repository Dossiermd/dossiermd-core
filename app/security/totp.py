"""TOTP (RFC 6238) two-factor auth and keyed replay-factor identity.

Used for optional account 2FA: the user enrols an authenticator app from a base32 secret
(shown as an otpauth:// URI / QR), and a 6-digit time code is required at login. Recovery
codes (one-time, hashed at rest) are the fallback if the device is lost.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings


def generate_secret() -> str:
    """A new base32 TOTP secret (160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _hotp(secret: str, counter: int, digits: int = 6) -> str:
    # base32 secrets are stored without padding; restore it before decoding.
    pad = "=" * (-len(secret) % 8)
    key = base64.b32decode(secret.upper() + pad)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code).zfill(digits)


def matching_step(
    secret: str, code: str, *, at: float | None = None, window: int = 1, period: int = 30
) -> int | None:
    """Return the matching counter, allowing ±`window` steps for clock skew."""
    code = (code or "").strip().replace(" ", "")
    if not code.isascii() or not code.isdigit():
        return None
    now = int(time.time() if at is None else at) // period
    for drift in range(-window, window + 1):
        step = now + drift
        if step >= 0 and hmac.compare_digest(_hotp(secret, step), code):
            return step
    return None


def verify(secret: str, code: str, *, window: int = 1, period: int = 30) -> bool:
    """Whether the current TOTP matches, retaining existing callers' boolean API."""
    return matching_step(secret, code, window=window, period=period) is not None


def factor_id(secret: str) -> str:
    """Keyed enrolled-factor identity; compute before taking database locks."""
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dossiermd/totp-used-steps/v1"
    ).derive(get_settings().jwt_secret.get_secret_value().encode())
    decoded = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    return hmac.new(key, decoded, hashlib.sha256).hexdigest()


def provisioning_uri(secret: str, account: str, issuer: str = "DossierMD") -> str:
    """otpauth:// URI for QR enrolment in an authenticator app."""
    label = quote(f"{issuer}:{account}")
    return (
        f"otpauth://totp/{label}?secret={secret}"
        f"&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"
    )


# --- recovery codes --------------------------------------------------------


def generate_recovery_codes(n: int = 10) -> list[str]:
    """One-time 2FA recovery codes, **128 bits of entropy each** (secrets.token_bytes(16)),
    formatted as four dash-separated hex groups (e.g. 'a1b2c3d4-e5f6a7b8-90c1d2e3-f4a5b6c7').

    A uniform 128-bit secret needs no salt or key-stretching to resist offline cracking: a
    preimage search is 2^128 and no precomputed table helps (there is no low-entropy space to
    tabulate). This is the same reasoning as the 256-bit capability tokens hashed with a plain
    SHA-256 in ``share_link.hash_token`` — so ``hash_recovery_code`` stays a fast unsalted
    SHA-256. (The old codes were only 32 bits — trivially crackable from a DB leak; Argon2id
    is reserved for genuinely low-entropy human secrets like share-link passwords.)"""
    out: list[str] = []
    for _ in range(n):
        raw = secrets.token_bytes(16).hex()  # 32 hex chars = 128 bits
        out.append("-".join(raw[i : i + 8] for i in range(0, 32, 8)))
    return out


def hash_recovery_code(code: str) -> str:
    """Unsalted SHA-256 of the normalised code. Safe *because* the code is 128-bit uniform
    (see :func:`generate_recovery_codes`) — for a high-entropy input a salt/KDF buys nothing.
    Legacy 32-bit codes hashed under this same scheme keep verifying, so no user is locked
    out; they upgrade to 128-bit on the next 2FA re-enable."""
    return hashlib.sha256(code.strip().lower().replace("-", "").encode()).hexdigest()
