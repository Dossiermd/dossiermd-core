"""OAuth2 health connectors (Shape B): Withings, Oura, Fitbit, Dexcom, Strava.

The server pulls a user's *own* data from the vendor cloud over OAuth2 — inbound
only, and **opt-in per provider**: each is off until the operator registers a developer
app with the vendor and sets
``DM_<PROVIDER>_CLIENT_ID`` / ``DM_<PROVIDER>_CLIENT_SECRET``. The OAuth *token
bundle* (access + refresh token, expiry) is stored encrypted under the family DEK on
``Integration.credentials_ciphertext`` and decrypted only through the audited boundary;
tokens are refreshed transparently on sync. Pulled data maps to ordinary encrypted
``Measurement`` rows. No patient data ever leaves.

Layering: the network functions take an injectable ``httpx.AsyncClient`` (so tests
drive them with ``httpx.MockTransport``); the ``map_*`` functions are pure
(JSON -> ``ImportedSample``) and are unit-tested without any network.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import logging
import math
import re
import uuid
import weakref
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Literal, TypeGuard, cast
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.config import get_settings
from app.models.integration import Integration
from app.models.measurement import MetricType
from app.security.boundary import open_family_cipher
from app.security.kms import KMSBusy
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tokens import JWT_ALGORITHM
from app.services.bounded_http import (
    DATA_MAX_BYTES,
    BoundedBodyError,
    decode_strict_json,
    read_bounded_body,
)
from app.services.connector_activity import (
    PulledNight,
    PulledWorkout,
    SleepSegment,
    drop_deleted,
    drop_stored_before,
    upsert_pulled_night,
    upsert_pulled_workout,
)
from app.services.email import web_base_url
from app.services.health_import import DayFigure, ImportedSample, day_stamp
from app.services.route_import import MAX_ROUTE_POINTS, valid_route_points

if TYPE_CHECKING:
    from app.security.envelope import FamilyCipher
    from app.services.connector_ingest import PulledCounts

logger = logging.getLogger("dossiermd.oauth_health")

PROVIDERS: frozenset[str] = frozenset({"withings", "oura", "fitbit", "dexcom", "strava", "polar"})

PROVIDER_LABELS: dict[str, str] = {
    "withings": "Withings",
    "oura": "Oura",
    "fitbit": "Fitbit",
    "dexcom": "Dexcom",
    "strava": "Strava",
    "polar": "Polar",
}


@dataclass
class FetchResult:
    samples: list[ImportedSample]
    # Sub-fetch names that failed this pull; any entry holds the sync cursor.
    failures: list[str]
    # Scope-optional endpoints this grant doesn't cover (a 403); never holds the cursor.
    unavailable: list[str] = field(default_factory=list)
    nights: list[PulledNight] = field(default_factory=list)
    workouts: list[PulledWorkout] = field(default_factory=list)
    # Endpoints that listed a row this pull could not map. Never holds the cursor, but the
    # kinds they supply are not cloud-covered until a clean pull (_withheld_kinds).
    skipped: list[str] = field(default_factory=list)
    # Covered kinds (registry names) of a mapped night/workout its canonical service refused.
    rejected: list[str] = field(default_factory=list)


# Cap one sync's requested history; endpoint fetchers split smaller vendor windows.
_MAX_LOOKBACK_DAYS = 90
# Re-read two days for finalized/back-dated writes; source-scoped exact-point
# correction ingestion makes replay idempotent and preserves patient notes.
_SYNC_OVERLAP_DAYS = 2
_STATE_REALM = "oauth_state"

# The legacy Fitbit Web API is switched off on this date. dev.fitbit.com (Get Activity Log
# List): "On October 30, 2026, the Fitbit Web API will be turned off and will no longer
# function or sync data to or from Fitbit users." Legacy grants can't move to its successor,
# the Google Health API ("existing access and refresh tokens cannot be transferred"), so from
# then on a legacy grant can never sync again. Trade-offs of a hard-coded date:
# - Google names no time of day. Midnight UTC is 17:00 PDT on 29 October, so US-Pacific users
#   stop about 7 hours early.
# - If Google switches off earlier, legacy rows fail as status="error" on every sweep (today's
#   behaviour) until this date, then flip.
# - The date already moved once (30 September -> 30 October). If it moves again, edit this
#   constant (behaviour and tests follow it) and grep the copy for "30 October 2026".
FITBIT_LEGACY_SHUTDOWN = datetime.datetime(2026, 10, 30, tzinfo=datetime.UTC)
# Tier-0 Integration.status for a connection its vendor retired. Not an error: nothing
# retries it; the user's next step is to reconnect once that's possible.
STATUS_DISCONTINUED = "discontinued"
FITBIT_DISCONTINUED_MESSAGE = (
    "Fitbit changed how apps connect, so this connection stopped on 30 October 2026. "
    "Your Fitbit readings so far are kept. Until DossierMD supports the new connection, "
    "sync Fitbit through Health Connect or Apple Health."
)
FITBIT_CONNECT_UNAVAILABLE = (
    "Fitbit changed how apps connect. Connecting Fitbit isn't available yet — "
    "sync it through Health Connect or Apple Health for now."
)
# Strava is switched off in code (integration_registry `switched_off`); a migration stamps
# this on every Strava connection as it marks it discontinued. Keep the two literals equal.
STRAVA_DISCONTINUED_MESSAGE = (
    "DossierMD no longer syncs Strava, so this connection has stopped. "
    "Your Strava workouts so far are kept, and you can remove this connection."
)
# What a switched-off connector's row says, whatever its stored status (a backup restored after
# a migration brings a Strava row back as `active`; the API still shows it stopped).
SWITCHED_OFF_MESSAGES = {"strava": STRAVA_DISCONTINUED_MESSAGE}


def fitbit_connect_retired() -> bool:
    """New legacy Fitbit grants are pointless once the legacy API is off."""
    return _now() >= FITBIT_LEGACY_SHUTDOWN


def fitbit_legacy_retired(bundle: dict[str, object]) -> bool:
    """A Fitbit grant issued by the legacy Fitbit Web API, once that API is off. Google Health
    API bundles carry ``api="google_health"``; every bundle without it (``{}`` included) is
    legacy."""
    return bundle.get("api") != "google_health" and fitbit_connect_retired()


class OAuthError(Exception):
    """A user-facing OAuth/connector problem (bad code, refused, unreachable, …)."""


class OAuthUnauthorized(OAuthError):
    """A 401 from the provider — the access token was rejected. Conditionally retryable: a
    forced token refresh may resolve it (clock skew / the access token expired but the refresh
    token is still good), so callers try one refresh + retry before declaring a reconnect."""


class OAuthForbidden(OAuthError):
    """A 403 — this grant may not read the endpoint (typically a scope it lacks)."""


class PolarAccessError(OAuthError):
    """A fixed-code Polar registration/access failure with bounded retry metadata."""

    def __init__(self, code: str, *, retry_after_seconds: int | None = None) -> None:
        self.code = code
        self.retry_after_seconds = retry_after_seconds
        super().__init__(code)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


# --- configuration ------------------------------------------------------------


def _credentials(provider: str) -> tuple[str | None, str | None]:
    s = get_settings()
    secret = getattr(s, f"{provider}_client_secret", None)
    if isinstance(secret, SecretStr):
        secret = secret.get_secret_value()
    return getattr(s, f"{provider}_client_id", None), secret


def is_enabled(provider: str) -> bool:
    """A provider is usable only once the operator has set both id and secret."""
    if provider not in PROVIDERS:
        return False
    cid, secret = _credentials(provider)
    return bool(cid and secret)


def _dexcom_base() -> str:
    return (
        "https://sandbox-api.dexcom.com"
        if get_settings().dexcom_use_sandbox
        else "https://api.dexcom.com"
    )


#: Custom app scheme for the Android in-app (Custom Tab / browser) flow. The provider redirects
#: here, the OS routes it back into the app via an intent-filter, and the app POSTs the code to
#: /complete. The operator must register THIS redirect too (alongside the web callback) in each
#: provider's developer console.
NATIVE_REDIRECT_URI = "dossiermd://oauth-callback"


def redirect_uri(native: bool = False) -> str:
    """The registered redirect. The web SPA callback by default; the custom app scheme when the
    flow was started natively (Android). `native` rides the signed state — never client-supplied —
    so authorize and the token exchange always use the SAME redirect_uri (providers require it)."""
    return NATIVE_REDIRECT_URI if native else f"{web_base_url()}/integrations/callback"


_AUTHORIZE_URL: dict[str, str] = {
    "withings": "https://account.withings.com/oauth2_user/authorize2",
    "oura": "https://cloud.ouraring.com/oauth/authorize",
    "fitbit": "https://www.fitbit.com/oauth2/authorize",
    "strava": "https://www.strava.com/oauth/authorize",
    # Verified against Polar's own AccessLink docs (polar.com/accesslink-api,
    # "Authentication") and the official example client (github.com/polarofficial/
    # accesslink-example-python, accesslink/accesslink.py) — not guessed. Distinct from
    # the unrelated "polar.sh" developer-payments product, which uses different hosts.
    "polar": "https://flow.polar.com/oauth2/authorization",
}
_TOKEN_URL: dict[str, str] = {
    "withings": "https://wbsapi.withings.net/v2/oauth2",
    "oura": "https://api.ouraring.com/oauth/token",
    "fitbit": "https://api.fitbit.com/oauth2/token",
    "strava": "https://www.strava.com/oauth/token",
    "polar": "https://polarremote.com/v2/oauth2/token",
}
# Space-separated scopes (each provider parses space-delimited).
_SCOPE: dict[str, str] = {
    "withings": "user.metrics",
    # Oura's official v2 OpenAPI document lists exactly: email personal daily heartrate
    # workout tag session spo2 heart_health
    # (https://cloud.ouraring.com/v2/static/json/openapi-1.41.json). `spo2` replaces the
    # undocumented `spo2Daily`; grants issued under it may not cover daily_spo2, workout or
    # vO2_max, which _fetch_oura therefore reads scope-optionally.
    "oura": "personal daily heartrate spo2 workout heart_health",
    # respiratory_rate + cardio_fitness were added when the Fitbit pull was deepened; grants
    # issued before that lack them and simply skip those endpoints (see _isolate_subfetch).
    "fitbit": "weight heartrate activity oxygen_saturation respiratory_rate cardio_fitness",
    "dexcom": "offline_access",
    # read_all covers private activities; Strava returns workouts, not vitals.
    "strava": "activity:read_all",
    # The one scope AccessLink offers for reading a user's data (polar.com/accesslink-api).
    "polar": "accesslink.read_all",
}


def _authorize_url(provider: str) -> str:
    if provider == "dexcom":
        return f"{_dexcom_base()}/v2/oauth2/login"
    return _AUTHORIZE_URL[provider]


def _token_url(provider: str) -> str:
    if provider == "dexcom":
        return f"{_dexcom_base()}/v2/oauth2/token"
    return _TOKEN_URL[provider]


# --- signed state (CSRF + ties the callback to the originating request) -------


def sign_state(provider: str, family_id, member_id, native: bool = False) -> str:
    s = get_settings()
    payload = {
        "realm": _STATE_REALM,
        "p": provider,
        "f": str(family_id),
        "m": str(member_id),
        "n": native,  # native (custom-scheme) flow — keeps exchange's redirect_uri consistent
        "exp": _now() + datetime.timedelta(minutes=30),
    }
    return jwt.encode(payload, s.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)


def verify_state(state: str, provider: str, family_id) -> tuple[str, bool]:
    """Validate the signed state and return (member_id, native) it was issued for."""
    s = get_settings()
    try:
        # Expiry is judged on this module's clock (`_now`, which stamped it in `sign_state`), not
        # PyJWT's wall clock, so a fixed test clock cannot expire a state it just minted.
        payload = jwt.decode(
            state,
            s.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            options={"verify_exp": False},
        )
    except jwt.InvalidTokenError as exc:
        raise OAuthError("the authorization link expired or is invalid") from exc
    exp = payload.get("exp")
    if not isinstance(exp, int | float) or exp <= _now().timestamp():
        raise OAuthError("the authorization link expired or is invalid")
    if payload.get("realm") != _STATE_REALM or payload.get("p") != provider:
        raise OAuthError("authorization state mismatch")
    if payload.get("f") != str(family_id):
        raise OAuthError("authorization state mismatch")
    return str(payload.get("m")), bool(payload.get("n"))


def build_authorize_url(provider: str, *, state: str, native: bool = False) -> str:
    cid, _ = _credentials(provider)
    params = {
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": redirect_uri(native),
        "scope": _SCOPE[provider],
        "state": state,
    }
    return f"{_authorize_url(provider)}?{urlencode(params)}"


# --- token exchange / refresh -------------------------------------------------


def _bundle(body: dict) -> dict:
    """Normalize a token response into our stored bundle. expires_at is stamped 60s
    early so we refresh before a sync rather than mid-call."""
    try:
        access = body["access_token"]
    except KeyError as exc:
        raise OAuthError("the provider did not return an access token") from exc
    ttl = int(body.get("expires_in", 3600))
    return {
        "access_token": access,
        "refresh_token": body.get("refresh_token"),
        "expires_at": (_now() + datetime.timedelta(seconds=max(ttl - 60, 60))).isoformat(),
        "scope": body.get("scope"),
        "token_type": body.get("token_type", "Bearer"),
        # The vendor account, where the vendor names it: Polar's (needed for registration/access
        # after refresh too), Withings' or Fitbit's.
        "x_user_id": body.get("x_user_id") or body.get("userid") or body.get("user_id"),
    }


async def _post_token(client: httpx.AsyncClient, provider: str, data: dict) -> dict:
    cid, secret = _credentials(provider)
    headers: dict[str, str] = {}
    form = {**data}
    if provider in ("fitbit", "polar"):
        # Both require HTTP Basic auth (base64 client_id:client_secret) rather than form
        # credentials — verified for Polar against polar.com/accesslink-api
        # ("Authentication": "Authorization = Basic auth with base64 encoded string
        # client_id:client_secret"). Fitbit additionally repeats client_id in the form
        # body (its own quirk); Polar's docs list only grant_type/code/redirect_uri.
        token = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
        if provider == "fitbit":
            form["client_id"] = cid or ""
    else:
        form["client_id"] = cid or ""
        form["client_secret"] = secret or ""
    if provider == "withings":
        form["action"] = "requesttoken"  # Withings multiplexes its oauth2 endpoint
    try:
        resp = await client.post(_token_url(provider), data=form, headers=headers)
    except httpx.HTTPError as exc:
        raise OAuthError(f"could not reach {provider}") from exc
    if resp.status_code >= 400:
        raise OAuthError(f"{provider} rejected the authorization ({resp.status_code})")
    body = resp.json() if resp.content else {}
    if provider == "withings":
        if body.get("status") != 0:
            raise OAuthError(f"Withings error {body.get('status')}: {body.get('error')}")
        body = body.get("body") or {}
    return _bundle(body)


async def exchange_code(
    client: httpx.AsyncClient, provider: str, code: str, native: bool = False
) -> dict:
    return await _post_token(
        client,
        provider,
        {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(native)},
    )


# Polar's own AccessLink API base (distinct from the token/authorize hosts above) —
# verified against the official polarofficial/accesslink-example-python client
# (`API_BASE_URL = "https://www.polaraccesslink.com/v3"`) and cross-checked against the
# the provider documentation's mention of Polar's disconnect endpoint, `DELETE {api}/v3/users/
# {provider_user_id}` — same `v3` base.
_POLAR_API_BASE = "https://www.polaraccesslink.com/v3"
_POLAR_MAX_RETRY_AFTER_SECONDS = 6 * 60 * 60
_POLAR_MAX_USER_ID = 2**63 - 1


def _polar_user_id(value: object) -> int:
    if isinstance(value, bool):
        raise PolarAccessError("connection_user_mismatch")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        if value == "0" or value.startswith("0"):
            raise PolarAccessError("connection_user_mismatch")
        parsed = int(value)
    else:
        raise PolarAccessError("connection_user_mismatch")
    if not 0 < parsed <= _POLAR_MAX_USER_ID:
        raise PolarAccessError("connection_user_mismatch")
    return parsed


def _polar_bearer(access_token: str) -> str:
    if (
        not isinstance(access_token, str)
        or not access_token
        or access_token.strip() != access_token
        or not access_token.isascii()
        or not access_token.isprintable()
    ):
        raise PolarAccessError("provider_unauthorized")
    return access_token


def _decode_polar_json(raw: bytes) -> object:
    try:
        return decode_strict_json(raw)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise PolarAccessError("internal_error") from exc


async def _polar_request(
    client: httpx.AsyncClient,
    method: Literal["GET", "POST"],
    path: str,
    *,
    access_token: str,
    payload: object | None = None,
) -> tuple[int, httpx.Headers, bytes | None]:
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Authorization": f"Bearer {access_token}",
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        async with client.stream(
            method,
            f"{_POLAR_API_BASE}{path}",
            headers=headers,
            json=payload,
            follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                return response.status_code, response.headers, None
            try:
                raw = await read_bounded_body(response)
            except BoundedBodyError:
                raise PolarAccessError("internal_error") from None
            return response.status_code, response.headers, raw
    except httpx.TimeoutException:
        raise PolarAccessError("timeout") from None
    except httpx.HTTPError:
        raise PolarAccessError("transient") from None


def _retry_after_seconds(headers: httpx.Headers) -> int | None:
    raw = headers.get("Retry-After")
    if raw is None or len(raw) > 10 or not raw.isascii() or not raw.isdecimal():
        return None
    return min(int(raw), _POLAR_MAX_RETRY_AFTER_SECONDS)


def _raise_polar_status(
    status: int,
    headers: httpx.Headers,
    *,
    not_found_code: str,
) -> None:
    if status in {401, 403}:
        raise PolarAccessError("provider_unauthorized")
    if status == 429:
        raise PolarAccessError(
            "provider_rate_limited",
            retry_after_seconds=_retry_after_seconds(headers),
        )
    if status >= 500:
        raise PolarAccessError("transient")
    if status == 204:
        raise PolarAccessError(not_found_code)
    raise PolarAccessError("internal_error")


def _verified_polar_user(
    raw: bytes | None,
    *,
    expected_provider_user_id: int,
    expected_member_id: str | None,
) -> None:
    if raw is None:
        raise PolarAccessError("internal_error")
    body = _decode_polar_json(raw)
    if not isinstance(body, dict):
        raise PolarAccessError("internal_error")
    returned_user_id = body.get("polar-user-id")
    returned_member_id = body.get("member-id")
    if (
        isinstance(returned_user_id, bool)
        or not isinstance(returned_user_id, int)
        or not isinstance(returned_member_id, str)
        or not returned_member_id
    ):
        raise PolarAccessError("internal_error")
    if returned_user_id != expected_provider_user_id:
        raise PolarAccessError("connection_user_mismatch")
    if expected_member_id is not None and returned_member_id != expected_member_id:
        raise PolarAccessError("connection_user_mismatch")


async def verify_polar_user_access(
    client: httpx.AsyncClient,
    access_token: str,
    *,
    expected_provider_user_id: object,
) -> Literal["verified"]:
    """Verify that this bearer can read its expected Polar account identity."""
    provider_user_id = _polar_user_id(expected_provider_user_id)
    bearer = _polar_bearer(access_token)
    status, headers, raw = await _polar_request(
        client,
        "GET",
        f"/users/{provider_user_id}",
        access_token=bearer,
    )
    if status != 200:
        _raise_polar_status(status, headers, not_found_code="connection_user_mismatch")
    _verified_polar_user(
        raw,
        expected_provider_user_id=provider_user_id,
        expected_member_id=None,
    )
    return "verified"


async def register_polar_user(
    client: httpx.AsyncClient,
    access_token: str,
    member_id: uuid.UUID,
    *,
    expected_provider_user_id: object,
) -> Literal["registered", "already_registered"]:
    """Register one Polar account, or prove an existing same-bearer registration."""
    if not isinstance(member_id, uuid.UUID):
        raise PolarAccessError("connection_user_mismatch")
    provider_user_id = _polar_user_id(expected_provider_user_id)
    bearer = _polar_bearer(access_token)
    status, headers, raw = await _polar_request(
        client,
        "POST",
        "/users",
        access_token=bearer,
        payload={"member-id": str(member_id)},
    )
    if status == 200:
        _verified_polar_user(
            raw,
            expected_provider_user_id=provider_user_id,
            expected_member_id=str(member_id),
        )
        return "registered"
    if status == 409:
        await verify_polar_user_access(
            client,
            bearer,
            expected_provider_user_id=provider_user_id,
        )
        return "already_registered"
    _raise_polar_status(status, headers, not_found_code="internal_error")
    raise AssertionError("unreachable")


async def refresh_tokens(
    client: httpx.AsyncClient,
    provider: str,
    refresh_token: str,
    x_user_id: object | None = None,
) -> dict:
    bundle = await _post_token(
        client, provider, {"grant_type": "refresh_token", "refresh_token": refresh_token}
    )
    # Some providers don't re-issue a refresh token; keep the existing one.
    if not bundle.get("refresh_token"):
        bundle["refresh_token"] = refresh_token
    # Preserve the account identity when a refresh response omits it.
    if bundle.get("x_user_id") is None and x_user_id is not None:
        bundle["x_user_id"] = x_user_id
    return bundle


def _expired(bundle: dict) -> bool:
    exp = bundle.get("expires_at")
    if not exp:
        return True
    try:
        return datetime.datetime.fromisoformat(exp) <= _now()
    except ValueError:
        return True


async def ensure_fresh(client: httpx.AsyncClient, provider: str, bundle: dict) -> dict:
    """Refresh the access token if it's expired (and we have a refresh token)."""
    if _expired(bundle) and bundle.get("refresh_token"):
        return await refresh_tokens(
            client, provider, bundle["refresh_token"], bundle.get("x_user_id")
        )
    return bundle


