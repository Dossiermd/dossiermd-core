"""LibreView (Abbott LibreLinkUp) CGM connector.

The server pulls a user's *own* glucose from LibreLinkUp using their credentials —
inbound only, no patient data leaves. Credentials are encrypted under the family DEK
(``Integration.credentials_ciphertext``) and decrypted through the audited boundary
only when a sync runs. Reference protocol: PTST/LibreView-HomeAssistant.

The network client is pure (no DB); ``sync_integration`` orchestrates decrypt → pull
→ store as encrypted ``blood_glucose`` measurements (deduped by timestamp).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import FamilyMember
from app.models.integration import Integration
from app.models.measurement import Measurement, MetricType, ObservationSource
from app.schemas import ImportRejection
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.bounded_http import BoundedBodyError, decode_strict_json, read_bounded_body
from app.services.health_import import ImportedSample
from app.services.integration_authority import lock_integration_actor
from app.services.measurement import (
    MeasurementDraft,
    MeasurementValue,
    create_measurements_bulk,
    open_chunk_reading_keys,
)
from app.services.measurement_import import normalise_and_validate_sample
from app.services.profile_sync import lock_measurement_families, mirror_measurements_bulk

logger = logging.getLogger("dossiermd.libreview")

_DEFAULT_HOST = "api.libreview.io"
# LibreLinkUp android app handshake headers (required, or the API 4xxs). The
# `version` is checked against a server minimum; if it's too old the API returns
# status 920 with the required `minimumVersion`, which we read and retry with.
_BASE_HEADERS = {
    # Identity only, so every body is read through the 1 MiB bound
    # (``_request``) and a small gzip can never inflate into gigabytes.
    "accept-encoding": "identity",
    "cache-control": "no-cache",
    "connection": "Keep-Alive",
    "content-type": "application/json",
    "product": "llu.android",
}
_DEFAULT_VERSION = "4.16.0"
# Dedup-window cap when syncing (matches oauth_health): never scan more than this
# far back for already-stored readings.
_MAX_LOOKBACK_DAYS = 90
# The same no-future rule as ``MeasurementCreate._not_in_future``.
_FUTURE_GRACE = datetime.timedelta(minutes=5)
_UNREADABLE = "LibreView sent a response DossierMD could not read"


def _headers(version: str, token: str | None = None, user_id: str | None = None) -> dict[str, str]:
    h = {**_BASE_HEADERS, "version": version}
    if token:
        h["authorization"] = f"Bearer {token}"
    if user_id:
        # Newer LibreLinkUp requires the account-id (sha256 of the user id).
        h["account-id"] = hashlib.sha256(user_id.encode()).hexdigest()
    return h


_VERSION = re.compile(r"\d{1,4}(?:\.\d{1,4}){0,3}")


def _min_version(body: dict) -> str | None:
    """If LibreLinkUp rejected the client version (status 920), the required version: only a
    plain dotted number, since it is sent back as a header."""
    data = body.get("data") if body.get("status") == 920 else None
    version = data.get("minimumVersion") if isinstance(data, dict) else None
    return version if isinstance(version, str) and _VERSION.fullmatch(version) else None


def _mg_dl(value: object) -> float | None:
    """A finite glucose number, or None for anything else (text, NaN, infinity)."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _note_skipped(count: int, what: str) -> None:
    """Points left out of a sync are counted in the log by reason, never with their values."""
    if count:
        logger.warning("libreview: skipped %d %s reading(s)", count, what)


class LibreViewError(Exception):
    """A user-facing LibreView problem (bad credentials, unreachable, …)."""


