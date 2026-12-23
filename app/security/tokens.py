"""JWT access/refresh token issuance and verification."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import jwt

from app.config import get_settings

# Fixed, never configurable: the one key is a shared secret, and a verifier accepts only this.
JWT_ALGORITHM = "HS256"

TokenType = Literal["access", "refresh", "reset", "twofa", "passkey_factor", "sse"]

# Password-reset links are short-lived; the token is also bound to the current
# password hash (see auth.py), so it's single-use — using it changes the hash.
_RESET_TTL_SECONDS = 1800  # 30 minutes
# The 2FA login challenge (issued after password, before the OTP step) is short-lived.
_TWOFA_TTL_SECONDS = 300  # 5 minutes
# SSE connection ticket: EventSource can't send an Authorization header, so the stream
# credential rides the query string (and thus may land in proxy/access logs). To keep that
# exposure trivial we don't put the 15-min full-access token there — instead the client mints
# a short-lived, read-only-stream-only ticket via POST /events/ticket and passes THAT. Even if
# logged, it expires in seconds and authorizes nothing but the event stream.
_SSE_TTL_SECONDS = 60


def _now() -> datetime:
    return datetime.now(tz=UTC)


# Token realm separates the two credential stores that share one signing secret:
# patient ``users`` (realm "user", the default for back-compat) vs site-operator
# ``admin_users`` (realm "admin"). A realm mismatch is rejected, so an admin token can
# never authenticate a patient request and vice versa — defence in depth on top of the
# separate tables. See app/deps.py (get_current_user / get_current_admin).
TokenRealm = Literal["user", "admin"]

_RESERVED = frozenset(
    {"iss", "aud", "av", "sub", "realm", "type", "iat", "exp", "sid", "did", "de", "tv"}
)
_TOKEN_TYPES = ("access", "refresh", "reset", "twofa", "passkey_factor", "sse")


class InvalidTokenBindingError(jwt.InvalidTokenError):
    """Keep the existing structured device refusal when validation moves into decode."""


@dataclass(frozen=True)
class TokenBindings:
    session_id: UUID | None = None
    device_id: UUID | None = None
    device_epoch: int | None = None

    def __post_init__(self) -> None:
        for value in (self.session_id, self.device_id):
            if value is not None and not isinstance(value, UUID):
                raise ValueError("token binding must be a UUID")
        if self.device_epoch is not None and (
            type(self.device_epoch) is not int or self.device_epoch < 0
        ):
            raise ValueError("device epoch must be a nonnegative integer")


def _hex_digest(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _uuid_claim(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def create_token(
    subject: str,
    token_type: TokenType,
    *,
    token_version: int,
    realm: TokenRealm = "user",
    bindings: TokenBindings | None = None,
    expires_before: datetime | None = None,
    ttl_seconds: int | None = None,
    **claims: Any,
) -> str:
    """Mint one signed token. ``token_version`` is the principal's account version, the
    ``tv`` claim; it is required and typed so no caller can omit or override it."""
    if _RESERVED.intersection(claims):
        raise ValueError("reserved token claims belong to the issuer")
    if not _uuid_claim(subject) or token_type not in _TOKEN_TYPES or realm not in ("user", "admin"):
        raise ValueError("invalid token subject, type or realm")
    if type(token_version) is not int or token_version < 0:
        raise ValueError("token version must be a nonnegative integer")
    if ttl_seconds is not None and (
        token_type != "access" or type(ttl_seconds) is not int or ttl_seconds <= 0  # noqa: S105
    ):
        raise ValueError("only access tokens take an explicit positive lifetime")
    if bindings is not None and not isinstance(bindings, TokenBindings):
        raise ValueError("typed token bindings required")
    if (
        realm == "admin"
        and bindings is not None
        and (bindings.device_id is not None or bindings.device_epoch is not None)
    ):
        raise ValueError("admin tokens cannot carry patient device bindings")
    settings = get_settings()
    if token_type == "refresh" and settings.session_mode == "enforce":  # noqa: S105
        # Enforce refresh authority is the opaque rotating credential only. Reaching
        # this is a programming error, never a client-triggerable path.
        raise ValueError("enforce never mints refresh JWTs")
    if token_type == "access":  # noqa: S105 - token type label, not a secret
        ttl = ttl_seconds if ttl_seconds is not None else settings.access_token_ttl_seconds
    elif token_type == "reset":  # noqa: S105
        ttl = _RESET_TTL_SECONDS
    elif token_type in ("twofa", "passkey_factor"):  # noqa: S105
        ttl = _TWOFA_TTL_SECONDS
        claims.setdefault("jti", uuid4().hex)
    elif token_type == "sse":  # noqa: S105
        ttl = _SSE_TTL_SECONDS
    else:
        ttl = settings.refresh_token_ttl_seconds
    now = _now()
    expires = now + timedelta(seconds=ttl)
    if expires_before is not None:
        if expires_before.tzinfo is None or expires_before.utcoffset() is None:
            raise ValueError("token expiry cap must include a timezone")
        expires = min(expires, expires_before)
    if expires <= now:
        raise ValueError("cannot mint an expired token")
    payload: dict[str, Any] = {
        **claims,
        "sub": subject,
        "type": token_type,
        "tv": token_version,
        "realm": realm,
        "iat": now,
        "exp": expires,
        "iss": getattr(settings, f"auth_{realm}_issuer"),
        "av": str(settings.auth_deployment_epoch),
    }
    # OLDER PyJWT decoders pass no audience and reject any aud-bearing token.
    # Enforce is the audience-minting rollback floor.
    if settings.session_mode == "enforce":
        payload["aud"] = getattr(settings, f"auth_{realm}_audience")
    if bindings is not None:
        for key, value in (
            ("sid", bindings.session_id),
            ("did", bindings.device_id),
            ("de", bindings.device_epoch),
        ):
            if value is not None:
                payload[key] = str(value) if isinstance(value, UUID) else value
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_token(
    token: str,
    *,
    expected_type: TokenType,
    expected_realm: TokenRealm = "user",
    verify_exp: bool = True,
) -> dict[str, Any]:
    """Verify signature and every present binding. ``verify_exp=False`` is for /auth/refresh ONLY,
    which checks revocation before expiry and then checks ``exp`` itself."""
    settings = get_settings()
    payload = jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=[JWT_ALGORITHM],
        # Check timestamp types before time comparisons; PyJWT coerces numeric strings
        # and bools, and implicitly rejects present aud when no audience is passed.
        options={"verify_exp": False, "verify_iat": False, "verify_aud": False},
    )
    if expected_type not in _TOKEN_TYPES or payload.get("type") != expected_type:
        raise jwt.InvalidTokenError(f"expected {expected_type} token")
    enforce = settings.session_mode == "enforce"
    realm = payload.get("realm", "user" if not enforce else None)
    if expected_realm not in ("user", "admin") or realm != expected_realm:
        raise jwt.InvalidTokenError(f"expected {expected_realm} realm")
    if not _uuid_claim(payload.get("sub")):
        raise jwt.InvalidTokenError("invalid token subject")
    for claim in ("iat", "exp"):
        value = payload.get(claim)
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise jwt.InvalidTokenError("invalid token timestamps")
    now = _now().timestamp()
    if payload["iat"] > now:
        raise jwt.ImmatureSignatureError("token is not yet valid")
    if verify_exp and payload["exp"] <= now:
        raise jwt.ExpiredSignatureError("token has expired")
    for claim, expected in (
        ("iss", getattr(settings, f"auth_{expected_realm}_issuer")),
        ("aud", getattr(settings, f"auth_{expected_realm}_audience")),
        ("av", str(settings.auth_deployment_epoch)),
    ):
        if claim not in payload:
            if enforce:
                raise jwt.InvalidTokenError("missing regional binding")
        elif not isinstance(payload[claim], str) or payload[claim] != expected:
            raise jwt.InvalidTokenError("invalid regional binding")
    for claim in ("sid", "did"):
        if claim in payload and not _uuid_claim(payload[claim]):
            raise InvalidTokenBindingError("invalid session binding")
    if "de" in payload and (type(payload["de"]) is not int or payload["de"] < 0):
        raise InvalidTokenBindingError("invalid device epoch")
    if expected_realm == "admin" and ("did" in payload or "de" in payload):
        raise jwt.InvalidTokenError("admin token carries patient device binding")
    if enforce:
        # Enforce: the account version is a required typed claim on every token type;
        # prepare keeps historical decode semantics until the coordinated cutover.
        version = payload.get("tv")
        if type(version) is not int or version < 0:
            raise jwt.InvalidTokenError("invalid account version")
        flow = {
            "twofa": ("jti",),
            "passkey_factor": ("jti",),
            "reset": ("jti", "pwf", "em"),
        }.get(expected_type, ())
        if not all(isinstance(payload.get(c), str) and payload[c] for c in flow):
            raise jwt.InvalidTokenError("missing ceremony binding")
        if expected_type == "reset" and not _hex_digest(payload["em"]):  # noqa: S105
            # The full SHA-256 of the normalized address, never a prefix.
            raise jwt.InvalidTokenError("invalid ceremony binding")
    if enforce and expected_type == "access":
        required = {"sid"} | ({"did", "de"} if expected_realm == "user" else set())
        if not required.issubset(payload):
            raise jwt.InvalidTokenError("missing access session binding")
    return payload