# --- data mapping (pure) ------------------------------------------------------


# Rows the running mappers skipped, counted for the endpoint being read (_watch_skipped).
_skipped_rows: ContextVar[list[int] | None] = ContextVar("_skipped_rows", default=None)


def _note_skipped(count: int, what: str) -> None:
    """Every mapper reports the malformed rows it left out here, so none is only logged."""
    if not count:
        return
    logger.warning("skipped %d malformed %s row(s)", count, what)
    counter = _skipped_rows.get()
    if counter is not None:
        counter[0] += count


@contextmanager
def _watch_skipped(endpoint: str, skipped: list[str]) -> Iterator[None]:
    """Add ``endpoint`` to ``skipped`` when a mapper run inside notes a skipped row."""
    counter = [0]
    token = _skipped_rows.set(counter)
    try:
        yield
    finally:
        _skipped_rows.reset(token)
        if counter[0] and endpoint not in skipped:
            skipped.append(endpoint)


def _iso(s: str | None) -> datetime.datetime | None:
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt


def _day_stamp(day: str | None) -> datetime.datetime | None:
    """A daily figure (YYYY-MM-DD) at the instant ``day_stamp`` gives its day."""
    if not day:
        return None
    try:
        return day_stamp(datetime.date.fromisoformat(day[:10]))
    except ValueError:
        return None


# Withings measure type -> (metric, custom name, scale applied after value*10^unit).
_WITHINGS_SINGLE: dict[int, tuple[MetricType, str | None, float]] = {
    1: (MetricType.weight, None, 1.0),  # kg
    4: (MetricType.height, None, 100.0),  # metres -> cm
    11: (MetricType.heart_rate, None, 1.0),  # bpm
    54: (MetricType.oxygen_saturation, None, 1.0),  # %
    71: (MetricType.temperature, None, 1.0),  # °C
    6: (MetricType.other, "body_fat", 1.0),  # fat ratio %
    # Body composition + cardiovascular, from the Body Scan / Body Comp scales.
    5: (MetricType.other, "fat_free_mass", 1.0),  # kg
    8: (MetricType.other, "fat_mass", 1.0),  # kg
    76: (MetricType.other, "muscle_mass", 1.0),  # kg
    77: (MetricType.other, "body_water", 1.0),  # kg
    88: (MetricType.other, "bone_mass", 1.0),  # kg
    91: (MetricType.other, "pulse_wave_velocity", 1.0),  # m/s
    123: (MetricType.vo2max, None, 1.0),  # mL/kg/min
}
# Units for the custom-metric Withings types above (the first-class ones use _WITHINGS_UNIT).
_WITHINGS_CUSTOM_UNIT: dict[str, str] = {
    "body_fat": "%",
    "fat_free_mass": "kg",
    "fat_mass": "kg",
    "muscle_mass": "kg",
    "body_water": "kg",
    "bone_mass": "kg",
    "pulse_wave_velocity": "m/s",
}
_WITHINGS_UNIT = {
    MetricType.weight: "kg",
    MetricType.height: "cm",
    MetricType.heart_rate: "bpm",
    MetricType.oxygen_saturation: "%",
    MetricType.temperature: "°C",
    MetricType.vo2max: "mL/kg/min",
}


# One malformed row is skipped and counted; only a wrong top-level shape fails the endpoint.
# The same errors a bad field raises while mapping.
_ROW_ERRORS: tuple[type[Exception], ...] = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    OverflowError,
)


def _map_rows(
    rows: object, what: str, map_row: Callable[[Any], list[ImportedSample]]
) -> list[ImportedSample]:
    if not isinstance(rows, list):
        raise ValueError(f"malformed {what} collection")
    out: list[ImportedSample] = []
    skipped = 0
    for row in rows:
        try:
            out.extend(map_row(row))
        except _ROW_ERRORS:
            skipped += 1
    _note_skipped(skipped, what)
    return out


def _row_number(value: Any) -> float:
    """A vendor number (or numeric text); anything else raises one of ``_ROW_ERRORS``."""
    number = float(value)
    if isinstance(value, bool) or not math.isfinite(number):
        raise ValueError("not a number")
    return number


def _row_instant(at: datetime.datetime | None) -> datetime.datetime:
    if at is None:
        raise ValueError("unreadable time")
    at.astimezone(datetime.UTC)  # OverflowError when the instant has no UTC form
    return at


_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)


def _withings_group(grp: dict[str, Any]) -> list[ImportedSample]:
    # Not ``fromtimestamp``: an oversized value there can raise ``OSError``.
    ts = _EPOCH + datetime.timedelta(seconds=int(grp["date"]))
    out: list[ImportedSample] = []
    skipped = 0
    vals: dict[int, float] = {}
    for m in grp.get("measures") or []:
        try:
            # The exponent is vendor JSON. A bounded plain int only
            # (real units are about -5..0), so ``10 ** unit`` can never build a huge integer.
            unit = m.get("unit", 0)
            if type(unit) is not int or not -10 <= unit <= 10:
                raise ValueError("exponent")
            vals[int(m["type"])] = _row_number(m["value"]) * 10.0**unit
        except _ROW_ERRORS:
            skipped += 1
    for mtype, (metric, custom, scale) in _WITHINGS_SINGLE.items():
        if mtype in vals:
            unit = _WITHINGS_CUSTOM_UNIT.get(custom) if custom else _WITHINGS_UNIT.get(metric)
            out.append(ImportedSample(metric, vals[mtype] * scale, None, unit, ts, custom, None))
    if 10 in vals and 9 in vals:  # systolic + diastolic -> one BP reading
        out.append(
            ImportedSample(MetricType.blood_pressure, vals[10], vals[9], "mmHg", ts, None, None)
        )
    _note_skipped(skipped, "Withings measure")
    return out


def map_withings(body: dict) -> list[ImportedSample]:
    groups = (body.get("body") or body).get("measuregrps") or []
    return _map_rows(groups, "Withings group", _withings_group)


def _oura_heartrate_row(row: dict[str, Any]) -> list[ImportedSample]:
    value = row.get("bpm")
    if value is None:
        return []
    ts = _row_instant(_iso(row.get("timestamp")))
    return [ImportedSample(MetricType.heart_rate, _row_number(value), None, "bpm", ts, None, None)]


def map_oura_heartrate(body: dict) -> list[ImportedSample]:
    return _map_rows(body.get("data") or [], "Oura heart-rate", _oura_heartrate_row)


def _oura_activity_row(row: dict[str, Any]) -> list[ImportedSample]:
    value = row.get("steps")
    if value is None:
        return []
    ts = _row_instant(_day_stamp(row.get("day")))
    return [DayFigure(MetricType.steps, _row_number(value), None, "steps", ts, None, None)]


def map_oura_activity(body: dict) -> list[ImportedSample]:
    return _map_rows(body.get("data") or [], "Oura activity", _oura_activity_row)


def _oura_spo2_row(row: dict[str, Any]) -> list[ImportedSample]:
    value = (row.get("spo2_percentage") or {}).get("average")
    if value is None:
        return []
    ts = _row_instant(_day_stamp(row.get("day")))
    return [DayFigure(MetricType.oxygen_saturation, _row_number(value), None, "%", ts, None, None)]


def map_oura_spo2(body: dict) -> list[ImportedSample]:
    return _map_rows(body.get("data") or [], "Oura SpO2", _oura_spo2_row)


# Oura returns naps alongside overnight sleep; nap physiology is not a resting baseline, so
# only main sleep periods contribute HRV / resting HR / respiratory rate.
_OURA_MAIN_SLEEP = {"long_sleep"}


def _oura_time(value: object) -> datetime.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.utcoffset() is None:
            return None
        # Keep the vendor offset, but require a representable UTC instant for arithmetic.
        result.astimezone(datetime.UTC)
    except (OverflowError, ValueError, TypeError):
        return None
    return result


def _oura_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


_OURA_ACTIVITY_TYPES = {
    "running": "running",
    "trail_running": "running",
    "walking": "walking",
    "hiking": "walking",
    "cycling": "cycling",
    "mountain_biking": "cycling",
    "indoor_cycling": "cycling",
    "swimming": "swimming",
    "rowing": "rowing",
    "indoor_rowing": "rowing",
    "strength_training": "strength_training",
    "weight_training": "strength_training",
    "yoga": "yoga",
    "pilates": "pilates",
    "stretching": "stretching",
    "crossfit": "crossfit",
    "hiit": "hiit",
    "basketball": "sport",
    "football": "sport",
    "soccer": "sport",
    "tennis": "sport",
    "badminton": "sport",
    "volleyball": "sport",
    "golf": "sport",
    "ice_hockey": "sport",
    "skiing": "sport",
}


def map_oura_workouts(body: dict[str, Any]) -> list[PulledWorkout]:
    out: list[PulledWorkout] = []
    skipped = 0
    for row in body.get("data") or []:
        if not isinstance(row, dict):  # a malformed item is skipped, never an endpoint failure
            skipped += 1
            continue
        vendor_id = row.get("id")
        start = _oura_time(row.get("start_datetime"))
        end = _oura_time(row.get("end_datetime"))
        if not isinstance(vendor_id, str) or not vendor_id or len(vendor_id) > 115:
            skipped += 1
            continue
        if start is None or end is None:
            skipped += 1
            continue
        elapsed = int(
            (end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC)).total_seconds()
        )
        if elapsed <= 0:
            skipped += 1
            continue
        utc_offset = start.utcoffset()  # _oura_time guarantees one; mypy can't see that
        if utc_offset is None:
            skipped += 1
            continue
        offset = int(utc_offset.total_seconds() / 60)
        if not -720 <= offset <= 840:
            skipped += 1
            continue
        raw_activity = row.get("activity")
        label = row.get("label")
        if (raw_activity is not None and not isinstance(raw_activity, str)) or (
            label is not None and not isinstance(label, str)
        ):
            skipped += 1
            continue
        activity = raw_activity.strip().lower() if isinstance(raw_activity, str) else ""
        title = label[:200] if isinstance(label, str) and label else None
        distance = _oura_number(row.get("distance"))
        calories = _oura_number(row.get("calories"))
        if (row.get("distance") is not None and distance is None) or (
            row.get("calories") is not None and calories is None
        ):
            skipped += 1
            continue
        out.append(
            PulledWorkout(
                external_id=f"oura:{vendor_id}",
                activity_type=_OURA_ACTIVITY_TYPES.get(activity, "other"),
                title=title,
                start=start,
                end=end,
                tz_offset_min=offset,
                moving_seconds=None,
                elapsed_seconds=elapsed,
                distance_m=distance,
                avg_hr=None,
                max_hr=None,
                elevation_gain_m=None,
                calories=calories,
                route_points=None,
            )
        )
    _note_skipped(skipped, "Oura workout")
    return out


# (full night, asleep total, wake instant, bedtime instant, vendor id): per-day selection.
_SleepKey = tuple[bool, float, datetime.datetime, datetime.datetime, str]


def _oura_sleep_rows(body: dict[str, Any], *, require_night: bool = False) -> list[dict[str, Any]]:
    chosen: dict[datetime.date, tuple[_SleepKey, dict[str, Any]]] = {}
    minimum = datetime.datetime.min.replace(tzinfo=datetime.UTC)
    skipped = 0
    for row in body.get("data") or []:
        # A malformed item is skipped, never an endpoint failure (contract Failure semantics).
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            skipped += 1
            continue
        if row.get("type") not in _OURA_MAIN_SLEEP:
            continue
        start = _oura_time(row.get("bedtime_start"))
        end = _oura_time(row.get("bedtime_end"))
        if row.get("bedtime_start") is not None or row.get("bedtime_end") is not None:
            if start is None or end is None or end <= start:
                skipped += 1
                continue
        # Older scalar records can supply vitals only as a fallback to a full night.
        if require_night and (start is None or end is None):
            skipped += 1
            continue
        raw_day = row.get("day")
        stamp = _day_stamp(raw_day) if isinstance(raw_day, str) else None
        day = end.date() if end else stamp.date() if stamp else None
        if day is None:
            skipped += 1
            continue
        # Validate before selecting: a malformed candidate must not replace a good row.
        # Missing optional vitals still allow partial scalar records from older vendors.
        if any(
            row.get(field) is not None and _oura_number(row[field]) is None
            for field in (
                "total_sleep_duration",
                "average_hrv",
                "lowest_heart_rate",
                "average_breath",
            )
        ):
            skipped += 1
            continue
        total = _oura_number(row.get("total_sleep_duration"))
        if start and end:
            span = (end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC)).total_seconds()
            utc_offset = start.utcoffset()
            if (
                total is None
                or not (0 < total <= min(span, 86400))
                or not (0 < int(total / 60 + 0.5) <= 1440)
                or utc_offset is None
                or not -720 <= int(utc_offset.total_seconds() / 60) <= 840
            ):
                skipped += 1
                continue
        key: _SleepKey = (
            start is not None and end is not None,
            total or 0.0,
            end.astimezone(datetime.UTC) if end else minimum,
            start.astimezone(datetime.UTC) if start else minimum,
            str(row.get("id") or ""),
        )
        if day not in chosen or key > chosen[day][0]:
            chosen[day] = (key, row)
    _note_skipped(skipped, "Oura sleep")
    return [chosen[day][1] for day in sorted(chosen)]


def map_oura_nights(body: dict[str, Any]) -> list[PulledNight]:
    out: list[PulledNight] = []
    codes = {"1": "deep", "2": "light", "3": "rem", "4": "awake"}
    skipped = 0
    for row in _oura_sleep_rows(body, require_night=True):
        start = _oura_time(row.get("bedtime_start"))
        end = _oura_time(row.get("bedtime_end"))
        total = _oura_number(row.get("total_sleep_duration"))
        if start is None or end is None or total is None:
            skipped += 1
            continue
        anchor = start.astimezone(datetime.UTC)
        limit = end.astimezone(datetime.UTC)
        span = (limit - anchor).total_seconds()
        duration = int(total / 60 + 0.5)
        if not (0 < total <= min(span, 86400)) or not (0 < duration <= 1440):
            skipped += 1
            continue
        pattern = row.get("sleep_phase_30_sec")
        interval = 30
        if not isinstance(pattern, str) or not pattern:
            pattern = row.get("sleep_phase_5_min")
            interval = 300
        segments: list[SleepSegment] = []
        if isinstance(pattern, str):
            # Bound iteration even for a corrupt enormous string; do not pad a short one.
            count = min(len(pattern), math.ceil(span / interval))
            for index in range(count):
                at = anchor + datetime.timedelta(seconds=index * interval)
                stop = at + datetime.timedelta(seconds=min(interval, (limit - at).total_seconds()))
                stage = codes.get(pattern[index])
                if stage is None:
                    continue
                if segments and segments[-1].stage == stage and segments[-1].end == at:
                    segments[-1].end = stop
                else:
                    segments.append(SleepSegment(stage, at, stop))
        utc_offset = start.utcoffset()  # _oura_time guarantees one; mypy can't see that
        if utc_offset is None:
            skipped += 1
            continue
        offset = int(utc_offset.total_seconds() / 60)
        if not -720 <= offset <= 840:
            skipped += 1
            continue
        out.append(PulledNight(start, end, offset, duration, segments))
    _note_skipped(skipped, "Oura sleep")
    return out