async def _request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict | None = None,
) -> tuple[int, dict]:
    """One LibreLinkUp call, its body read through ``read_bounded_body`` (1 MiB, identity
    only) and ``decode_strict_json``. Any transport, size, encoding or JSON problem is
    a ``LibreViewError``; a non-object body reads as ``{}``."""
    try:
        async with client.stream(method, url, headers=headers, json=json_body) as response:
            status = response.status_code
            if status >= 500:
                raise LibreViewError(f"LibreView is unavailable ({status})")
            raw = await read_bounded_body(response)
    except httpx.HTTPError as exc:
        raise LibreViewError("could not reach LibreView") from exc
    except BoundedBodyError as exc:
        raise LibreViewError(_UNREADABLE) from exc
    if not raw:
        return status, {}
    try:
        body = decode_strict_json(raw)
    except (ValueError, RecursionError) as exc:
        raise LibreViewError(_UNREADABLE) from exc
    return status, body if isinstance(body, dict) else {}


# Which followed patient a connection imports. A LibreLinkUp account lists EVERY patient it
# follows (a parent following two children is ordinary), so taking the first one wrote one
# person's glucose into another person's record. A connection now pins the patient it was made
# for and refuses to guess. Twins, byte-identical: Android `data/LibreLinkUpClient.kt` and iOS
# `Data/LibreLinkUpClient.swift` (`PATIENT_AMBIGUOUS`, `PATIENT_GONE`, `selectPatient`).
NOT_FOLLOWING = (
    "Connected to LibreView, but this account isn't following any Libre patient. "
    "LibreLinkUp only shares data with followers: in the LibreLink (patient) app, go to "
    "Connected Apps → LibreLinkUp and invite this account's email, then sync again. "
    "(To pull your own sensor you'll need a separate follower email — an account can't "
    "follow itself.)"
)
PATIENT_AMBIGUOUS = (
    "This LibreLinkUp account follows more than one person, so DossierMD can't tell whose "
    "glucose to import. Connect a LibreLinkUp follower account that follows only this person."
)
PATIENT_GONE = (
    "This LibreLinkUp account no longer follows the person it was connected for, so nothing "
    "was imported. Disconnect LibreView and connect it again."
)


def select_patient(patients: list[object], pinned: str | None) -> str:
    """The followed patient whose glucose this connection imports.

    ``pinned`` is the patient the connection was made for. Without one, only an account that
    follows exactly one patient is unambiguous; anything else refuses rather than guess, since
    a misattributed glucose reading is worse than a missing one."""
    ids = [
        pid
        for p in patients
        if isinstance(p, dict) and isinstance(pid := p.get("patientId"), str) and pid.strip()
    ]
    if not ids:
        raise LibreViewError(NOT_FOLLOWING)
    if pinned and pinned.strip():
        if pinned in ids:
            return pinned
        raise LibreViewError(PATIENT_GONE)
    if len(ids) == 1:
        return ids[0]
    raise LibreViewError(PATIENT_AMBIGUOUS)


@dataclass
class GlucoseReading:
    measured_at: datetime.datetime
    value_mgdl: float


def _plausible(reading: GlucoseReading) -> bool:
    checked = normalise_and_validate_sample(
        ImportedSample(
            MetricType.blood_glucose,
            reading.value_mgdl,
            None,
            "mg/dL",
            reading.measured_at,
            None,
            None,
        )
    )
    return not isinstance(checked, ImportRejection)


def _parse_ts(s: object) -> datetime.datetime | None:
    """Parse a LibreView timestamp as UTC. Use this only for ``FactoryTimestamp`` (which is
    UTC); LibreView's plain ``Timestamp`` is *device-local* and must NOT be stamped UTC (that
    shifts readings by the user's offset — e.g. an hour into the future in BST)."""
    if not isinstance(s, str):
        return None
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M %p"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.UTC)
        except ValueError:
            continue
    return None


def _reading_ts(item: dict) -> datetime.datetime | None:
    """Prefer the UTC ``FactoryTimestamp``; fall back to the local ``Timestamp`` only if it's
    missing (rare) — better an approximate time than none."""
    return _parse_ts(item.get("FactoryTimestamp")) or _parse_ts(item.get("Timestamp"))


async def _login(
    client: httpx.AsyncClient, host: str, email: str, password: str
) -> tuple[str | None, str | None, str | None]:
    """Returns (token, user_id, region). On a regional redirect, token is None and
    region is set so the caller re-logs in at the regional host."""

    async def _post(version: str) -> dict:
        _, body = await _request(
            client,
            "POST",
            f"https://{host}/llu/auth/login",
            headers=_headers(version),
            json_body={"email": email, "password": password},
        )
        return body

    body = await _post(_DEFAULT_VERSION)
    minv = _min_version(body)
    if minv:  # client too old — retry login with the server-required version
        logger.warning("libreview login: server requires version %s", minv)
        body = await _post(minv)
    data = body.get("data") or {}
    if data.get("redirect") and data.get("region"):
        return None, None, data["region"]
    ticket = data.get("authTicket") or {}
    token = ticket.get("token")
    user_id = (data.get("user") or {}).get("id")
    if not token or not user_id:
        raise LibreViewError("login failed — check your LibreView email and password")
    return token, user_id, data.get("region")


def _host_for_region(region: str | None) -> str:
    """Build the regional API host, refusing any region that isn't a bare alphanumeric token —
    so a value interpolated into the host (from the request OR Abbott's redirect) can never
    inject a different authority/path. httpx is also called with redirects disabled."""
    if not region:
        return _DEFAULT_HOST
    if not re.fullmatch(r"[a-z0-9]{2,10}", region):
        raise LibreViewError("LibreView returned an unexpected region")
    return f"api-{region}.libreview.io"


async def fetch_glucose(
    email: str,
    password: str,
    region: str | None = None,
    *,
    patient_id: str | None = None,
    before_request: Callable[[], Awaitable[None]] | None = None,
) -> tuple[list[GlucoseReading], str | None, str]:
    """Log in and pull the recent glucose graph of the pinned (or only) followed patient.
    Returns (readings, region, patient_id); see :func:`select_patient`."""
    host = _host_for_region(region)

    async def authorize_request(_request: httpx.Request) -> None:
        if before_request is not None:
            await before_request()

    async with httpx.AsyncClient(
        timeout=20.0, follow_redirects=False, event_hooks={"request": [authorize_request]}
    ) as client:
        token, user_id, red = await _login(client, host, email, password)
        if token is None and red:  # follow the regional redirect once
            region = red
            host = _host_for_region(region)
            token, user_id, _ = await _login(client, host, email, password)
        # logger-credential-leak: logs only bool(token)/bool(user_id) presence flags.
        logger.warning(  # nosemgrep
            "libreview login: token=%s user_id=%s region=%s host=%s",
            bool(token),
            bool(user_id),
            region,
            host,
        )
        if not token or not user_id:
            raise LibreViewError("login failed — check your LibreView email and password")

        version = _DEFAULT_VERSION
        auth = _headers(version, token, user_id)
        connections = f"https://{host}/llu/connections"
        http_status, conns = await _request(client, "GET", connections, headers=auth)
        minv = _min_version(conns)
        if minv:  # client version too old — adopt the server's minimum and retry
            logger.warning("libreview connections: server requires version %s, retrying", minv)
            version = minv
            auth = _headers(version, token, user_id)
            http_status, conns = await _request(client, "GET", connections, headers=auth)
        data = conns.get("data")
        # PHI-safe diagnostics: shape only (status, keys, lengths) — never values.
        logger.warning(
            "libreview connections: http=%s status=%s top_keys=%s data_type=%s data_keys=%s msg=%r",
            http_status,
            conns.get("status"),
            sorted(conns.keys()),
            type(data).__name__,
            (
                sorted(data.keys())
                if isinstance(data, dict)
                else f"list[{len(data)}]"
                if isinstance(data, list)
                else None
            ),
            conns.get("message") or conns.get("error"),
        )
        # Normally `data` is a list of patients you follow. Some accounts/regions
        # return a single object, or an error/empty shape — handle all of them.
        if isinstance(data, list):
            patients = data
        elif isinstance(data, dict) and data.get("patientId"):
            patients = [data]
        else:
            patients = []
        # An empty list means this account follows no Libre patient: LibreLinkUp only exposes
        # patients you FOLLOW, so your own sensor isn't returned to your own account. Surface
        # that clearly rather than reporting a "successful" sync that imported nothing.
        patient_id = select_patient(patients, patient_id)
        _, graph = await _request(
            client,
            "GET",
            f"https://{host}/llu/connections/{quote(str(patient_id), safe='')}/graph",
            headers=auth,
        )
        gdata = graph.get("data") if isinstance(graph.get("data"), dict) else {}
        readings: list[GlucoseReading] = []
        points = gdata.get("graphData")
        connection = gdata.get("connection")
        current = connection.get("glucoseMeasurement") if isinstance(connection, dict) else None
        malformed = 0
        # No current measurement (the sensor is off, say) is no data, not a bad point.
        for p in [
            *(points if isinstance(points, list) else []),
            *([] if current is None else [current]),
        ]:
            ts = _reading_ts(p) if isinstance(p, dict) else None
            v = _mg_dl(p.get("ValueInMgPerDl")) if isinstance(p, dict) else None
            if ts is not None and v is not None:
                readings.append(GlucoseReading(ts, v))
            else:
                malformed += 1
        _note_skipped(malformed, "malformed")
        return readings, region, patient_id