def map_oura_sleep(body: dict[str, Any]) -> list[ImportedSample]:
    """Overnight-derived vitals from Oura's detailed sleep periods.

    These are THE readiness inputs — `average_hrv` is RMSSD (so it lands on `hrv`, never
    `hrv_sdnn`), and Oura's `lowest_heart_rate` is its overnight resting-HR proxy. Stamped at
    the sleep DAY (``day_stamp``) rather than bedtime so one night yields one point per series and
    re-syncing the same night overwrites rather than duplicating.

    The same detailed collection also feeds map_oura_nights through FetchResult.nights.
    """
    out: list[ImportedSample] = []
    skipped = 0
    for r in _oura_sleep_rows(body):
        day = r.get("day")
        ts = _day_stamp(day) if isinstance(day, str) else None
        if ts is None:
            skipped += 1
            continue
        samples: list[ImportedSample] = []
        for key, metric, unit in [
            ("average_hrv", MetricType.hrv, "ms"),
            ("lowest_heart_rate", MetricType.resting_heart_rate, "bpm"),
            ("average_breath", MetricType.respiratory_rate, "/min"),
        ]:
            value = r.get(key)
            if value is None:
                continue
            value = _oura_number(value)
            if value is None:
                break
            samples.append(DayFigure(metric, value, None, unit, ts, None, None))
        else:
            out.extend(samples)
            continue
        skipped += 1
    _note_skipped(skipped, "Oura sleep")
    return out


def _oura_readiness_row(row: dict[str, Any]) -> list[ImportedSample]:
    """Oura's nightly skin-temperature DEVIATION (°C relative to the wearer's own baseline).

    Stays a custom metric on purpose: it is a delta, not an absolute body temperature, so
    filing it under `MetricType.temperature` would put a −0.2 next to a 36.8 in the same
    series and shade it against the fever band.
    """
    value = row.get("temperature_deviation")
    if value is None:
        return []
    ts = _row_instant(_day_stamp(row.get("day")))
    return [
        DayFigure(
            MetricType.other, _row_number(value), None, "°C", ts, "temperature_deviation", None
        )
    ]


def map_oura_readiness(body: dict) -> list[ImportedSample]:
    return _map_rows(body.get("data") or [], "Oura readiness", _oura_readiness_row)


def map_oura_vo2max(body: dict[str, Any]) -> list[ImportedSample]:
    out: list[ImportedSample] = []
    skipped = 0
    for r in body.get("data") or []:
        if not isinstance(r, dict):
            skipped += 1
            continue
        stamp, day, value = r.get("timestamp"), r.get("day"), r.get("vo2_max")
        if value is None:
            continue  # no estimate that day: no data, not a malformed row
        at = _iso(stamp) if isinstance(stamp, str) else None
        ts = at or (_day_stamp(day) if isinstance(day, str) else None)
        if ts is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            skipped += 1
            continue
        try:
            # Verify the instant is representable downstream without losing its offset.
            ts.astimezone(datetime.UTC)
            value = float(value)
        except (OverflowError, ValueError, TypeError):
            skipped += 1
            continue
        if not math.isfinite(value):
            skipped += 1
            continue
        kind = ImportedSample if at else DayFigure
        out.append(kind(MetricType.vo2max, value, None, "mL/kg/min", ts, None, None))
    _note_skipped(skipped, "Oura VO2max")
    return out


def map_fitbit_weight(body: dict) -> list[ImportedSample]:
    out: list[ImportedSample] = []
    for r in body.get("weight") or []:
        ts = _iso(f"{r.get('date', '')}T{r.get('time', '00:00:00')}")
        if ts is None:
            continue
        if r.get("weight") is not None:
            out.append(
                ImportedSample(MetricType.weight, float(r["weight"]), None, None, ts, None, None)
            )
        if r.get("bmi") is not None:
            out.append(ImportedSample(MetricType.bmi, float(r["bmi"]), None, None, ts, None, None))
    return out


def map_fitbit_steps(body: dict) -> list[ImportedSample]:
    out: list[ImportedSample] = []
    for r in body.get("activities-steps") or []:
        ts = _day_stamp(r.get("dateTime"))
        if ts is not None and r.get("value") not in (None, ""):
            out.append(
                ImportedSample(MetricType.steps, float(r["value"]), None, "steps", ts, None, None)
            )
    return out


def map_fitbit_rhr(body: dict) -> list[ImportedSample]:
    out: list[ImportedSample] = []
    for r in body.get("activities-heart") or []:
        ts = _day_stamp(r.get("dateTime"))
        rhr = (r.get("value") or {}).get("restingHeartRate")
        if ts is not None and rhr is not None:
            out.append(
                ImportedSample(
                    MetricType.resting_heart_rate, float(rhr), None, "bpm", ts, None, None
                )
            )
    return out


def map_fitbit_hrv(body: dict) -> list[ImportedSample]:
    """Fitbit reports `dailyRmssd` — RMSSD, so it lands on `hrv` (never `hrv_sdnn`)."""
    out: list[ImportedSample] = []
    for r in body.get("hrv") or []:
        ts = _day_stamp(r.get("dateTime"))
        rmssd = (r.get("value") or {}).get("dailyRmssd")
        if ts is not None and rmssd is not None:
            out.append(ImportedSample(MetricType.hrv, float(rmssd), None, "ms", ts, None, None))
    return out


def map_fitbit_spo2(body: dict) -> list[ImportedSample]:
    # This endpoint answers a bare list for a date range (not an object like the others).
    rows = body if isinstance(body, list) else body.get("spo2") or []
    out: list[ImportedSample] = []
    for r in rows:
        ts = _day_stamp(r.get("dateTime"))
        avg = (r.get("value") or {}).get("avg")
        if ts is not None and avg is not None:
            out.append(
                ImportedSample(MetricType.oxygen_saturation, float(avg), None, "%", ts, None, None)
            )
    return out


def map_fitbit_breathing(body: dict) -> list[ImportedSample]:
    out: list[ImportedSample] = []
    for r in body.get("br") or []:
        ts = _day_stamp(r.get("dateTime"))
        br = (r.get("value") or {}).get("breathingRate")
        if ts is not None and br is not None:
            out.append(
                ImportedSample(MetricType.respiratory_rate, float(br), None, "/min", ts, None, None)
            )
    return out


def map_fitbit_calories(body: dict) -> list[ImportedSample]:
    out: list[ImportedSample] = []
    for r in body.get("activities-calories") or []:
        ts = _day_stamp(r.get("dateTime"))
        if ts is not None and r.get("value") not in (None, ""):
            out.append(
                ImportedSample(
                    MetricType.calories_burned, float(r["value"]), None, "kcal", ts, None, None
                )
            )
    return out


def map_fitbit_vo2max(body: dict) -> list[ImportedSample]:
    """Fitbit calls VO₂ max "cardio fitness score" and may answer a single value or a range."""
    out: list[ImportedSample] = []
    for r in body.get("cardioScore") or []:
        ts = _day_stamp(r.get("dateTime"))
        raw = (r.get("value") or {}).get("vo2Max")
        if ts is None or raw in (None, ""):
            continue
        # Fitbit reports either "42.5" or a banded "40-44"; take the midpoint of a band.
        text = str(raw)
        try:
            if "-" in text:
                lo, hi = (float(p) for p in text.split("-", 1))
                val = (lo + hi) / 2
            else:
                val = float(text)
        except ValueError:
            continue
        out.append(ImportedSample(MetricType.vo2max, val, None, "mL/kg/min", ts, None, None))
    return out


def _dexcom_row(row: dict[str, Any]) -> list[ImportedSample]:
    value = row.get("value")
    if value is None:
        return []
    ts = _row_instant(_iso(row.get("systemTime") or row.get("displayTime")))
    unit = "mmol/L" if "mmol" in str(row.get("unit", "")).lower() else "mg/dL"
    return [
        ImportedSample(MetricType.blood_glucose, _row_number(value), None, unit, ts, None, None)
    ]


def map_dexcom(body: dict) -> list[ImportedSample]:
    return _map_rows(body.get("records") or body.get("egvs") or [], "Dexcom", _dexcom_row)


def _polar_at(value: str) -> datetime.datetime:
    at = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if at.tzinfo is None:
        at = at.replace(tzinfo=datetime.UTC)
    return at.astimezone(datetime.UTC)


def _polar_sample(
    metric: MetricType, value: float, unit: str, at: datetime.datetime, custom: str | None = None
) -> ImportedSample:
    return ImportedSample(metric, float(value), None, unit, at, custom, None)


def _polar_hr_day(row: dict[str, Any]) -> list[ImportedSample]:
    day = _polar_at(row["date"]).date()

    def point(sample: dict[str, Any]) -> list[ImportedSample]:
        if sample.get("heart_rate") is None:
            return []
        clock = datetime.time.fromisoformat(sample["sample_time"])
        at = datetime.datetime.combine(day, clock, tzinfo=datetime.UTC)
        return [_polar_sample(MetricType.heart_rate, sample["heart_rate"], "bpm", at)]

    return _map_rows(row.get("heart_rate_samples", []), "Polar heart-rate sample", point)


def map_polar_continuous_hr(body: object) -> list[ImportedSample]:
    """Accepts the documented single-day object, a ``heart_rates`` envelope, or a bare list
    of day objects (the range response's shape is not yet hardware-verified)."""
    if isinstance(body, dict):
        if "heart_rates" in body:
            days = body["heart_rates"]
        elif "date" in body and isinstance(body.get("heart_rate_samples"), list):
            days = [body]
        else:
            raise ValueError("malformed Polar heart-rate day collection")
    else:
        days = body
    return _map_rows(days, "Polar heart-rate day", _polar_hr_day)


def _polar_spo2_row(row: dict[str, Any]) -> list[ImportedSample]:
    if row.get("test_status") != "SPO2_TEST_PASSED":
        return []
    at = datetime.datetime.fromtimestamp(float(row["test_time"]), tz=datetime.UTC)
    # Not `field`: this module imports dataclasses.field (ruff F402).
    return [
        _polar_sample(metric, row[key], unit, at)
        for key, metric, unit in [
            ("blood_oxygen_percent", MetricType.oxygen_saturation, "%"),
            ("heart_rate_variability_ms", MetricType.hrv, "ms"),
        ]
        if row.get(key) is not None
    ]


def map_polar_spo2(body: object) -> list[ImportedSample]:
    return _map_rows(body, "Polar SpO2", _polar_spo2_row)


_POLAR_BODY_TEMPERATURE = {
    "TM_CORE_TEMPERATURE": (MetricType.temperature, None),
    "TM_SKIN_TEMPERATURE": (MetricType.other, "skin_temperature"),
}


def _polar_body_temperature_row(row: dict[str, Any]) -> list[ImportedSample]:
    identity = _POLAR_BODY_TEMPERATURE.get(str(row.get("measurement_type")))
    if identity is None:
        return []
    metric, custom = identity
    start = _polar_at(row["start_time"])

    def point(sample: dict[str, Any]) -> list[ImportedSample]:
        if sample.get("temperature_celsius") is None:
            return []
        at = start + datetime.timedelta(
            milliseconds=sample.get("recording_time_delta_milliseconds") or 0
        )
        return [_polar_sample(metric, sample["temperature_celsius"], "°C", at, custom)]

    return _map_rows(row.get("samples", []), "Polar temperature sample", point)


def map_polar_body_temperature(body: object) -> list[ImportedSample]:
    return _map_rows(body, "Polar body temperature", _polar_body_temperature_row)


def _polar_skin_temperature_row(row: dict[str, Any]) -> list[ImportedSample]:
    at = _row_instant(_day_stamp(row["sleep_date"]))
    return [
        DayFigure(MetricType.other, float(row[key]), None, "°C", at, custom, None)
        for key, custom in [
            ("sleep_time_skin_temperature_celsius", "skin_temperature"),
            ("deviation_from_baseline_celsius", "temperature_deviation"),
        ]
        if row.get(key) is not None
    ]


def map_polar_sleep_skin_temperature(body: object) -> list[ImportedSample]:
    return _map_rows(body, "Polar sleep skin temperature", _polar_skin_temperature_row)


_POLAR_SLEEP_STAGES = {0: "awake", 1: "rem", 2: "light", 3: "light", 4: "deep"}


def _polar_sleep_stages(
    body: dict[str, Any], start: datetime.datetime, end: datetime.datetime
) -> list[SleepSegment]:
    # Clock-only keys cannot establish stage chronology across an offset change.
    if start.utcoffset() != end.utcoffset():
        return []
    raw = body.get("hypnogram")
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise TypeError("Polar hypnogram must be a clock dictionary")
    clocks: dict[datetime.time, object] = {}
    for key, code in raw.items():
        if not isinstance(key, str) or len(key) not in (5, 8):
            raise ValueError("Invalid Polar sleep clock")
        clock = datetime.time.fromisoformat(key)
        if clock.tzinfo is not None or clock in clocks:
            raise ValueError("Ambiguous Polar sleep clock")
        clocks[clock] = code
    # Keys are minute-truncated: anchor on the start's minute, or a "00:39" key for a
    # 00:39:07 start sorts after the wrap and the night's first stage is dropped.
    anchor_clock = start.replace(second=0, microsecond=0).timetz().replace(tzinfo=None)
    ordered = sorted(clocks, key=lambda clock: (clock < anchor_clock, clock))
    current_date = start.date()
    previous_clock = anchor_clock
    entries: list[tuple[datetime.datetime, object]] = []
    for clock in ordered:
        if clock < previous_clock:
            current_date += datetime.timedelta(days=1)
        at = datetime.datetime.combine(current_date, clock, tzinfo=start.tzinfo)
        entries.append((at, clocks[clock]))
        previous_clock = clock
    stages: list[SleepSegment] = []
    for index, (at, code) in enumerate(entries):
        next_at = entries[index + 1][0] if index + 1 < len(entries) else end
        left, right = max(at, start), min(next_at, end)
        # JSON stage codes are integers; strings and booleans are not stage numbers.
        stage = _POLAR_SLEEP_STAGES.get(code) if type(code) is int else None
        if stage is None or right <= left:
            continue
        if stages and stages[-1].stage == stage and stages[-1].end == left:
            stages[-1].end = right
        else:
            stages.append(SleepSegment(stage=stage, start=left, end=right))
    return stages


def map_polar_sleep(body: dict[str, Any]) -> PulledNight | None:
    start_value, end_value = body.get("sleep_start_time"), body.get("sleep_end_time")
    if not isinstance(start_value, str) or not isinstance(end_value, str):
        raise ValueError("Polar sleep bounds must be strings")
    start = datetime.datetime.fromisoformat(start_value.replace("Z", "+00:00"))
    end = datetime.datetime.fromisoformat(end_value.replace("Z", "+00:00"))
    start_offset = start.utcoffset()
    if start_offset is None or end.utcoffset() is None:
        raise ValueError("Polar sleep requires explicit offsets")
    if not datetime.timedelta(0) < end - start <= datetime.timedelta(days=1):
        raise ValueError("Invalid Polar sleep bounds")
    raw_totals = [body.get(key) for key in ("light_sleep", "deep_sleep", "rem_sleep")]
    totals = [0 if value is None else value for value in raw_totals]
    if any(type(value) is not int or value < 0 for value in totals):
        raise ValueError("Invalid Polar sleep stage total")
    asleep_seconds = sum(totals)
    if asleep_seconds > (end - start).total_seconds():
        raise ValueError("Polar sleep exceeds time in bed")
    duration_min = int(round(asleep_seconds / 60))
    if duration_min <= 0:
        return None
    if duration_min > 1440:
        raise ValueError("Polar sleep exceeds 24 hours")
    return PulledNight(
        start=start,
        end=end,
        tz_offset_min=int(start_offset.total_seconds() / 60),
        duration_min=duration_min,
        stages=_polar_sleep_stages(body, start, end),
    )


# Adapted from Open Wearables backend/app/constants/workout_types/polar.py,
# revision 5ce666f040dd2e043e608d166c54bacbea309c44 (MIT).
# Copyright (c) 2025 Momentum
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
_POLAR_ACTIVITY_TYPES: dict[tuple[str, str | None], str] = {
    ("RUNNING", None): "running",
    ("RUNNING", "RUNNING_ROAD"): "running",
    ("RUNNING", "RUNNING_TRAIL"): "running",
    ("RUNNING", "RUNNING_TREADMILL"): "running",
    ("CYCLING", None): "cycling",
    ("CYCLING", "CYCLING_ROAD"): "cycling",
    ("CYCLING", "CYCLING_MOUNTAIN"): "cycling",
    ("CYCLING", "CYCLING_INDOOR"): "cycling",
    ("CYCLING", "INDOOR_CYCLING"): "cycling",
    ("OTHER", "CYCLING_MOUNTAIN_BIKE"): "cycling",
    ("OTHER", "CYCLING_CYCLOCROSS"): "cycling",
    ("SWIMMING", None): "swimming",
    ("SWIMMING", "SWIMMING_POOL"): "swimming",
    ("SWIMMING", "SWIMMING_OPEN_WATER"): "swimming",
    ("OTHER", "AQUATICS_SWIMMING"): "swimming",
    ("WALKING", None): "walking",
    ("OTHER", "WALKING"): "walking",
    ("OTHER", "WALKING_NORDIC"): "walking",
    ("OTHER", "HIKING"): "walking",
    ("OTHER", "MOUNTAINEERING"): "sport",
    ("OTHER", "WINTERSPORTS_CROSS_COUNTRY_SKIING"): "sport",
    ("OTHER", "WINTERSPORTS_ALPINE_SKIING"): "sport",
    ("OTHER", "WINTERSPORTS_BACKCOUNTRY_SKIING"): "sport",
    ("OTHER", "WINTERSPORTS_DOWNHILL_SKIING"): "sport",
    ("OTHER", "WINTERSPORTS_SNOWBOARDING"): "sport",
    ("OTHER", "WINTERSPORTS_SNOWSHOEING"): "sport",
    ("OTHER", "WINTERSPORTS_ICE_SKATING"): "sport",
    ("STRENGTH_TRAINING", None): "strength_training",
    ("OTHER", "FITNESS_CARDIO"): "cardio",
    ("OTHER", "JUMP_ROPE"): "cardio",
    ("OTHER", "FITNESS_ELLIPTICAL"): "cardio",
    ("OTHER", "FITNESS_INDOOR_ROWING"): "rowing",
    ("OTHER", "FITNESS_STAIR_CLIMBING"): "cardio",
    ("OTHER", "WATERSPORTS_ROWING"): "rowing",
    ("OTHER", "WATERSPORTS_KAYAKING"): "sport",
    ("OTHER", "WATERSPORTS_CANOEING"): "sport",
    ("OTHER", "WATERSPORTS_STAND_UP_PADDLING"): "sport",
    ("OTHER", "WATERSPORTS_SURFING"): "sport",
    ("OTHER", "WATERSPORTS_KITESURFING"): "sport",
    ("OTHER", "WATERSPORTS_WINDSURFING"): "sport",
    ("OTHER", "WATERSPORTS_SAILING"): "sport",
    ("OTHER", "WATERSPORTS_WATERSKI"): "sport",
    ("BASKETBALL", None): "sport",
    ("SOCCER", None): "sport",
    ("OTHER", "TEAMSPORTS_SOCCER"): "sport",
    ("OTHER", "TEAMSPORTS_FOOTBALL"): "sport",
    ("OTHER", "TEAMSPORTS_AMERICAN_FOOTBALL"): "sport",
    ("OTHER", "TEAMSPORTS_BASEBALL"): "sport",
    ("OTHER", "TEAMSPORTS_BASKETBALL"): "sport",
    ("OTHER", "TEAMSPORTS_VOLLEYBALL"): "sport",
    ("OTHER", "TEAMSPORTS_HANDBALL"): "sport",
    ("OTHER", "TEAMSPORTS_RUGBY"): "sport",
    ("OTHER", "TEAMSPORTS_HOCKEY"): "sport",
    ("OTHER", "TEAMSPORTS_FLOORBALL"): "sport",
    ("TENNIS", None): "sport",
    ("OTHER", "RACKET_SPORTS_TENNIS"): "sport",
    ("OTHER", "RACKET_SPORTS_BADMINTON"): "sport",
    ("OTHER", "RACKET_SPORTS_SQUASH"): "sport",
    ("OTHER", "RACKET_SPORTS_TABLE_TENNIS"): "sport",
    ("OTHER", "RACKET_SPORTS_PADEL"): "sport",
    ("OTHER", "FITNESS_YOGA"): "yoga",
    ("OTHER", "FITNESS_PILATES"): "pilates",
    ("OTHER", "FITNESS_STRETCHING"): "stretching",
    ("OTHER", "COMBAT_SPORTS_BOXING"): "sport",
    ("OTHER", "COMBAT_SPORTS_MARTIAL_ARTS"): "sport",
    ("OTHER", "KICKBOXING_MARTIAL_ARTS"): "sport",
    ("OTHER", "OUTDOOR_CLIMBING"): "sport",
    ("OTHER", "INDOOR_CLIMBING"): "sport",
    ("OTHER", "ORIENTEERING"): "sport",
    ("OTHER", "GOLF"): "sport",
    ("OTHER", "INLINE_SKATING"): "sport",
    ("OTHER", "SKATEBOARDING"): "sport",
    ("OTHER", "HORSEBACK_RIDING"): "sport",
    ("MULTISPORT", None): "mixed",
    ("OTHER", "TRIATHLON"): "mixed",
    ("OTHER", "MOTORSPORTS"): "sport",
    ("OTHER", "DANCE"): "sport",
    ("OTHER", None): "other",
}


def _polar_activity_type(sport: object, detailed: object) -> str:
    if (sport is not None and not isinstance(sport, str)) or (
        detailed is not None and not isinstance(detailed, str)
    ):
        return "sport"
    sport = sport or "OTHER"
    return _POLAR_ACTIVITY_TYPES.get(
        (sport, detailed), _POLAR_ACTIVITY_TYPES.get((sport, None), "sport")
    )


_POLAR_DURATION = re.compile(
    r"P(?:(?P<weeks>\d+(?:\.\d+)?)W|"
    r"(?:(?P<days>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<hours>\d+(?:\.\d+)?)H)?"
    r"(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?)"
)


def _polar_duration(value: str, *, allow_zero: bool = False) -> datetime.timedelta:
    match = _POLAR_DURATION.fullmatch(value)
    if match is None or value.endswith("T") or not any(match.groupdict().values()):
        raise ValueError("Invalid Polar exercise duration")
    units = {"weeks": 604800, "days": 86400, "hours": 3600, "minutes": 60, "seconds": 1}
    seconds = sum(float(match[name] or 0) * scale for name, scale in units.items())
    if not math.isfinite(seconds) or seconds < 0 or (seconds == 0 and not allow_zero):
        raise ValueError("Invalid Polar exercise duration")
    try:
        return datetime.timedelta(seconds=seconds)
    except OverflowError as exc:
        raise ValueError("Invalid Polar exercise duration") from exc


def _polar_exercise_start(value: str, offset: object) -> datetime.datetime:
    if type(offset) is not int or not -1439 <= offset <= 1439:
        raise ValueError("Invalid Polar exercise offset")
    if "T" not in value:
        raise ValueError("Polar exercise start must include a time")
    zone = datetime.timezone(datetime.timedelta(minutes=offset))
    start = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if start.utcoffset() is None:
        return start.replace(tzinfo=zone)
    if start.utcoffset() != zone.utcoffset(None):
        raise ValueError("Conflicting Polar exercise offsets")
    return start.astimezone(zone)