def _credentials(cipher, integration: Integration) -> dict:
    return json.loads(
        cipher.decrypt_str(
            integration.credentials_ciphertext,
            context=integration.aad_context("credentials_ciphertext"),
        )
    )


async def encrypt_credentials(
    session: AsyncSession, integration: Integration, creds: dict, principal: Principal
) -> None:
    """Encrypt and store {email, password} on the integration (Tier-1)."""
    async with open_family_cipher(
        session, integration.family_id, principal, reason="store integration credentials"
    ) as cipher:
        integration.credentials_ciphertext = cipher.encrypt_str(
            json.dumps(creds), context=integration.aad_context("credentials_ciphertext")
        )


async def sync_integration(
    session: AsyncSession,
    integration: Integration,
    principal: Principal,
    *,
    reauthorize: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Pull glucose for one integration and store new readings as encrypted
    measurements (deduped by timestamp). Returns the number of new readings.
    Records the outcome on the integration row (status/last_error/last_synced_at)."""
    from app.services.integrations import lock_sync_grant, read_sync_grant, recheck_sync_grant
    from app.services.oauth_health import CredentialsReplaced

    if integration.status in {"disabled", "discontinued"}:
        return 0
    captured = await read_sync_grant(session, integration, principal, reauthorize)
    if captured is None:
        return 0
    creds = captured.bundle
    error = None

    # Credential audit/creation finishes before the vendor await. Revalidate on return.
    await session.commit()
    if not await recheck_sync_grant(session, captured, reauthorize):
        return 0

    async def before_request() -> None:
        if not await recheck_sync_grant(session, captured, reauthorize):
            raise CredentialsReplaced

    try:
        readings, region, patient_id = await fetch_glucose(
            creds["email"],
            creds["password"],
            captured.region,
            patient_id=creds.get("patient_id"),
            before_request=before_request,
        )
    except CredentialsReplaced:
        return 0
    except LibreViewError as exc:
        error = str(exc)[:300]
    except Exception:  # noqa: BLE001 — never let a sync crash the caller
        if await lock_integration_actor(session, integration) is None:
            return 0
        logger.warning("libreview sync failed for %s", integration.id, exc_info=True)
        error = "unexpected error during sync"

    if await lock_sync_grant(session, captured, principal, reauthorize) is None:
        return 0
    integration.last_attempt_at = datetime.datetime.now(tz=datetime.UTC)
    if error is not None:
        integration.status = "error"
        integration.last_error = error
        return 0

    actor = await lock_integration_actor(session, integration)
    if actor is None:
        return 0
    integration.region = region
    if creds.get("patient_id") != patient_id:
        # First unambiguous sync of this connection: pin the patient, so a later change in
        # whom the account follows can never redirect another person's glucose here.
        await encrypt_credentials(
            session, integration, {**creds, "patient_id": patient_id}, principal
        )
    member = await session.get(FamilyMember, integration.member_id)
    await lock_measurement_families(
        session, family_id=integration.family_id, user_id=member.user_id if member else None
    )
    # Dedup against what we already stored for this person (minute precision), bounded
    # to the incoming readings' window (LibreLinkUp's graph covers ~12h) with a 90-day
    # cap — mirrors oauth_health's ``_MAX_LOOKBACK_DAYS`` — and fetching ONLY the
    # timestamp column, never materializing the full encrypted glucose history.
    now = datetime.datetime.now(tz=datetime.UTC)
    # A reading stamped ahead of real time (the device-local ``Timestamp`` fallback east
    # of UTC) is dropped, as every API write path refuses it, so it can never pose as latest.
    past = [r for r in readings if r.measured_at <= now + _FUTURE_GRACE]
    _note_skipped(len(readings) - len(past), "future-dated")
    # The bulk write refuses an implausible value whole, so it is left out here.
    readings = [r for r in past if _plausible(r)]
    _note_skipped(len(past) - len(readings), "out-of-range")
    window_start = now - datetime.timedelta(days=_MAX_LOOKBACK_DAYS)
    if readings:
        oldest = min(r.measured_at for r in readings)
        window_start = max(window_start, oldest - datetime.timedelta(minutes=1))
    existing = {
        ts.replace(second=0, microsecond=0)
        for ts in (
            await session.execute(
                select(Measurement.measured_at).where(
                    Measurement.member_id == integration.member_id,
                    Measurement.metric_type == MetricType.blood_glucose,
                    Measurement.measured_at >= window_start,
                )
            )
        ).scalars()
    }
    async with (
        open_chunk_reading_keys(
            session,
            family_id=integration.family_id,
            member_id=integration.member_id,
            start=window_start,
            principal=principal,
            reason="sync libreview glucose",
            metric_types={MetricType.blood_glucose},
        )
        if readings
        else nullcontext(([], None))
    ) as (packed_keys, cipher):
        existing.update(at.replace(second=0, microsecond=0) for _, _, at in packed_keys)
        drafts: list[MeasurementDraft] = []
        for r in readings:
            key = r.measured_at.replace(second=0, microsecond=0)
            if key in existing:
                continue
            existing.add(key)
            drafts.append(
                MeasurementDraft(
                    member_id=integration.member_id,
                    metric_type=MetricType.blood_glucose,
                    unit="mg/dL",
                    measured_at=r.measured_at,
                    reading=MeasurementValue(value=r.value_mgdl, value2=None, notes=None),
                    source=ObservationSource.device,
                )
            )
        # ONE boundary open + one aggregated audit row for the whole sync, instead of one
        # per pulled reading.
        rows = await create_measurements_bulk(
            session,
            family_id=integration.family_id,
            drafts=drafts,
            write_mode="ingest",
            principal=principal,
            reason="sync libreview glucose",
            cipher=cipher,
        )
    created = len(rows)

    # Mirror into this person's selves in their other units (like manual/companion ingest) so
    # connector glucose follows the person across co-owned units. Only a login member mirrors.
    if member is not None and member.user_id is not None:
        await mirror_measurements_bulk(
            session,
            primaries=[(row, member, d.reading) for row, d in zip(rows, drafts, strict=True)],
            principal=principal,
            acting_user_id=actor,
            feature="integration_libreview",
        )

    integration.status = "active"
    integration.last_error = None
    integration.last_synced_at = datetime.datetime.now(tz=datetime.UTC)
    integration.reading_count += created
    return created