def _polar_optional_number(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("Invalid Polar exercise number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("Invalid Polar exercise number")
    return number


def _polar_route_time(value: object, start: datetime.datetime) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return (start + _polar_duration(value, allow_zero=True)).timestamp()
    except (ValueError, OverflowError):
        return None  # an invalid optional clock must not cost us the coordinate


def _polar_route(raw: object, start: datetime.datetime) -> tuple[list[dict[str, Any]] | None, bool]:
    if raw is None:
        return None, False
    if not isinstance(raw, list):
        raise TypeError("Invalid Polar exercise route")
    route_truncated = len(raw) > MAX_ROUTE_POINTS
    points: list[dict[str, Any]] = []
    for point in raw[:MAX_ROUTE_POINTS]:
        if not isinstance(point, dict):
            continue
        if point.get("latitude") is None or point.get("longitude") is None:
            continue
        mapped: dict[str, Any] = {"lat": point["latitude"], "lng": point["longitude"]}
        at = _polar_route_time(point.get("time"), start)
        if at is not None:
            mapped["t"] = at
        points.append(mapped)
    return valid_route_points(points) or None, route_truncated


def map_polar_exercise(body: dict[str, Any]) -> PulledWorkout | None:
    external = body.get("id")
    start_value = body.get("start_time")
    offset = body.get("start_time_utc_offset")
    duration_value = body.get("duration")
    # Every AccessLink exercise field is `required: false`. An exercise that cannot be
    # identified or placed in time is skipped, never guessed.
    if not external or not start_value or offset is None or not duration_value:
        return None
    if not isinstance(external, str) or len(external) > 114:
        raise ValueError("Invalid Polar exercise identity")
    if not isinstance(start_value, str) or not isinstance(duration_value, str):
        raise ValueError("Polar exercise start and duration must be strings")
    start = _polar_exercise_start(start_value, offset)
    duration = _polar_duration(duration_value)
    hr = body.get("heart_rate") or {}
    if not isinstance(hr, dict):
        raise TypeError("Invalid Polar exercise heart rate")
    avg = _polar_optional_number(hr.get("average"))
    maximum = _polar_optional_number(hr.get("maximum"))
    return PulledWorkout(
        external_id=f"polar:{external}",
        activity_type=_polar_activity_type(body.get("sport"), body.get("detailed_sport_info")),
        title=None,
        start=start,
        end=start + duration,
        tz_offset_min=offset,
        moving_seconds=None,
        elapsed_seconds=int(duration.total_seconds()),
        distance_m=_polar_optional_number(body.get("distance")),
        avg_hr=int(avg) if avg is not None else None,
        max_hr=int(maximum) if maximum is not None else None,
        elevation_gain_m=None,
        calories=_polar_optional_number(body.get("calories")),
        route_points=None,
        route_truncated=False,
    )


# --- per-provider fetch (network) ---------------------------------------------


RATE_LIMIT_MAX_ATTEMPTS = 3
RATE_LIMIT_MAX_WAIT_S = 60
# Retry-After seconds one sync may still sleep, shared by every request in it (set by
# ``sync_oauth_integration``). ``None`` outside a sync: only the per-request bounds apply.
_retry_sleep_left: ContextVar[list[float] | None] = ContextVar("_retry_sleep_left", default=None)

# Failure semantics: every per-endpoint ``except`` in this module catches
# exactly this tuple and hands the error to ``_classify_subfetch_error``. ``OAuthUnauthorized``
# is an ``OAuthError`` but is always re-raised there, so the sync-level refresh-and-retry runs.
_SUBFETCH_ERRORS: tuple[type[Exception], ...] = (
    OAuthError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    json.JSONDecodeError,
)


def _classify_subfetch_error(
    exc: Exception,
    *,
    name: str,
    failures: list[str] | None,
    unavailable: list[str] | None = None,
    scope_optional: bool = False,
) -> None:
    """Record one sub-fetch error per the contract's failure semantics.

    A 401 re-raises. A 403 on a scope-optional endpoint (one added after older, narrower
    grants were issued) is ``unavailable``: logged at info, never holding the cursor. Anything
    else is a cursor-holding failure. Every pager and loop calls this.
    """
    if isinstance(exc, OAuthUnauthorized):
        raise exc
    if scope_optional and isinstance(exc, OAuthForbidden):
        if unavailable is not None and name not in unavailable:
            unavailable.append(name)
        logger.info("sub-endpoint not covered by this grant (%s)", name)
        return
    if failures is not None and name not in failures:
        failures.append(name)
    logger.warning("sub-endpoint failed (%s): %s", name, type(exc).__name__)


def _rate_limit_wait(headers: httpx.Headers) -> float | None:
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    raw = raw.strip()
    try:
        if raw.isascii() and raw.isdecimal():
            wait = float(raw)
        else:
            retry_at = parsedate_to_datetime(raw)
            if retry_at.tzinfo is None:
                return None
            wait = max(0.0, (retry_at - _now()).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None
    return wait if 0 <= wait <= RATE_LIMIT_MAX_WAIT_S else None


async def _request_json(
    client: httpx.AsyncClient,
    url: str,
    token: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    bounded: bool = False,
    max_bytes: int = DATA_MAX_BYTES,
    not_found_empty: bool = False,
) -> Any:
    """One provider data read with a bounded 429 retry; ``None`` means no content.

    ``bounded`` selects the identity-encoded, size-capped, duplicate-key-rejecting parse,
    capped at ``max_bytes`` (data reads: ``DATA_MAX_BYTES``; registration/control bodies keep
    ``read_bounded_body``'s 1 MiB default through ``_polar_request``). ``not_found_empty`` is
    only for endpoints that DOCUMENT a 404 as "no data" (Polar's dated details); elsewhere a
    404 is a failure.
    """
    headers = {"Authorization": f"Bearer {token}"}
    if bounded:
        headers.update({"Accept": "application/json", "Accept-Encoding": "identity"})
    for attempt in range(RATE_LIMIT_MAX_ATTEMPTS):
        wait: float | None = None
        try:
            async with client.stream(
                method, url, headers=headers, params=params, data=data, follow_redirects=False
            ) as response:
                status = response.status_code
                if status == 401:
                    raise OAuthUnauthorized("the connection was revoked — reconnect the provider")
                if status == 403:
                    raise OAuthForbidden("the provider refused this endpoint (403)")
                if status == 404 and not_found_empty:
                    return None
                if status == 429:
                    wait = _rate_limit_wait(response.headers)
                elif status >= 300:
                    raise OAuthError(f"the provider returned an error ({status})")
                elif status == 204:
                    return None
                else:
                    try:
                        raw = (
                            await read_bounded_body(response, limit=max_bytes)
                            if bounded
                            else await response.aread()
                        )
                    except BoundedBodyError as exc:
                        raise OAuthError("invalid bounded provider response") from exc
                    if not raw:
                        return None
                    body = decode_strict_json(raw) if bounded else json.loads(raw)
                    if body is None:
                        raise ValueError("null provider response")
                    return body
        except httpx.HTTPError as exc:
            raise OAuthError("could not reach the provider") from exc
        left = _retry_sleep_left.get()
        if (
            wait is None
            or attempt + 1 == RATE_LIMIT_MAX_ATTEMPTS
            or (left is not None and wait > left[0])
        ):
            raise OAuthError("rate_limited")
        if left is not None:
            left[0] -= wait  # one sync sleeps at most RATE_LIMIT_MAX_WAIT_S in total
        await asyncio.sleep(wait)
    raise AssertionError("unreachable")


async def _get_json(
    client: httpx.AsyncClient, url: str, token: str, params: dict[str, Any] | None = None
) -> Any:
    return await _request_json(client, url, token, params=params, bounded=True)


async def _isolate_subfetch(
    out: list[ImportedSample],
    client: httpx.AsyncClient,
    url: str,
    token: str,
    params: dict[str, Any] | None,
    mapper: Callable[[Any], list[ImportedSample]],
    *,
    scope_optional: bool = False,
    failures: list[str] | None = None,
    unavailable: list[str] | None = None,
    name: str | None = None,
    cursor_key: str | None = None,
    collection_keys: tuple[str, ...] = (),
    allow_bare_list: bool = False,
    bounded: bool = False,
    max_bytes: int = DATA_MAX_BYTES,
    not_found_empty: bool = False,
    on_complete: Callable[[], list[ImportedSample]] | None = None,
    skipped: list[str] | None = None,
) -> None:
    """Fetch + map ONE provider sub-endpoint (every page of it) into ``out``.

    Errors are classified by ``_classify_subfetch_error``: a 401 propagates so the
    sync-level refresh + retry runs; a 403 on a
    ``scope_optional`` endpoint is ``unavailable``; every other error is a cursor-holding
    failure. Pages already mapped stay in ``out`` either way. ``on_complete`` runs only
    after successful termination, including a 204 or an empty body.
    """
    endpoint = name or url.rsplit("/", 1)[-1]
    query = dict(params or {})
    seen: set[str] = set()
    skipped = [] if skipped is None else skipped
    try:
        while True:
            body = await _request_json(
                client,
                url,
                token,
                params=query,
                bounded=bounded,
                max_bytes=max_bytes,
                not_found_empty=not_found_empty,
            )
            if body is None:
                break
            if cursor_key and (
                not isinstance(body, dict) or not isinstance(body.get("data"), list)
            ):
                raise ValueError("malformed collection")
            if collection_keys and not (allow_bare_list and isinstance(body, list)):
                if (
                    not isinstance(body, dict)
                    or not any(key in body for key in collection_keys)
                    or any(
                        not isinstance(body[key], list) for key in collection_keys if key in body
                    )
                ):
                    raise ValueError("malformed collection")
            with _watch_skipped(endpoint, skipped):
                out.extend(mapper(body))
            if not cursor_key:
                break
            cursor = body.get(cursor_key)
            if cursor is None or cursor == "":
                break
            if not isinstance(cursor, str) or cursor in seen:
                raise ValueError("repeated or malformed cursor")
            seen.add(cursor)
            query[cursor_key] = cursor
        if on_complete is not None:
            with _watch_skipped(endpoint, skipped):
                out.extend(on_complete())
    except _SUBFETCH_ERRORS as exc:
        _classify_subfetch_error(
            exc,
            name=endpoint,
            failures=failures,
            unavailable=unavailable,
            scope_optional=scope_optional,
        )


def _instant_chunks(
    since: datetime.datetime, until: datetime.datetime, days: int
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    chunks: list[tuple[datetime.datetime, datetime.datetime]] = []
    start = since.astimezone(datetime.UTC)
    until = until.astimezone(datetime.UTC)
    while start < until:
        end = min(start + datetime.timedelta(days=days), until)
        chunks.append((start, end))
        start = end
    return chunks


def _date_chunks(
    since: datetime.datetime, until: datetime.datetime, days: int
) -> list[tuple[datetime.date, datetime.date]]:
    """Inclusive calendar-date chunks of at most ``days`` dates (Polar 28, legacy Fitbit 30)."""
    if days < 1:
        raise ValueError("days must be positive")
    start, stop = since.date(), until.date()
    chunks: list[tuple[datetime.date, datetime.date]] = []
    while start <= stop:
        end = min(start + datetime.timedelta(days=days - 1), stop)
        chunks.append((start, end))
        start = end + datetime.timedelta(days=1)
    return chunks


def _granted_scopes(bundle: dict[str, Any]) -> frozenset[str] | None:
    """The scopes the provider's token response said it granted (``_bundle`` stores them).
    ``None`` when the provider didn't echo them. Withings separates them with commas."""
    raw = bundle.get("scope")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return frozenset(raw.replace(",", " ").split())


def _scope_missing(
    scopes: frozenset[str] | None, required: str | None, *, name: str, unavailable: list[str]
) -> bool:
    """True when the RECORDED grant lacks ``required``: the endpoint is reported unavailable
    without a request, so a vendor that answers a missing scope with 401 can't break the
    sync. Without recorded scopes the 403 rule is the fallback."""
    if scopes is None or required is None or required in scopes:
        return False
    # Oura's legacy grants recorded daily SpO2 under spo2Daily.
    if required == "spo2" and "spo2Daily" in scopes:
        return False
    if name not in unavailable:
        unavailable.append(name)
    logger.info("sub-endpoint not in this grant's recorded scopes (%s)", name)
    return True


_WITHINGS_MEASTYPES = "1,4,5,6,8,9,10,11,54,71,76,77,88,91,123"


async def _fetch_withings(
    client: httpx.AsyncClient,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    result = FetchResult([], [])
    offset = 0
    seen = {0}
    try:
        while True:
            form: dict[str, Any] = {
                "action": "getmeas",
                "meastypes": _WITHINGS_MEASTYPES,
                "category": 1,
                "startdate": int(since.timestamp()),
                "enddate": int(until.timestamp()),
                "offset": offset,
            }
            body = await _request_json(
                client,
                "https://wbsapi.withings.net/measure",
                token,
                method="POST",
                data=form,
                bounded=True,
            )
            if body is None:
                break
            if isinstance(body, dict) and body.get("status") == 401:
                # Withings answers an invalid or expired token with HTTP 200 + status 401.
                raise OAuthUnauthorized("the connection was revoked — reconnect the provider")
            if not isinstance(body, dict) or type(body.get("status")) is not int:
                raise ValueError("malformed Withings response")
            if body["status"] != 0:
                raise OAuthError("Withings measurement error")
            page = body.get("body")
            if not isinstance(page, dict) or not isinstance(page.get("measuregrps"), list):
                raise ValueError("malformed Withings collection")
            with _watch_skipped("measure", result.skipped):
                result.samples.extend(map_withings(body))
            if not page.get("more"):
                break
            next_offset = page.get("offset")
            if (
                isinstance(next_offset, bool)
                or not isinstance(next_offset, int)
                or next_offset in seen
                or next_offset <= offset
            ):
                raise ValueError("invalid Withings offset")
            seen.add(next_offset)
            offset = next_offset
    except _SUBFETCH_ERRORS as exc:
        _classify_subfetch_error(exc, name="measure", failures=result.failures)
    return result


def _collect_pages(
    finish: Callable[[dict[str, Any]], list[ImportedSample]],
) -> tuple[Callable[[dict[str, Any]], list[ImportedSample]], Callable[[], list[ImportedSample]]]:
    """An ``_isolate_subfetch`` mapper for a collection whose mapping needs every page (Oura's
    per-day choice of the main sleep period). Rows accumulate page by page and the whole
    collection is mapped once, on successful pager completion, so any error is classified by
    ``_isolate_subfetch``'s one rule set. If a later page fails nothing is mapped this pull:
    the failure holds the cursor and the next sync re-reads the window."""
    rows: list[dict[str, Any]] = []

    def mapper(body: dict[str, Any]) -> list[ImportedSample]:
        skipped = 0
        for row in body["data"]:
            if isinstance(row, dict):
                rows.append(row)
            else:
                skipped += 1
        _note_skipped(skipped, "Oura sleep collection")
        return []

    return mapper, lambda: finish({"data": rows})


async def _fetch_oura(
    client: httpx.AsyncClient,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    result = FetchResult([], [])
    base = "https://api.ouraring.com/v2/usercollection"
    for start, end in _instant_chunks(since, until, 30):
        params = {
            "start_datetime": start.isoformat().replace("+00:00", "Z"),
            "end_datetime": end.isoformat().replace("+00:00", "Z"),
        }
        await _isolate_subfetch(
            result.samples,
            client,
            f"{base}/heartrate",
            token,
            params,
            map_oura_heartrate,
            failures=result.failures,
            skipped=result.skipped,
            name="heartrate",
            cursor_key="next_token",
            bounded=True,
        )
    # The last day begun anywhere (UTC+14), so a New Zealand morning gets its own day, plus one:
    # the sleep endpoint has been seen to leave the end date itself out.
    last_day = (until + datetime.timedelta(hours=14)).date() + datetime.timedelta(days=1)
    params = {"start_date": since.date().isoformat(), "end_date": last_day.isoformat()}
    # The third item is the scope a scope-optional endpoint needs (None = required endpoint).
    for name, mapper, scope in [
        ("daily_activity", map_oura_activity, None),
        ("daily_spo2", map_oura_spo2, "spo2"),
        ("daily_readiness", map_oura_readiness, None),
        # vO2_max needs `heart_health`, which grants issued before it was requested lack.
        ("vO2_max", map_oura_vo2max, "heart_health"),
    ]:
        if _scope_missing(scopes, scope, name=name, unavailable=result.unavailable):
            continue
        await _isolate_subfetch(
            result.samples,
            client,
            f"{base}/{name}",
            token,
            params,
            mapper,
            scope_optional=scope is not None,
            failures=result.failures,
            skipped=result.skipped,
            unavailable=result.unavailable,
            name=name,
            cursor_key="next_token",
            bounded=True,
        )

    def sleep_collected(body: dict[str, Any]) -> list[ImportedSample]:
        result.nights = [n for n in map_oura_nights(body) if since <= n.end <= until]
        return map_oura_sleep(body)

    sleep_page, sleep_complete = _collect_pages(sleep_collected)
    await _isolate_subfetch(
        result.samples,
        client,
        f"{base}/sleep",
        token,
        params,
        sleep_page,
        failures=result.failures,
        skipped=result.skipped,
        unavailable=result.unavailable,
        name="sleep",
        cursor_key="next_token",
        bounded=True,
        on_complete=sleep_complete,
    )

    def workout_page(body: dict[str, Any]) -> list[ImportedSample]:
        result.workouts.extend(w for w in map_oura_workouts(body) if since <= w.start < until)
        return []

    # Scope-optional: grants issued before 2026-10 lack `workout`.
    if not _scope_missing(scopes, "workout", name="workout", unavailable=result.unavailable):
        await _isolate_subfetch(
            result.samples,
            client,
            f"{base}/workout",
            token,
            params,
            workout_page,
            scope_optional=True,
            failures=result.failures,
            skipped=result.skipped,
            unavailable=result.unavailable,
            name="workout",
            cursor_key="next_token",
            bounded=True,
        )
    return result


async def _fetch_fitbit(
    client: httpx.AsyncClient,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    """Legacy Fitbit Web API pull (turned off 2026-10-30; a Google Health API migration
    replaces it). Range endpoints are capped at 30/31 dates, so every one is chunked."""
    result = FetchResult([], [])
    base = "https://api.fitbit.com/1/user/-"
    chunks = _date_chunks(since, until, 30)
    # The third item is the collection key; the fourth is an optional scope (None = required).
    for path, mapper, collection_key, scope in [
        ("body/log/weight", map_fitbit_weight, "weight", None),
        ("activities/steps", map_fitbit_steps, "activities-steps", None),
        ("activities/heart", map_fitbit_rhr, "activities-heart", None),
        # Added after launch: grants issued under the older scope list answer 403 for these.
        ("hrv", map_fitbit_hrv, "hrv", "heartrate"),
        ("spo2", map_fitbit_spo2, "spo2", "oxygen_saturation"),
        ("br", map_fitbit_breathing, "br", "respiratory_rate"),
        ("activities/calories", map_fitbit_calories, "activities-calories", None),
        ("cardioscore", map_fitbit_vo2max, "cardioScore", "cardio_fitness"),
    ]:
        if _scope_missing(scopes, scope, name=path, unavailable=result.unavailable):
            continue
        for start, end in chunks:
            await _isolate_subfetch(
                result.samples,
                client,
                f"{base}/{path}/date/{start.isoformat()}/{end.isoformat()}.json",
                token,
                None,
                mapper,
                scope_optional=scope is not None,
                failures=result.failures,
                skipped=result.skipped,
                unavailable=result.unavailable,
                name=path,
                collection_keys=(collection_key,),
                allow_bare_list=path == "spo2",
                bounded=True,
            )
            if path in result.unavailable:
                break  # the grant can't read this endpoint; don't spend budget on later chunks
    return result


async def _fetch_dexcom(
    client: httpx.AsyncClient,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    result = FetchResult([], [])
    for start, end in _instant_chunks(since, until, 30):
        await _isolate_subfetch(
            result.samples,
            client,
            f"{_dexcom_base()}/v3/users/self/egvs",
            token,
            {
                "startDate": start.strftime("%Y-%m-%dT%H:%M:%S"),
                "endDate": end.strftime("%Y-%m-%dT%H:%M:%S"),
            },
            map_dexcom,
            failures=result.failures,
            skipped=result.skipped,
            name="egvs",
            collection_keys=("records", "egvs"),
            bounded=True,
        )
    return result


_FETCH: dict[str, Callable[..., Awaitable[FetchResult]]] = {
    "withings": _fetch_withings,
    "oura": _fetch_oura,
    "fitbit": _fetch_fitbit,
    "dexcom": _fetch_dexcom,
}


def _note_polar_skipped(name: str, count: int) -> None:
    if count:
        logger.info("%s: skipped %d item(s)", name, count)


async def _fetch_polar_nights(
    client: httpx.AsyncClient,
    token: str,
    until: datetime.datetime,
    result: FetchResult,
) -> None:
    try:
        body = await _request_json(
            client,
            f"{_POLAR_API_BASE}/users/sleep",
            token,
            bounded=True,
            max_bytes=DATA_MAX_BYTES,
        )
        if body is None or body == {}:
            return
        if not isinstance(body, dict) or not isinstance(body.get("nights"), list):
            raise TypeError("Invalid Polar sleep list")
        rows = body["nights"]
    except _SUBFETCH_ERRORS as exc:
        # Re-raises a 401 (forced refresh); anything else holds the cursor.
        _classify_subfetch_error(exc, name="polar_sleep", failures=result.failures)
        return
    skipped = 0
    for row in rows:
        try:
            if not isinstance(row, dict):
                raise TypeError("Invalid Polar sleep night")
            night = map_polar_sleep(row)
        except _SUBFETCH_ERRORS + (OverflowError,):
            skipped += 1  # one malformed night never holds the cursor
            continue
        if night is not None and night.start <= until:
            result.nights.append(night)
    _note_polar_skipped("polar_sleep", skipped)
    if skipped:
        result.skipped.append("polar_sleep")


# One route detail must fit MAX_ROUTE_POINTS fixes: ~90 B per compact fix (the reference
# example), 160 B leaves room for pretty-printing. 100k x 160 B = 16,000,000 B, inside
# DATA_MAX_BYTES. A larger body is a terminal no-route outcome.
_POLAR_ROUTE_POINT_BYTES = 160
_POLAR_ROUTE_MAX_BYTES = min(DATA_MAX_BYTES, MAX_ROUTE_POINTS * _POLAR_ROUTE_POINT_BYTES)
# Polar's limits are app-wide (500 + 20 x users / 15 min, 5,000 + 100 x users / 24 h).
# A sync spends at most this many logical route-detail reads (helper operations);
# shared 429 retries may issue more than one HTTP request for each read.
_POLAR_ROUTE_FETCH_BUDGET = 20
_POLAR_EXERCISE_ID = re.compile(r"[A-Za-z0-9_-]{1,114}")
# Routes deferred by the budget or a transient error, kept in the (Tier-1) token bundle.
# /v3/exercises lists only the last 30 days of uploads, so older entries can never be
# offered again.
_POLAR_PENDING_KEY = "polar_route_pending"
_POLAR_PENDING_CAP = 500
_POLAR_PENDING_DAYS = 30
# Failed (transient) route reads before a pending route turns terminal; Strava's cap too.
_POLAR_ROUTE_MAX_ATTEMPTS = 3

# external_id -> (upload_epoch, failed attempts); stored in the bundle as [epoch, attempts].
PolarPending = dict[str, tuple[int, int]]


@dataclass
class _PolarFetch(FetchResult):
    # Listed exercise with `has_route: true` -> its upload instant. Private: the contracted
    # PulledWorkout carries no hint field.
    route_hints: dict[str, datetime.datetime] = field(default_factory=dict)
    # Raw-list presence survives a malformed row or a missing route hint. Enrichment
    # drops pending ids on complete-list absence, never on a mapping failure.
    _listed_ids: set[str] = field(default_factory=set)


def _polar_upload_time(value: object) -> datetime.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        uploaded = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return uploaded if uploaded.utcoffset() is not None else None


def _is_oversize(exc: BaseException) -> bool:
    cause = exc.__cause__
    return isinstance(cause, BoundedBodyError) and cause.code == "too_large"


def _is_rate_limited(exc: BaseException) -> bool:
    # _request_json raises OAuthError("rate_limited") for a 429 past its retries.
    return isinstance(exc, OAuthError) and str(exc) == "rate_limited"


# Keep this codec separate from Strava's: Polar expires uploads after 30 days,
# while Strava can widen its list to the 90-day lookback. Parallel codec tests
# in test_polar_activity.py and test_oauth_sync.py guard validation/serialization drift.
def _polar_pending(bundle: dict[str, Any], until: datetime.datetime) -> PolarPending:
    """Pending route candidates {external_id: (upload_epoch, attempts)}: pruned to 30 days,
    without entries at the attempt cap, capped, newest upload first."""
    raw = bundle.get(_POLAR_PENDING_KEY)
    if not isinstance(raw, dict):
        return {}
    floor = (until - datetime.timedelta(days=_POLAR_PENDING_DAYS)).timestamp()
    kept: PolarPending = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.startswith("polar:"):
            continue
        if not isinstance(value, list) or len(value) != 2:
            continue
        epoch, attempts = value
        if type(epoch) is not int or type(attempts) is not int:
            continue
        if epoch >= floor and 0 <= attempts < _POLAR_ROUTE_MAX_ATTEMPTS:
            kept[key] = (epoch, attempts)
    newest = sorted(kept.items(), key=lambda item: item[1][0], reverse=True)
    return dict(newest[:_POLAR_PENDING_CAP])


def _set_polar_pending(bundle: dict[str, Any], pending: PolarPending) -> None:
    if pending:
        newest = sorted(pending.items(), key=lambda item: item[1][0], reverse=True)
        bundle[_POLAR_PENDING_KEY] = {
            key: [epoch, attempts] for key, (epoch, attempts) in newest[:_POLAR_PENDING_CAP]
        }
    else:
        bundle.pop(_POLAR_PENDING_KEY, None)


async def _attach_polar_route(
    client: httpx.AsyncClient,
    token: str,
    workout: PulledWorkout,
) -> Literal["attached", "no_route", "rate_limited", "transient"]:
    """Read one listed GPS exercise's route detail and attach it to ``workout``.

    ``no_route`` is terminal: a 204, a 404 "Exercise not found", an oversize body, a detail
    for another exercise or an unusable route. ``rate_limited`` (a 429 past the retry budget;
    Polar's limits are app-wide) and ``transient`` (5xx, transport or decoding errors) keep the
    route pending. None of them holds the cursor. A 401 propagates to the sync-level refresh and
    retry."""
    exercise_id = workout.external_id.removeprefix("polar:")
    if not _POLAR_EXERCISE_ID.fullmatch(exercise_id):
        return "no_route"
    try:
        body = await _request_json(
            client,
            f"{_POLAR_API_BASE}/exercises/{exercise_id}",
            token,
            params={"route": "true"},
            bounded=True,
            max_bytes=_POLAR_ROUTE_MAX_BYTES,
            not_found_empty=True,
        )
    except _SUBFETCH_ERRORS as exc:
        if _is_oversize(exc):
            return "no_route"
        # Re-raises a 401. failures=None: route enrichment never holds the cursor.
        _classify_subfetch_error(exc, name="polar_exercise_routes", failures=None)
        return "rate_limited" if _is_rate_limited(exc) else "transient"
    try:
        if not isinstance(body, dict) or body.get("id", exercise_id) != exercise_id:
            return "no_route"
        points, truncated = _polar_route(body.get("route"), workout.start)
    except _SUBFETCH_ERRORS + (OverflowError,):
        return "no_route"
    if points is None:
        return "no_route"
    workout.route_points, workout.route_truncated = points, truncated
    return "attached"


async def _fetch_polar_workouts(
    client: httpx.AsyncClient,
    token: str,
    until: datetime.datetime,
    result: _PolarFetch,
) -> None:
    try:
        body = await _request_json(
            client,
            f"{_POLAR_API_BASE}/exercises",
            token,
            bounded=True,
            max_bytes=DATA_MAX_BYTES,
        )
        if body is None:
            return
        if not isinstance(body, list):
            raise TypeError("Invalid Polar exercises list")
    except _SUBFETCH_ERRORS as exc:
        # Re-raises a 401 (forced refresh); anything else holds the cursor.
        _classify_subfetch_error(exc, name="polar_exercises", failures=result.failures)
        return
    skipped = 0
    seen: set[str] = set()
    for row in body:
        if isinstance(row, dict):
            listed_id = row.get("id")
            if isinstance(listed_id, str) and _POLAR_EXERCISE_ID.fullmatch(listed_id):
                result._listed_ids.add(f"polar:{listed_id}")
        try:
            if not isinstance(row, dict):
                raise TypeError("Invalid Polar exercise")
            workout = map_polar_exercise(row)
        except _SUBFETCH_ERRORS + (OverflowError,):
            skipped += 1
            continue
        if workout is None:
            skipped += 1
            continue
        # Polar selects by upload time: no lower start bound, or a late upload is lost.
        if workout.start > until or workout.external_id in seen:
            continue
        seen.add(workout.external_id)
        result.workouts.append(workout)
        if row.get("has_route") is True:
            uploaded = _polar_upload_time(row.get("upload_time")) or workout.start
            result.route_hints[workout.external_id] = uploaded
    _note_polar_skipped("polar_exercises", skipped)
    if skipped:
        result.skipped.append("polar_exercises")


async def _enrich_polar_routes(
    session: AsyncSession,
    integration: Integration,
    client: httpx.AsyncClient,
    token: str,
    result: FetchResult,
    pending: PolarPending,
    *,
    reauthorize: Callable[[], Awaitable[None]] | None = None,
) -> PolarPending:
    """Read route details for this sync's Polar route candidates; return the next pending map.

    Candidate: listed with a route hint (`_PolarFetch.route_hints`) and either not stored for
    this member yet, or pending and stored without a route. One plaintext query over stored
    rows decides it: no cipher is opened. Newest upload first, at most
    `_POLAR_ROUTE_FETCH_BUDGET` logical detail reads (up to three HTTP requests each with
    retries, plus a refresh re-run). A terminal no-route outcome leaves pending and is
    never requested again; an over-budget candidate stays pending; a transient error keeps it
    pending with one more failed attempt and ends enrichment for this sync; the
    `_POLAR_ROUTE_MAX_ATTEMPTS`-th failure turns it terminal. A 429 (`rate_limited`) also ends
    enrichment but never counts as an attempt. An attached route stays pending
    until a later sync finds its row stored with a route (then it is no longer a candidate and
    drops out). A complete raw list drops truly absent pending identities; malformed or
    hint-less rows still listed retain their pending entries. A failed list confirms nothing.
    Nothing here holds the cursor. A 401 propagates to the sync-level refresh and retry."""
    from app.models.exercise import WorkoutSession

    hints: dict[str, datetime.datetime] = (
        result.route_hints if isinstance(result, _PolarFetch) else {}
    )
    listed = {w.external_id: w for w in result.workouts if w.external_id in hints}
    raw_listed = result._listed_ids if isinstance(result, _PolarFetch) else set()
    queried = set(listed) | (set(pending) & raw_listed)
    stored: dict[str, bool] = {}
    if queried:
        rows = await session.execute(
            select(WorkoutSession.external_id, WorkoutSession.has_route).where(
                WorkoutSession.family_id == integration.family_id,
                WorkoutSession.member_id == integration.member_id,
                WorkoutSession.source == "polar",
                WorkoutSession.external_id.in_(list(queried)),
            )
        )
        stored = {eid: bool(has_route) for eid, has_route in rows.all() if eid is not None}
    # The candidate lookup is Tier-0 only; release its transaction before route HTTP.
    await session.commit()
    # Presence comes from raw identities, before malformed rows or missing route hints
    # can hide them. Only true absence on a complete list confirms removal.
    complete = "polar_exercises" not in result.failures
    next_pending = {
        key: value
        for key, value in pending.items()
        if key not in listed and (not complete or key in raw_listed) and not stored.get(key, False)
    }
    candidates = sorted(
        (
            w
            for eid, w in listed.items()
            if eid not in stored or (eid in pending and not stored[eid])
        ),
        key=lambda w: hints[w.external_id],
        reverse=True,
    )
    requests = attached = no_route = 0
    stopped = False
    for w in candidates:
        eid = w.external_id
        entry = (int(hints[eid].timestamp()), pending.get(eid, (0, 0))[1])
        if stopped or requests >= _POLAR_ROUTE_FETCH_BUDGET:
            next_pending[eid] = entry
            continue
        requests += 1
        if reauthorize is not None:
            await reauthorize()
        outcome = await _attach_polar_route(client, token, w)
        if outcome == "no_route":
            no_route += 1
        elif outcome == "attached":
            # Stays pending until a later sync's query sees it stored with a route, so a
            # failed or rolled-back upsert retries it instead of losing it.
            attached += 1
            next_pending[eid] = entry
        elif outcome == "rate_limited":
            # App-wide limit, not this route's fault: stop for this sync, never count it,
            # or one busy window would turn every pending route terminal.
            stopped = True
            next_pending[eid] = entry
        else:  # transient: one more failed attempt, and stop spending requests this sync
            stopped = True
            failed = entry[1] + 1
            if failed < _POLAR_ROUTE_MAX_ATTEMPTS:
                next_pending[eid] = (entry[0], failed)
            else:
                logger.info("polar_exercise_routes: giving up after %d failed attempts", failed)
    if candidates:
        logger.info(
            "polar_exercise_routes: %d attached, %d without a route, %d pending",
            attached,
            no_route,
            len(next_pending),
        )
    return next_pending


async def _fetch_polar(
    client: httpx.AsyncClient,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    result = _PolarFetch(samples=[], failures=[])
    for start, end in _date_chunks(since, until, 28):
        params = {"from": start.isoformat(), "to": end.isoformat()}

        def skin_temperature(body: object, first: datetime.date = start) -> list[ImportedSample]:
            # The answer without dates (below) reaches back before the days this sync asks for.
            samples = map_polar_sleep_skin_temperature(body)
            return [s for s in samples if s.measured_at.date() >= first]

        for name, path, mapper in [
            ("continuous-heart-rate", "users/continuous-heart-rate", map_polar_continuous_hr),
            ("spo2", "users/biosensing/spo2", map_polar_spo2),
            ("body-temperature", "users/biosensing/bodytemperature", map_polar_body_temperature),
            ("sleep-skin-temperature", "users/biosensing/skintemperature", skin_temperature),
        ]:
            await _isolate_subfetch(
                result.samples,
                client,
                f"{_POLAR_API_BASE}/{path}",
                token,
                # Without dates Polar answers with the last 28 days, up to the person's own today,
                # which can be a day ahead of the UTC date.
                None if name == "sleep-skin-temperature" and end == until.date() else params,
                mapper,
                failures=result.failures,
                skipped=result.skipped,
                name=name,
                bounded=True,
                max_bytes=DATA_MAX_BYTES,
            )
    await _fetch_polar_nights(client, token, until, result)
    await _fetch_polar_workouts(client, token, until, result)
    return result


_FETCH["polar"] = _fetch_polar


async def fetch_readings(
    client: httpx.AsyncClient,
    provider: str,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    """``scopes`` is the grant's recorded scope set (``_granted_scopes``), or ``None``."""
    return await _FETCH[provider](client, token, since, until, scopes=scopes)


# --- Strava (workout sessions with GPS routes, not vitals) --------------------
# Strava is the one connector whose payload is WORKOUTS: activities become encrypted
# ``WorkoutSession`` rows (via the same ``create_workout_session`` service the UI uses —
# one crypto/audit definition), with the GPS track pulled from the activity streams API.

# Strava sport_type → our activity_type vocabulary (unknown sports land on "sport").
_STRAVA_SPORT_MAP: dict[str, str] = {
    "run": "running",
    "trailrun": "running",
    "virtualrun": "running",
    "ride": "cycling",
    "virtualride": "cycling",
    "mountainbikeride": "cycling",
    "gravelride": "cycling",
    "ebikeride": "cycling",
    "emountainbikeride": "cycling",
    "velomobile": "cycling",
    "handcycle": "cycling",
    "walk": "walking",
    "hike": "walking",
    "swim": "swimming",
    "rowing": "rowing",
    "virtualrow": "rowing",
    "weighttraining": "strength_training",
    "workout": "other",
    "crossfit": "crossfit",
    "highintensityintervaltraining": "hiit",
    "yoga": "yoga",
    "pilates": "pilates",
    "elliptical": "cardio",
    "stairstepper": "cardio",
}

# Strava's read limit is PER APPLICATION: 100 requests / 15 min and 1,000 / day, resetting at
# :00/:15/:30/:45 (the integrations_sync cron's own ticks). One sync spends >= 1 list page plus
# at most this many stream requests; enrichment also stops at the first transient error.
_STRAVA_MAX_ROUTE_FETCHES = 5
_STRAVA_PER_PAGE = 100
# 30 x 100 activities inside one 90-day window is far beyond any athlete; past it is a failure.
_STRAVA_MAX_PAGES = 30
_STRAVA_ACTIVITIES_URL = "https://www.strava.com/api/v3/athlete/activities"


def map_strava_sport(sport: str | None) -> str:
    if not sport:
        return "other"
    return _STRAVA_SPORT_MAP.get(sport.strip().lower(), "sport")


def _finite(value: object) -> TypeGuard[int | float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float
        return False


def _workout_number(value: object) -> float | None:
    """A finite, non-negative vendor number, else None (never raises)."""
    if not _finite(value):
        return None
    number = float(value)
    return number if number >= 0 else None


def _strava_start(raw: object) -> datetime.datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _strava_gps_hint(a: dict[str, Any]) -> bool:
    """True when the list summary says the activity has a GPS track worth a streams request:
    a non-empty map.summary_polyline, and not a virtual activity (a `sport_type`/`type`
    starting with "Virtual": its polyline is a virtual world), an indoor-trainer session or a
    manual entry."""
    summary_map = a.get("map")
    polyline = summary_map.get("summary_polyline") if isinstance(summary_map, dict) else None
    virtual = any(
        isinstance(kind, str) and kind.startswith("Virtual")
        for kind in (a.get("sport_type"), a.get("type"))
    )
    return (
        isinstance(polyline, str)
        and bool(polyline.strip())
        and not virtual
        and a.get("trainer") is not True
        and a.get("manual") is not True
    )


def map_strava_workout(a: dict[str, Any]) -> PulledWorkout | None:
    """One SummaryActivity → PulledWorkout, or None when identity/start/elapsed are unusable.

    `start_date_local` is the athlete's wall clock written with a misleading "Z": compare its
    naive clock with the true UTC start to recover the offset. SummaryActivity has no
    `calories`; `kilojoules` is mechanical work and is never converted."""
    identity = a.get("id")
    if isinstance(identity, bool) or not isinstance(identity, int) or identity <= 0:
        return None
    started = _strava_start(a.get("start_date"))
    elapsed = _workout_number(a.get("elapsed_time"))
    if started is None or started.utcoffset() is None or elapsed is None or elapsed <= 0:
        return None
    started = started.astimezone(datetime.UTC)
    local = _strava_start(a.get("start_date_local"))
    raw_offset = a.get("utc_offset")
    if local is not None:
        delta = local.replace(tzinfo=None) - started.replace(tzinfo=None)
        offset_min = round(delta.total_seconds() / 60)
    elif _finite(raw_offset):
        offset_min = round(float(raw_offset) / 60)
    else:
        offset_min = 0
    if abs(offset_min) > 18 * 60:
        return None
    try:
        ended = started + datetime.timedelta(seconds=elapsed)
    except OverflowError:
        return None
    sport = a.get("sport_type")
    activity = map_strava_sport(sport if isinstance(sport, str) else None)
    legacy = a.get("type")
    if activity in {"sport", "other"} and isinstance(legacy, str):
        activity = map_strava_sport(legacy)
    name = a.get("name")
    moving = _workout_number(a.get("moving_time"))
    if moving is not None and (moving > 2_147_483_647 or moving > elapsed):
        moving = None
    avg_hr = _workout_number(a.get("average_heartrate"))
    max_hr = _workout_number(a.get("max_heartrate"))
    return PulledWorkout(
        external_id=f"strava:{identity}",
        activity_type=activity,
        title=(name.strip()[:200] or None) if isinstance(name, str) else None,
        start=started,
        end=ended,
        tz_offset_min=offset_min,
        moving_seconds=int(moving) if moving is not None else None,
        elapsed_seconds=int(elapsed),
        distance_m=_workout_number(a.get("distance")),
        avg_hr=round(avg_hr) if avg_hr is not None else None,
        max_hr=round(max_hr) if max_hr is not None else None,
        elevation_gain_m=_workout_number(a.get("total_elevation_gain")),
        calories=None,
        route_points=None,
    )


@dataclass
class _StravaFetch(FetchResult):
    # Identities whose list summary has a GPS route hint (_strava_gps_hint). Private: the
    # contracted PulledWorkout carries no hint field.
    gps: set[str] = field(default_factory=set)


async def _fetch_strava(
    client: httpx.AsyncClient,
    token: str,
    since: datetime.datetime,
    until: datetime.datetime,
    *,
    scopes: frozenset[str] | None = None,
) -> FetchResult:
    result = _StravaFetch(samples=[], failures=[])
    seen: set[str] = set()
    skipped = 0
    for page in range(1, _STRAVA_MAX_PAGES + 1):
        try:
            body = await _request_json(
                client,
                _STRAVA_ACTIVITIES_URL,
                token,
                bounded=True,
                params={
                    "after": int(since.timestamp()),
                    "before": int(until.timestamp()),
                    "per_page": _STRAVA_PER_PAGE,
                    "page": page,
                },
            )
            if body is None:
                break
            if not isinstance(body, list):
                raise ValueError("malformed Strava activities")
        except _SUBFETCH_ERRORS as exc:
            # Re-raises a 401 (sync-level refresh and retry); anything else holds the cursor.
            _classify_subfetch_error(exc, name="activities", failures=result.failures)
            break
        for item in body:
            try:
                workout = map_strava_workout(item) if isinstance(item, dict) else None
                hinted = workout is not None and _strava_gps_hint(item)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                workout, hinted = None, False
            if workout is None:
                skipped += 1
                continue
            if workout.external_id in seen or not since <= workout.start < until:
                continue
            seen.add(workout.external_id)
            result.workouts.append(workout)
            if hinted:
                result.gps.add(workout.external_id)
        if len(body) < _STRAVA_PER_PAGE:
            break
    else:
        logger.info("Strava activity list exceeded %s pages", _STRAVA_MAX_PAGES)
        result.failures.append("activities")
    if skipped:
        logger.info("skipped %d malformed Strava activities", skipped)
        result.skipped.append("activities")
    return result


_FETCH["strava"] = _fetch_strava


_STRAVA_PENDING_KEY = "strava_route_pending"
_STRAVA_PENDING_CAP = 500
# Failed non-rate-limited stream attempts before a route is given up (terminal no-route).
_STRAVA_ROUTE_MAX_REQUESTS = 3


def _strava_pending(bundle: dict[str, Any], until: datetime.datetime) -> dict[str, tuple[int, int]]:
    """Route candidates still owed a streams request, {external_id: (start_epoch, spent)},
    from the (Tier-1) credential bundle: pruned to the 90-day lookback, to entries with
    requests left, and capped, newest first. `spent` counts failed non-rate-limited stream
    attempts."""
    raw = bundle.get(_STRAVA_PENDING_KEY)
    if not isinstance(raw, dict):
        return {}
    floor = (until - datetime.timedelta(days=_MAX_LOOKBACK_DAYS)).timestamp()
    kept: dict[str, tuple[int, int]] = {}
    for key, value in raw.items():
        if not (isinstance(key, str) and key.startswith("strava:")):
            continue
        if not (isinstance(value, list) and len(value) == 2):
            continue
        start, spent = value
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (start, spent)):
            continue
        if start >= floor and 0 <= spent < _STRAVA_ROUTE_MAX_REQUESTS:
            kept[key] = (start, spent)
    newest = sorted(kept.items(), key=lambda item: item[1][0], reverse=True)
    return dict(newest[:_STRAVA_PENDING_CAP])


def _set_strava_pending(bundle: dict[str, Any], pending: dict[str, tuple[int, int]]) -> None:
    if pending:
        newest = sorted(pending.items(), key=lambda item: item[1][0], reverse=True)
        bundle[_STRAVA_PENDING_KEY] = {
            key: [start, spent] for key, (start, spent) in newest[:_STRAVA_PENDING_CAP]
        }
    else:
        bundle.pop(_STRAVA_PENDING_KEY, None)


async def _drop_routed_pending(
    session: AsyncSession,
    integration: Integration,
    pending: dict[str, tuple[int, int]],
) -> dict[str, tuple[int, int]]:
    """Drop the entries whose stored session already has a route. One Tier-0 query; nothing is
    decrypted. A fetched route stays pending until this sees it stored, so a failed or
    rolled-back upsert retries the route instead of losing it."""
    from app.models.exercise import WorkoutSession

    if not pending:
        return pending
    routed = set(
        (
            await session.scalars(
                select(WorkoutSession.external_id).where(
                    WorkoutSession.family_id == integration.family_id,
                    WorkoutSession.member_id == integration.member_id,
                    WorkoutSession.source == "strava",
                    WorkoutSession.external_id.in_(list(pending)),
                    WorkoutSession.has_route.is_(True),
                )
            )
        ).all()
    )
    return {key: value for key, value in pending.items() if key not in routed}


def _strava_list_since(
    since: datetime.datetime,
    until: datetime.datetime,
    pending: dict[str, tuple[int, int]],
) -> datetime.datetime:
    """Widen the list window just far enough to reach the oldest of the next
    `_STRAVA_MAX_ROUTE_FETCHES` pending activities (newest first: the ones this sync can
    request), so their summaries arrive with the list and no detail request is needed. Older
    entries wait for a later sync. The Tier-0 pre-skip keeps the stored rows a widened
    list re-reads from being upserted again."""
    if not pending:
        return since
    starts = sorted((start for start, _ in pending.values()), reverse=True)
    oldest = starts[:_STRAVA_MAX_ROUTE_FETCHES][-1]
    reach = datetime.datetime.fromtimestamp(oldest - 1, datetime.UTC)
    return max(until - datetime.timedelta(days=_MAX_LOOKBACK_DAYS), min(since, reach))


async def _enrich_strava_routes(
    session: AsyncSession,
    integration: Integration,
    client: httpx.AsyncClient,
    token: str,
    result: FetchResult,
    pending: dict[str, tuple[int, int]],
    listed_since: datetime.datetime,
    *,
    reauthorize: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, tuple[int, int]]:
    """Fetch GPS streams for this sync's route candidates; return the next pending map.

    Candidate: in this sync's list, has a GPS hint (`_strava_gps_hint`), and is either not
    stored for this member yet or still pending. Newest first, at most
    `_STRAVA_MAX_ROUTE_FETCHES` requests. A 404, an empty body or no usable latlng track is a
    terminal no-route outcome: never retried. Enrichment never holds the cursor:
    any other error leaves the session route-less for
    now, keeps it pending and ends enrichment for this sync, so a rate-limited app stops
    spending requests. Only a 401 propagates, to the sync-level refresh and retry. Each
    failed non-rate-limited request counts against its activity, which is given up after
    `_STRAVA_ROUTE_MAX_REQUESTS` failed attempts. Successful requests never count. A fetched
    route stays pending until `_drop_routed_pending` sees its row stored. Entries this list
    could not have returned (started at or before
    `listed_since`, or any entry when the list failed) carry over unchanged."""
    from app.models.exercise import WorkoutSession

    gps = result.gps if isinstance(result, _StravaFetch) else set()
    pulled = {w.external_id: w for w in result.workouts}
    stored: dict[str, bool] = {}
    if pulled:
        rows = await session.execute(
            select(WorkoutSession.external_id, WorkoutSession.has_route).where(
                WorkoutSession.family_id == integration.family_id,
                WorkoutSession.member_id == integration.member_id,
                WorkoutSession.source == "strava",
                WorkoutSession.external_id.in_(list(pulled)),
            )
        )
        stored = {eid: bool(has_route) for eid, has_route in rows.all() if eid is not None}
    await session.commit()
    # A complete list answers for every entry it could reach: one it didn't return was deleted
    # at Strava. A failed list confirms nothing, so keep every entry it didn't return.
    complete = "activities" not in result.failures
    reached_after = int(listed_since.timestamp())
    next_pending = {
        key: value
        for key, value in pending.items()
        if key not in pulled and (not complete or value[0] <= reached_after)
    }
    candidates = sorted(
        (
            w
            for w in result.workouts
            if w.external_id in gps
            and (
                w.external_id not in stored
                or (w.external_id in pending and not stored[w.external_id])
            )
        ),
        key=lambda w: w.start,
        reverse=True,
    )
    attempts = 0
    stopped = False
    for w in candidates:
        start = int(w.start.timestamp())  # the list's current start: a vendor edit may move it
        spent = pending.get(w.external_id, (start, 0))[1]
        if stopped or attempts >= _STRAVA_MAX_ROUTE_FETCHES:
            next_pending[w.external_id] = (start, spent)
            continue
        attempts += 1
        if reauthorize is not None:
            await reauthorize()
        vendor_id = w.external_id.removeprefix("strava:")
        try:
            # not_found_empty: a 404 means Strava keeps no streams for this activity — the
            # terminal no-route outcome, not a failure.
            streams = await _request_json(
                client,
                f"https://www.strava.com/api/v3/activities/{vendor_id}/streams",
                token,
                params={"keys": "latlng,time,altitude,heartrate", "key_by_type": "true"},
                bounded=True,
                not_found_empty=True,
            )
            points = _strava_points(streams, w.start.timestamp()) if streams is not None else []
        except _SUBFETCH_ERRORS as exc:
            # The shared helper re-raises a 401 and logs anything else; failures=None records
            # nothing, because route enrichment never holds the cursor.
            _classify_subfetch_error(exc, name="streams", failures=None)
            stopped = True
            # _request_json's 429 past the retry budget: the app-wide limit, not this activity's
            # fault. It ends enrichment but never counts toward the activity's cap.
            if not (isinstance(exc, OAuthError) and str(exc) == "rate_limited"):
                spent += 1
            if spent < _STRAVA_ROUTE_MAX_REQUESTS:
                next_pending[w.external_id] = (start, spent)
            else:
                logger.info("Strava route given up after %s failed requests", spent)
            continue
        if len(points) < 2:
            continue  # terminal: no GPS track
        w.route_truncated = len(points) > MAX_ROUTE_POINTS
        w.route_points = points[:MAX_ROUTE_POINTS]
        next_pending[w.external_id] = (start, spent)  # until its stored row confirms it
    return next_pending


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    # SQLite returns naive datetimes for DateTime(timezone=True) columns; Postgres aware ones.
    return (
        value.replace(tzinfo=datetime.UTC)
        if value.tzinfo is None
        else value.astimezone(datetime.UTC)
    )


async def _legacy_strava_matches(
    session: AsyncSession,
    integration: Integration,
    workouts: list[PulledWorkout],
) -> dict[str, tuple[uuid.UUID, datetime.datetime, datetime.datetime]]:
    """Find the older Strava sessions (external_id NULL; the old importer deduped by
    start second, so there is at most one per second) to adopt: {external_id: (row id, start, end)}
    for the pulled activity with that exact start AND end second (the old importer wrote ended_at =
    start + elapsed, as the mapper does), so the upsert updates it instead of adding a
    duplicate. A row whose start or end the patient edited no longer proves it is that
    activity and is left alone. Read-only: `_adopt_legacy_strava_rows` writes the identities
    once the sync holds the Integration row lock, provided the matched columns are unchanged."""
    from app.models.exercise import WorkoutSession

    if not workouts:
        return {}
    scope = (
        WorkoutSession.family_id == integration.family_id,
        WorkoutSession.member_id == integration.member_id,
        WorkoutSession.source == "strava",
    )
    known = set(
        (
            await session.scalars(
                select(WorkoutSession.external_id).where(
                    *scope,
                    WorkoutSession.external_id.in_([w.external_id for w in workouts]),
                )
            )
        ).all()
    )
    starts = [w.start for w in workouts]
    legacy = (
        await session.scalars(
            select(WorkoutSession).where(
                *scope,
                WorkoutSession.external_id.is_(None),
                WorkoutSession.started_at.is_not(None),
                WorkoutSession.ended_at.is_not(None),
                WorkoutSession.started_at >= min(starts) - datetime.timedelta(days=1),
                WorkoutSession.started_at <= max(starts) + datetime.timedelta(days=1),
            )
        )
    ).all()
    by_span: dict[tuple[int, int], tuple[uuid.UUID, datetime.datetime, datetime.datetime]] = {}
    for row in legacy:
        if row.started_at is not None and row.ended_at is not None:
            span = (
                int(_as_utc(row.started_at).timestamp()),
                int(_as_utc(row.ended_at).timestamp()),
            )
            by_span.setdefault(span, (row.id, row.started_at, row.ended_at))
    matches: dict[str, tuple[uuid.UUID, datetime.datetime, datetime.datetime]] = {}
    for w in workouts:
        if w.external_id in known:
            continue
        match = by_span.pop((int(w.start.timestamp()), int(w.end.timestamp())), None)
        if match is None:
            continue
        matches[w.external_id] = match
        known.add(w.external_id)
    return matches


async def _adopt_legacy_strava_rows(
    session: AsyncSession,
    matches: dict[str, tuple[uuid.UUID, datetime.datetime, datetime.datetime]],
) -> int:
    """Write the identities `_legacy_strava_matches` found. Called after the sync's post-pull
    `guarded_write`, which locks the Integration row before any data row.
    Compare-and-set the identity only while both matched timestamps are unchanged."""
    from app.models.exercise import WorkoutSession

    adopted = 0
    for external_id, (row_id, started_at, ended_at) in matches.items():
        written = await session.execute(
            update(WorkoutSession)
            .where(
                WorkoutSession.id == row_id,
                WorkoutSession.external_id.is_(None),
                WorkoutSession.started_at == started_at,
                WorkoutSession.ended_at == ended_at,
            )
            .values(external_id=external_id)
            .execution_options(synchronize_session=False)
        )
        adopted += cast(CursorResult[Any], written).rowcount
    return adopted


def _strava_points(streams: dict, start_epoch: float) -> list[dict]:
    """Zip Strava's key_by_type streams (latlng/time/altitude/heartrate) into route points.

    The envelope validation and overflow errors stay intact. Route parsing drops fixes with
    invalid coordinates and omits boolean/non-finite optional numbers."""
    if not isinstance(streams, dict):
        raise ValueError("malformed Strava streams")
    for name in ("latlng", "time", "altitude", "heartrate"):
        if name in streams and (
            not isinstance(streams[name], dict) or not isinstance(streams[name].get("data"), list)
        ):
            raise ValueError("malformed Strava streams")
    latlng = (streams.get("latlng") or {}).get("data") or []
    times = (streams.get("time") or {}).get("data") or []
    alts = (streams.get("altitude") or {}).get("data") or []
    hrs = (streams.get("heartrate") or {}).get("data") or []
    points: list[dict] = []
    for i, ll in enumerate(latlng):
        if not isinstance(ll, list) or len(ll) != 2:
            continue
        lat, lng = ll
        if not (_finite(lat) and _finite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
            continue
        pt: dict = {"lat": float(lat), "lng": float(lng)}
        try:
            if i < len(times) and isinstance(times[i], (int, float)):
                offset = float(times[i])
                if _finite(times[i]):
                    pt["t"] = start_epoch + offset
            if i < len(alts) and isinstance(alts[i], (int, float)):
                altitude = float(alts[i])
                if _finite(alts[i]):
                    pt["ele"] = altitude
        except OverflowError as exc:
            raise ValueError("malformed Strava stream point") from exc
        if i < len(hrs) and isinstance(hrs[i], int) and not isinstance(hrs[i], bool):
            pt["hr"] = hrs[i]
        points.append(pt)
    return points


# --- persistence / sync -------------------------------------------------------


# Realtime resources the last sync of an Integration instance changed, handed from the sync
# tail to the post-commit publisher. Keyed weakly by the ORM instance: never mapped,
# serialized, backed up or exported, and gone with the instance.
_SYNC_RESOURCES: weakref.WeakKeyDictionary[Integration, tuple[str, ...]] = (
    weakref.WeakKeyDictionary()
)


def oauth_sync_resources(
    *, measurements: int = 0, nights: int = 0, workouts: int = 0
) -> tuple[str, ...]:
    """Resources to invalidate after a committed sync, from created+updated row counts.
    ``unchanged`` and skipped rows invalidate nothing; ``integrations`` always follows a
    sync, because status, cursor and ``unavailable`` move on every pull."""
    resources: list[str] = []
    if measurements:
        resources.append("measurements")
    if nights:
        resources.append("sleep")
    if workouts:
        resources.append("workouts")
    if nights:
        resources.append("notifications")  # a night can satisfy a "log your sleep" reminder
    resources.append("integrations")
    return tuple(resources)


def record_sync_resources(
    integration: Integration, *, measurements: int = 0, nights: int = 0, workouts: int = 0
) -> None:
    _SYNC_RESOURCES[integration] = oauth_sync_resources(
        measurements=measurements, nights=nights, workouts=workouts
    )


def sync_resources(integration: Integration, created: int) -> tuple[str, ...]:
    """What the post-commit publisher sends after one sync of this instance. A sync that
    recorded nothing counts as new measurements."""
    recorded = _SYNC_RESOURCES.pop(integration, None)
    if recorded is not None:
        return recorded
    return oauth_sync_resources(measurements=created)


class CredentialsReplaced(Exception):
    """This integration's grant was replaced, disabled or removed while a sync was running."""


# The one bounded wait before re-sealing refreshed tokens (a test seam).
_KMS_SEAL_WAIT_MAX_S = 60
_kms_seal_wait = asyncio.sleep


# A TNO v3 credential bundle: a fresh 32-byte key wrapped by the operational KMS (whose
# ``/wrap`` takes exactly one 32-byte key), and the bundle sealed under that key here.
# MAGIC | u16 len(wrapped) | wrapped | nonce(12) | AES-GCM(bundle), both bound to the row.
_KMS_CRED_MAGIC = b"KMSC\x02"
_KMS_WRAPPED_KEY_LEN = 12 + 32 + 16  # nonce, key, tag; the key service refuses any other size


def kms_credential_aad(integration_id: Any) -> bytes:
    return f"integration_cred:{integration_id}".encode("ascii")


def split_kms_credential(blob: bytes) -> tuple[bytes, bytes]:
    """(the KMS-wrapped key, the sealed bundle) of a TNO v3 credential blob; ValueError else."""
    if not blob.startswith(_KMS_CRED_MAGIC) or len(blob) < len(_KMS_CRED_MAGIC) + 2:
        raise ValueError("not a KMS credential blob")
    at = len(_KMS_CRED_MAGIC)
    size = int.from_bytes(blob[at : at + 2], "big")
    wrapped, sealed = blob[at + 2 : at + 2 + size], blob[at + 2 + size :]
    if len(wrapped) != size or size != _KMS_WRAPPED_KEY_LEN or len(sealed) < 12 + 16:
        raise ValueError("damaged KMS credential blob")
    return wrapped, sealed


def is_kms_credential(blob: bytes) -> bool:
    return blob.startswith(_KMS_CRED_MAGIC)


def join_kms_credential(wrapped: bytes, sealed: bytes) -> bytes:
    return _KMS_CRED_MAGIC + len(wrapped).to_bytes(2, "big") + wrapped + sealed


#: Names pulled samples in the dedup ledger. It belongs to the connection, not to a token, so a
#: refreshed or reconnected grant keeps it: under a new one every known sample looks new.
DEDUP_KEY = "_dedup_hmac_key"


async def seal_bundle(
    session: AsyncSession, integration: Integration, bundle: dict[str, Any], principal: Principal
) -> bytes:
    """Seal the OAuth token bundle under the operational KMS key."""
    from app.security.kms import get_kms
    from app.security.opaque import b64u_encode

    if bundle and DEDUP_KEY not in bundle:
        import os

        bundle = {**bundle, DEDUP_KEY: b64u_encode(os.urandom(32))}
    await session.flush()
    import os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    aad = kms_credential_aad(integration.id)
    key = os.urandom(32)
    wrapped = await get_kms().wrap_async(key, aad=aad)
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(key).encrypt(nonce, json.dumps(bundle).encode("utf-8"), aad)
    return join_kms_credential(wrapped, sealed)


async def store_bundle(
    session: AsyncSession, integration: Integration, bundle: dict[str, Any], principal: Principal
) -> None:
    """Encrypt and store the OAuth token bundle on the integration (Tier-1)."""
    integration.credentials_ciphertext = await seal_bundle(session, integration, bundle, principal)


async def _load_bundle(
    session: AsyncSession, integration: Integration, principal: Principal
) -> dict:
    if integration.credentials_ciphertext.startswith(_KMS_CRED_MAGIC):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        from app.security.kms import get_kms

        aad = kms_credential_aad(integration.id)
        wrapped, sealed = split_kms_credential(integration.credentials_ciphertext)
        key = await get_kms().unwrap_async(wrapped, aad=aad)
        raw = AESGCM(bytes(key)).decrypt(sealed[:12], sealed[12:], aad)
        return json.loads(raw.decode("utf-8"))
    async with open_family_cipher(
        session,
        integration.family_id,
        principal,
        reason="read integration credentials",
        for_write=False,
    ) as cipher:
        return json.loads(
            cipher.decrypt_str(
                integration.credentials_ciphertext,
                context=integration.aad_context("credentials_ciphertext"),
            )
        )


async def kept_dedup_key(
    session: AsyncSession, integration: Integration, new: dict[str, Any], principal: Principal
) -> dict[str, Any]:
    """What a reconnect carries over from the stored bundle: its dedup key, if it has one and the
    new grant isn't known to be for another vendor account (Oura and Dexcom don't name it). A
    restored connection holds no such bundle, and one that no longer opens must not stop the
    reconnect that replaces it. A key service that is busy, down or unreadable still does: going
    on without the key would add every known sample again."""
    from app.security.kms import is_integrity_failure

    try:
        split_kms_credential(integration.credentials_ciphertext)
    except ValueError:
        return {}
    try:
        bundle = await _load_bundle(session, integration, principal)
    except Exception as exc:
        if not is_integrity_failure(exc):
            raise
        return {}
    accounts = {str(b["x_user_id"]) for b in (bundle, new) if b.get("x_user_id") is not None}
    if len(accounts) > 1 or DEDUP_KEY not in bundle:
        return {}
    return {DEDUP_KEY: bundle[DEDUP_KEY]}


async def _persist_one(
    session: AsyncSession,
    result: FetchResult,
    counts: PulledCounts,
    item: PulledNight | PulledWorkout,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    provider: str,
    principal: Principal,
    cipher: FamilyCipher,
) -> None:
    """One pulled night/workout in its own savepoint. A value a canonical service rejects
    (``ValueError`` — pydantic's ``ValidationError`` is one) is skipped and counted and never
    holds the cursor; a database error, or a stored row or file that can't be read or opened,
    marks ``<kind>:persist`` failed and a storage-quota refusal ``<kind>:quota``, so the
    window is retried. Cancellation (a ``BaseException``) propagates."""
    kind = "nights" if isinstance(item, PulledNight) else "workouts"
    outcome: str
    try:
        async with session.begin_nested():
            if isinstance(item, PulledNight):
                outcome = await upsert_pulled_night(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    provider=provider,
                    night=item,
                    principal=principal,
                    cipher=cipher,
                )
            else:
                outcome = await upsert_pulled_workout(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    provider=provider,
                    workout=item,
                    principal=principal,
                    cipher=cipher,
                )
            await session.flush()
    except ValueError:
        counts.skipped += 1
        # The cloud can't supply this one, so the phone's copy must not be refused.
        result.rejected.append("sleep" if kind == "nights" else kind)
        logger.info("pulled %s skipped: rejected by its canonical service", kind)
    except HTTPException as exc:
        # A storage-quota refusal is not a malformed record: the item's savepoint
        # rolled back, nothing is counted, and the fixed retryable failure holds the cursor
        # so the same window is pulled again once capacity is freed.
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        if detail.get("code") != "storage_limit_reached":
            raise
        failure = f"{kind}:quota"
        if failure not in result.failures:
            result.failures.append(failure)
        logger.info("pulled %s held: family storage limit reached", kind)
    except (SQLAlchemyError, InvalidTag, OSError) as exc:
        # An unreadable stored row fails only its own item. A failure, not a skip: nothing
        # else shows that the stored row needs attention.
        failure = f"{kind}:persist"
        if failure not in result.failures:
            result.failures.append(failure)
        logger.warning("pulled %s failed to persist: %s", kind, type(exc).__name__)
    else:
        setattr(counts, outcome, getattr(counts, outcome) + 1)


async def _persist_pulled_activities(
    session: AsyncSession,
    *,
    integration: Integration,
    principal: Principal,
    result: FetchResult,
    since: datetime.datetime,
) -> tuple[PulledCounts, PulledCounts]:
    """Persist ``result.nights`` and ``result.workouts`` row by row; returns (nights, workouts).

    ``since`` is the sync's un-widened window start. Already-stored items older than it are
    dropped by one Tier-0 query per kind and counted ``unchanged``; everything else is
    compared and written under ONE family-cipher open — one KMS unwrap, one ``key_unwrap``
    audit row per sync, none when nothing is left (contract "One cipher open per sync")."""
    from app.services.connector_ingest import PulledCounts

    # Plain values: a rolled-back savepoint must not make us touch expired ORM attributes.
    family_id, member_id = integration.family_id, integration.member_id
    provider = integration.provider
    nights, workouts = PulledCounts(), PulledCounts()
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # Under the lock both delete endpoints take: a deletion made during the pull counts too.
    result.nights, result.workouts = await drop_deleted(
        session,
        family_id=family_id,
        member_id=member_id,
        provider=provider,
        nights=result.nights,
        workouts=result.workouts,
    )
    pending_nights, pending_workouts = await drop_stored_before(
        session,
        family_id=family_id,
        member_id=member_id,
        provider=provider,
        since=since,
        nights=result.nights,
        workouts=result.workouts,
    )
    nights.unchanged += len(result.nights) - len(pending_nights)
    workouts.unchanged += len(result.workouts) - len(pending_workouts)
    if not pending_nights and not pending_workouts:
        return nights, workouts
    async with open_family_cipher(
        session, family_id, principal, reason="persist pulled activities"
    ) as cipher:
        for pulled_night in pending_nights:
            await _persist_one(
                session,
                result,
                nights,
                pulled_night,
                family_id=family_id,
                member_id=member_id,
                provider=provider,
                principal=principal,
                cipher=cipher,
            )
        for pulled_workout in pending_workouts:
            await _persist_one(
                session,
                result,
                workouts,
                pulled_workout,
                family_id=family_id,
                member_id=member_id,
                provider=provider,
                principal=principal,
                cipher=cipher,
            )
    return nights, workouts


def _withheld_kinds(provider: str, result: FetchResult) -> set[str]:
    """The covered kinds this pull could not supply in full: a mapper or a canonical service
    left a row out, and the phone may be the only one to have it."""
    return set(result.rejected) | _kinds_of_endpoints(provider, result.skipped)


def _kinds_of_endpoints(provider: str, endpoints: list[str]) -> set[str]:
    from app.services.device_precedence import _kinds_of
    from app.services.integration_registry import get_integration

    definition = get_integration(provider)
    return _kinds_of(definition, endpoints) if definition else set()


def unavailable_column(names: list[str]) -> str | None:
    """``FetchResult.unavailable`` as the Tier-0 ``Integration.unavailable`` value: sorted,
    de-duplicated, comma-joined and at most 200 characters (the column's length) — a name
    that would overflow is left out whole, never cut."""
    joined = ""
    for name in sorted(set(names)):
        candidate = f"{joined},{name}" if joined else name
        if len(candidate) > 200:
            break
        joined = candidate
    return joined or None


async def sync_oauth_integration(
    session: AsyncSession,
    integration: Integration,
    principal: Principal,
    *,
    reauthorize: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Refresh tokens if needed, pull since the last sync and persist through the canonical
    source-scoped ingest. Returns created + corrected rows (an invalidation signal).

    Records provider failures on the row; local retryable conflicts propagate. A failed
    sub-fetch or a refused persist batch marks the row ``partial`` and holds the cursor;
    ``unavailable`` endpoints never do.
    Every write of the bundle, status, cursor and
    ``unavailable`` is conditional on the row still holding the grant this sync loaded (or
    last wrote): a reconnect that landed meanwhile (oauth_complete, under FOR UPDATE) wins,
    and this sync stops without overwriting it."""
    from app.services.connector_ingest import persist_pulled_samples
    from app.services.device_precedence import next_withheld
    from app.services.integration_registry import get_integration
    from app.services.integrations import lock_sync_grant, read_sync_grant, recheck_sync_grant

    if integration.status in {"disabled", "discontinued"}:
        return 0
    captured = await read_sync_grant(session, integration, principal, reauthorize)
    if captured is None:
        return 0
    provider = captured.provider
    bundle = json.loads(json.dumps(captured.bundle))
    if provider == "fitbit" and fitbit_legacy_retired(bundle):
        # No network call: the API is gone. Readings and the cursor stay. The dead tokens are
        # overwritten with {} (no "api" marker, so it still reads as legacy). A reconnect through
        # the Google Health API replaces the bundle and reactivates this row.
        if await lock_sync_grant(session, captured, principal, reauthorize) is None:
            return 0
        if bundle:
            await store_bundle(session, integration, {}, principal)
        integration.status = STATUS_DISCONTINUED
        integration.last_error = FITBIT_DISCONTINUED_MESSAGE
        return 0
    expected: bytes | None = None
    pending_columns: dict[str, Any] = {}
    until = _now()
    last = integration.last_synced_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=datetime.UTC)  # the SQLite test lane returns naive datetimes
    floor = until - datetime.timedelta(days=_MAX_LOOKBACK_DAYS)
    since = max(last - datetime.timedelta(days=_SYNC_OVERLAP_DAYS), floor) if last else floor
    result = FetchResult([], [])
    legacy: dict[str, tuple[uuid.UUID, datetime.datetime, datetime.datetime]] = {}
    changed = 0

    async def guarded_write(
        new_bundle: dict[str, Any] | None = None, columns: dict[str, Any] | None = None
    ) -> None:
        """Write the bundle and/or sync columns only while the row still holds ``expected``.
        Raises CredentialsReplaced (and writes nothing) once a reconnect replaced it.

        Takes the family crypto lock, which lasts until the transaction ends: a write made
        before more vendor I/O (refreshed tokens, the Polar registration) commits at once."""
        nonlocal expected
        if expected is None:
            current = await lock_sync_grant(session, captured, principal, reauthorize)
            if current is None:
                raise CredentialsReplaced
            expected = current.credentials_ciphertext
        values = dict(columns or {})
        values.setdefault("last_attempt_at", until)
        if new_bundle is not None:
            values["credentials_ciphertext"] = await seal_bundle(
                session, integration, new_bundle, principal
            )
        written = await session.execute(
            update(Integration)
            .where(
                Integration.id == integration.id,
                Integration.credentials_ciphertext == expected,
                Integration.status.notin_(["disabled", "discontinued"]),
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], written).rowcount != 1:
            raise CredentialsReplaced
        for key, value in values.items():
            set_committed_value(integration, key, value)  # in memory too, never dirty
        expected = values.get("credentials_ciphertext", expected)

    def same_polar_user(raw: object, registered: object) -> bool:
        # x_user_id may be stored as "999" or 999; the receipt is always the parsed int.
        try:
            return registered is not None and _polar_user_id(raw) == registered
        except PolarAccessError:
            return False

    def prepare_tokens(new_bundle: dict[str, Any]) -> None:
        if not new_bundle.get("scope") and bundle.get("scope"):
            # A refresh response that doesn't echo the grant keeps the recorded scopes, which
            # decide which scope-optional endpoints are requested (_scope_missing).
            new_bundle["scope"] = bundle["scope"]
        if DEDUP_KEY in bundle:
            new_bundle[DEDUP_KEY] = bundle[DEDUP_KEY]
        if provider == "polar":
            registered = bundle.get("polar_registered_user_id")
            if same_polar_user(new_bundle.get("x_user_id"), registered):
                new_bundle["polar_registered_user_id"] = registered
        # Route-retry memory isn't part of a token response; keep it across a refresh.
        if _STRAVA_PENDING_KEY in bundle and _STRAVA_PENDING_KEY not in new_bundle:
            new_bundle[_STRAVA_PENDING_KEY] = bundle[_STRAVA_PENDING_KEY]
        # Polar route-retry memory isn't part of a token response; keep it across a refresh.
        if _POLAR_PENDING_KEY in bundle and _POLAR_PENDING_KEY not in new_bundle:
            new_bundle[_POLAR_PENDING_KEY] = bundle[_POLAR_PENDING_KEY]

    async def keep_tokens(previous: dict[str, Any]) -> None:
        """Seal a REFRESHED bundle at once, before the pull: a pull whose persistence
        later exhausts the family's key budget must not lose single-use rotated tokens.
        ``guarded_write`` takes the grant/family locks and this commits them away before more
        vendor I/O. A refusal rolls back, waits ONCE (≤ 60 s, nothing held) and retries once;
        a second refusal propagates before any pull with tokens that could not be kept."""
        nonlocal captured, expected
        if bundle == previous:
            return  # no refresh happened: nothing new to keep
        for attempt in (1, 2):
            try:
                await guarded_write(bundle)
                await session.commit()
                break
            except KMSBusy as busy:
                await session.rollback()  # releases the grant/family locks before waiting
                if attempt == 2:
                    raise
                await _kms_seal_wait(min(busy.retry_after_seconds, _KMS_SEAL_WAIT_MAX_S))
                await session.refresh(integration)  # the rollback expired it
        # The stored grant is now this bundle: later phases re-lock and compare against it.
        captured = replace(captured, bundle=json.loads(json.dumps(bundle)))
        expected = None

    async def before_vendor() -> None:
        if not await recheck_sync_grant(session, captured, reauthorize):
            raise CredentialsReplaced

    async def authorize_request(_request: httpx.Request) -> None:
        await before_vendor()

    async def drop_deleted_items() -> None:
        """Before any route request, so a deleted workout costs no vendor budget."""
        result.nights, result.workouts = await drop_deleted(
            session,
            family_id=integration.family_id,
            member_id=integration.member_id,
            provider=provider,
            nights=result.nights,
            workouts=result.workouts,
        )

    async def pull(client: httpx.AsyncClient) -> None:
        nonlocal result, legacy
        result = FetchResult([], [])
        legacy = {}
        await before_vendor()
        if provider == "polar":
            user_id = _polar_user_id(bundle.get("x_user_id"))
            if bundle.get("polar_registered_user_id") != user_id:
                await register_polar_user(
                    client,
                    bundle["access_token"],
                    integration.member_id,
                    expected_provider_user_id=user_id,
                )
                bundle["polar_registered_user_id"] = user_id
                # Polar lists only exercises uploaded from now on: workout coverage starts here.
                pending_columns["registration_confirmed_at"] = _now()
        if provider == "strava":
            pending = await _drop_routed_pending(
                session, integration, _strava_pending(bundle, until)
            )
            await session.commit()
            await before_vendor()
            listed_since = _strava_list_since(since, until, pending)
            result = await fetch_readings(
                client,
                provider,
                bundle["access_token"],
                listed_since,
                until,
                scopes=_granted_scopes(bundle),
            )
            # Read-only: the identities are written after the post-pull guarded_write (edit (c)).
            await drop_deleted_items()
            legacy = await _legacy_strava_matches(session, integration, result.workouts)
            await session.commit()
            if isinstance(result, _StravaFetch):
                result.gps.difference_update(legacy)  # an adopted row is stored: not re-requested
            next_pending = await _enrich_strava_routes(
                session,
                integration,
                client,
                bundle["access_token"],
                result,
                pending,
                listed_since,
                reauthorize=before_vendor,
            )
            _set_strava_pending(bundle, next_pending)
        elif provider == "polar":
            # Polar's lists are not windowed by `since` (they serve the last 28/30 days of
            # uploads), so there is nothing to widen; pending routes are found on stored rows.
            polar_pending = _polar_pending(bundle, until)
            await before_vendor()
            result = await fetch_readings(
                client,
                provider,
                bundle["access_token"],
                since,
                until,
                scopes=_granted_scopes(bundle),
            )
            await drop_deleted_items()
            await session.commit()
            _set_polar_pending(
                bundle,
                await _enrich_polar_routes(
                    session,
                    integration,
                    client,
                    bundle["access_token"],
                    result,
                    polar_pending,
                    reauthorize=before_vendor,
                ),
            )
        else:
            result = await fetch_readings(
                client,
                provider,
                bundle["access_token"],
                since,
                until,
                scopes=_granted_scopes(bundle),
            )

    retry_budget = _retry_sleep_left.set([float(RATE_LIMIT_MAX_WAIT_S)])
    try:
        async with httpx.AsyncClient(
            timeout=30.0, follow_redirects=False, event_hooks={"request": [authorize_request]}
        ) as client:
            await before_vendor()
            refreshed = await ensure_fresh(client, provider, bundle)
            prepare_tokens(refreshed)
            previous, bundle = bundle, refreshed
            await keep_tokens(previous)
            try:
                await pull(client)
            except (OAuthUnauthorized, PolarAccessError) as exc:
                # Existing Polar access helper intentionally uses one code for 401/403.
                if isinstance(exc, PolarAccessError) and exc.code != "provider_unauthorized":
                    raise
                if not bundle.get("refresh_token"):
                    raise
                await before_vendor()
                refreshed = await refresh_tokens(
                    client, provider, bundle["refresh_token"], bundle.get("x_user_id")
                )
                prepare_tokens(refreshed)
                previous, bundle = bundle, refreshed
                await keep_tokens(previous)
                await pull(client)
        # Takes the row lock (PostgreSQL) before any data row, like oauth_complete: no
        # deadlock between a sync and a reconnect of the same row. Every data-row write comes
        # after it — the legacy-Strava adoption included.
        confirmation = dict(pending_columns)
        if (
            provider == "polar"
            and integration.registration_confirmed_at is None
            and not result.failures
        ):
            # A legacy bundle's registration receipt alone does not prove the grant still
            # works. Confirm only after a successful pull, with no extra lock across I/O.
            confirmation["registration_confirmed_at"] = _now()
        await guarded_write(bundle, confirmation)
        if provider == "strava":
            # The Integration row is locked first. Successful adoption survives a later
            # persistence rollback; a failed adoption must leave the outer transaction usable.
            try:
                async with session.begin_nested():
                    await _adopt_legacy_strava_rows(session, legacy)
            except SQLAlchemyError:
                if "workouts:persist" not in result.failures:
                    result.failures.append("workouts:persist")
                # Do not create a duplicate for a match whose identity write rolled back.
                result.workouts = [w for w in result.workouts if w.external_id not in legacy]
                logger.warning("legacy Strava rows failed to adopt")
        # The savepoint keeps persisted rotated credentials and the old cursor if a write fails.
        async with session.begin_nested():
            if provider == "strava":
                _, workouts = await _persist_pulled_activities(
                    session,
                    integration=integration,
                    principal=principal,
                    result=result,
                    since=since,
                )
                # Strava's reading_count has always meant "sessions created".
                integration.reading_count += workouts.created
                changed = workouts.created + workouts.updated
                record_sync_resources(integration, workouts=changed)
            else:
                counts = await persist_pulled_samples(
                    session,
                    integration=integration,
                    principal=principal,
                    provider=provider,
                    samples=result.samples,
                )
                nights, workouts = await _persist_pulled_activities(
                    session,
                    integration=integration,
                    principal=principal,
                    result=result,
                    since=since,
                )
                changed = counts.created + counts.updated
                if counts.refused:
                    result.failures.append("persist")
    except CredentialsReplaced:
        # The grant was reconnected, disabled or removed before anything was persisted. A
        # reconnect owns the row now (new bundle, cursor reset, nudge cleared) and its own
        # sync re-reads the window.
        logger.info(
            "oauth sync for %s (%s) stopped: grant changed or removed during sync",
            captured.id,
            provider,
        )
        return 0
    except Exception as exc:  # noqa: BLE001 — never let a sync crash the caller
        if isinstance(exc, HTTPException) and exc.status_code == 409:
            raise
        if isinstance(exc, KMSBusy):
            # A key-service refusal is retryable, never a connector failure. Write no
            # "error" status (it would prompt a reconnect): the caller rolls back this phase,
            # the grant, committed batches and the cursor stay, and the next pass resumes.
            raise
        if expected is not None:
            # A persistence savepoint rollback may expire the row; refresh it while the
            # final phase still owns all family/grant locks before recording its error.
            with session.no_autoflush:
                await session.scalar(
                    select(Integration)
                    .where(Integration.id == captured.id)
                    .execution_options(populate_existing=True)
                )
        try:
            await guarded_write(
                bundle,
                {
                    **pending_columns,
                    "status": "error",
                    "last_error": (
                        str(exc)[:300]
                        if isinstance(exc, OAuthError)
                        else "unexpected error during sync"
                    ),
                },
            )
        except CredentialsReplaced:
            pass
        logger.warning(
            "oauth sync failed for %s (%s): %s", integration.id, provider, type(exc).__name__
        )
        return 0
    finally:
        _retry_sleep_left.reset(retry_budget)
    tail: dict[str, Any] = (
        {"status": "error", "last_error": ("partial: " + ",".join(result.failures))[:300]}
        if result.failures
        else {
            "status": "active",
            "last_error": None,
            "last_synced_at": until,
            # Only a complete pull says what this grant can and cannot read; a partial one
            # keeps the previous value (so a first pull that is partial shows no nudge yet).
            "unavailable": unavailable_column(result.unavailable),
        }
    )
    tail["coverage_withheld"] = next_withheld(
        integration.coverage_withheld,
        skipped=_withheld_kinds(provider, result),
        since=since,
        # Polar lists the last 28 nights and 30 days of exercises whatever `since` is.
        list_since=(
            dict.fromkeys(("sleep", "workouts"), until - datetime.timedelta(days=27))
            if provider == "polar"
            else {}
        ),
        unread=_kinds_of_endpoints(provider, result.unavailable),
        kinds=definition.cloud_covers if (definition := get_integration(provider)) else (),
        resumes_from=last - datetime.timedelta(days=_SYNC_OVERLAP_DAYS) if last else None,
        complete=not result.failures,
    )
    try:
        await guarded_write(None, tail)
    except CredentialsReplaced:
        # Rows already persisted stay (same person, same vendor; replays dedup); the
        # reconnect's bundle, reset cursor and cleared nudge are left exactly as it wrote them.
        with session.no_autoflush:
            await session.scalar(
                select(Integration)
                .where(Integration.id == captured.id)
                .execution_options(populate_existing=True)
            )
    if provider != "strava":
        record_sync_resources(
            integration,
            measurements=counts.created + counts.updated,
            nights=nights.created + nights.updated,
            workouts=workouts.created + workouts.updated,
        )
    return changed
