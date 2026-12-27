"""Cloud connections take precedence over the same provider's phone uploads.

A phone (`source="health_app"`) row is skipped only inside the period a cloud connection covers
and only for data types that connector actually fetches: its `source_app` is a connected
provider's label, its kind is covered for that connection, and its time is on/after the kind's
coverage start. Everything else is
accepted. After an outage beyond the fetch horizon, the days no pull could reach back to stay the
phone's (``next_withheld``), so a re-import restores them. Tier-0 only: never decrypts.

"""

from __future__ import annotations

import datetime
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.integration import Integration
from app.models.measurement import MetricType, ObservationSource, promoted_metric_for
from app.services.integration_registry import IntegrationDef, get_integration, is_available
from app.services.oauth_health import STATUS_DISCONTINUED, fitbit_connect_retired
from app.services.oauth_health import is_enabled as provider_enabled

SLEEP_KIND = "sleep"
WORKOUTS_KIND = "workouts"
# Staleness windows that differ from a kind's backfill days: how long a connection may go
# without a successful pull and still recover the gap on its next one.
_RESUME_DAYS: dict[tuple[str, str], int] = {}
# The structured 409 a covered singleton upload answers with; the phones settle it as skipped.
CLOUD_PRECEDENCE_DETAIL = {
    "code": "cloud_precedence",
    "message": "A connected cloud account supplies this data for this period.",
}


@dataclass(frozen=True)
class CloudCoverage:
    kinds: dict[str, datetime.datetime]  # kind -> coverage start (aware UTC)
    # kind -> each [from, to) no pull has read in full: it skipped a row, or never reached back.
    gaps: dict[str, list[tuple[datetime.datetime, datetime.datetime]]] = field(default_factory=dict)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def measurement_kind(metric_type: MetricType | str, custom_metric: str | None) -> str:
    metric = MetricType(metric_type)
    if metric is not MetricType.other:
        return str(metric.value)
    # Legacy names an earlier migration promoted are the cloud's first-class kinds: Android still
    # uploads Health Connect HRV / resting HR / VO2 max as other:<name>.
    promoted = promoted_metric_for(custom_metric)
    if promoted is not None:
        return str(promoted.value)
    return f"other:{(custom_metric or '').strip().lower()}"


def _utc(at: datetime.datetime) -> datetime.datetime:
    # SQLite hands back naive UTC; Postgres and request bodies hand back aware values.
    return at.replace(tzinfo=datetime.UTC) if at.tzinfo is None else at.astimezone(datetime.UTC)


def _kinds_of(definition: IntegrationDef, endpoints: Iterable[str]) -> set[str]:
    """The covered kinds any of these fetch endpoints supplies."""
    return {kind for name in endpoints for kind in definition.endpoint_kinds.get(name, ())}


type _Spans = list[tuple[datetime.datetime, datetime.datetime | None]]


def _withheld_spans(column: str | None) -> dict[str, _Spans]:
    """``Integration.coverage_withheld``: kind -> its [from, to) periods in order. Only the last
    can still be open (``to`` None)."""
    parse = datetime.datetime.fromisoformat
    return {
        kind: [(parse(first), parse(end) if end else None) for first, end in spans]
        for kind, spans in json.loads(column or "{}").items()
    }


def _withhold(spans: _Spans, first: datetime.datetime, end: datetime.datetime | None) -> None:
    """Add [first, end) to the ordered spans, joined with the ones it touches. It never ends
    before the last of them starts."""
    while spans and (spans[-1][1] is None or spans[-1][1] >= first):
        start, stop = spans.pop()
        first = min(first, start)
        end = None if end is None or stop is None else max(end, stop)
    spans.append((first, end))


def next_withheld(
    column: str | None,
    *,
    skipped: set[str],
    since: datetime.datetime,
    list_since: dict[str, datetime.datetime],
    unread: set[str],
    kinds: Iterable[str],
    resumes_from: datetime.datetime | None,
    complete: bool,
) -> str | None:
    """The column after a pull that read every row from ``since`` on (from ``list_since`` for a
    kind whose list reaches back a fixed time instead). A kind it skipped a row of is withheld
    from there, open-ended. A complete pull that skipped nothing of a kind restores it, but only
    for what it read: only the phone can supply a row skipped earlier than that. ``unread``: the
    kinds of an endpoint that refused this grant, so nothing is known about their rows.
    ``resumes_from``: where the last complete pull's overlap starts (None before the first one).
    A complete pull of the covered ``kinds`` that starts later than that, after a long outage,
    leaves a hole no later pull reads, so they are withheld there for good."""
    withheld = _withheld_spans(column)
    # Vendors list by the wearer's local date, up to 14 hours from UTC's: a row this close to
    # the start of the window may or may not have been read.
    margin = datetime.timedelta(days=1)
    for kind in skipped:
        _withhold(withheld.setdefault(kind, []), list_since.get(kind, since) - margin, None)
    if complete:
        for kind in withheld.keys() - skipped - unread:
            read = list_since.get(kind, since)
            withheld[kind] = [
                (first, min(end or read + margin, read + margin))
                for first, end in withheld[kind]
                if first < read - margin
            ]
    if complete and resumes_from is not None:
        for kind in kinds:
            read = list_since.get(kind, since)
            if resumes_from < read - margin:
                _withhold(withheld.setdefault(kind, []), resumes_from, read + margin)
    column_value = {
        kind: [[first.isoformat(), end.isoformat() if end else None] for first, end in spans]
        for kind, spans in sorted(withheld.items())
        if spans
    }
    return json.dumps(column_value) if column_value else None


def _covered_starts(
    definition: IntegrationDef,
    *,
    connected_at: datetime.datetime,
    last_synced_at: datetime.datetime | None,
    unavailable: str | None,
    coverage_withheld: str | None = None,
    last_error: str | None,
    now: datetime.datetime,
    registration_confirmed_at: datetime.datetime | None = None,
) -> dict[str, datetime.datetime]:
    """One connection's covered kinds and their coverage starts."""
    if last_synced_at is None:
        return {}  # a grant is not proof of even one completed pull
    connected = _utc(connected_at)
    # A (re)connect resets the cursor on (re)connect and advances it only after a complete pull.
    last_ok = _utc(last_synced_at)
    # A kind is withheld when ANY endpoint supplying it is unavailable to this grant.
    withheld = _kinds_of(definition, (unavailable or "").split(","))
    # ... or while the pulls skip a row of it: only the phone may have that one.
    withheld |= {
        kind for kind, spans in _withheld_spans(coverage_withheld).items() if spans[-1][1] is None
    }
    if last_error is not None:
        # Any sync error leaves optional capabilities uncertain until a complete pull clears
        # last_error and replaces the unavailable snapshot (controller U4 / T2-R1).
        withheld |= _kinds_of(definition, definition.scope_optional)
    starts: dict[str, datetime.datetime] = {}
    for kind, (days, since) in definition.cloud_covers.items():
        if kind in withheld:
            continue
        resume = _RESUME_DAYS.get((definition.key, kind), days)
        if last_ok < now - datetime.timedelta(days=resume):
            continue  # stale: the next pull could no longer recover this kind's gap
        start = connected - datetime.timedelta(days=days)
        if since is not None:
            start = max(
                connected,
                start,
                datetime.datetime.combine(since, datetime.time(), tzinfo=datetime.UTC),
            )
        if kind in definition.registration_anchored:
            if registration_confirmed_at is None:
                continue  # the cloud cannot fetch these until registration is confirmed
            start = max(start, _utc(registration_confirmed_at))
        starts[kind] = start
    return starts


async def cloud_coverage(
    session: AsyncSession, *, family_id: uuid.UUID, member_id: uuid.UUID
) -> dict[str, CloudCoverage]:
    """Per provider label: each covered kind's start; a label with nothing covered is absent.
    Keyed on the path family AND the member, so another family's connection never applies
    (IDOR rule)."""
    rows = (
        await session.execute(
            select(
                Integration.provider,
                Integration.connected_at,
                Integration.last_synced_at,
                Integration.unavailable,
                Integration.coverage_withheld,
                Integration.last_error,
                Integration.registration_confirmed_at,
            ).where(
                Integration.family_id == family_id,
                Integration.member_id == member_id,
                Integration.status.not_in(("disabled", STATUS_DISCONTINUED)),
                Integration.credentials_ciphertext != b"",
            )
        )
    ).all()
    now = _now()
    found: dict[str, CloudCoverage] = {}
    for row in rows:
        provider, connected_at, last_synced_at, unavailable, skipped, last_error, confirmed = row
        definition = get_integration(provider)
        if (
            definition is None
            or not is_available(definition)
            or not definition.cloud_covers
            or not provider_enabled(provider)
        ):
            continue
        # This registry entry describes only the legacy Fitbit fetcher. Its API stops at
        # the cutoff even before the worker marks the row. A future Google Health connector
        # must select its own coverage using the bundle's api="google_health" discriminator;
        # coverage here stays Tier-0 and never opens the token bundle.
        if provider == "fitbit" and fitbit_connect_retired():
            continue
        covered = _covered_starts(
            definition,
            connected_at=connected_at,
            last_synced_at=last_synced_at,
            unavailable=unavailable,
            coverage_withheld=skipped,
            last_error=last_error,
            now=now,
            registration_confirmed_at=confirmed,
        )
        gaps = _withheld_spans(skipped)
        for label in definition.device_origins:
            for kind, start in covered.items():
                coverage = found.setdefault(label, CloudCoverage(kinds={}))
                # Two rows for one provider (pre-phase-4 duplicates): the earlier start wins.
                if kind not in coverage.kinds or start < coverage.kinds[kind]:
                    coverage.kinds[kind] = start
                if kind in gaps:
                    coverage.gaps.setdefault(kind, []).extend(
                        (first, end) for first, end in gaps[kind] if end
                    )
    return found


def _covers(
    coverage: dict[str, CloudCoverage],
    *,
    source_app: str | None,
    kind: str,
    first: datetime.datetime,
    last: datetime.datetime,
) -> bool:
    """Whether the cloud supplies all of [first, last]."""
    found = coverage.get(source_app) if source_app is not None else None
    if found is None or kind not in found.kinds or first < found.kinds[kind]:
        return False
    return all(last < start or first >= end for start, end in found.gaps.get(kind, []))


def cloud_covered(
    coverage: dict[str, CloudCoverage],
    *,
    source_app: str | None,
    kind: str,
    at: datetime.datetime,
) -> bool:
    return _covers(coverage, source_app=source_app, kind=kind, first=_utc(at), last=_utc(at))


def cloud_covered_date(
    coverage: dict[str, CloudCoverage],
    *,
    source_app: str | None,
    kind: str,
    day: datetime.date,
) -> bool:
    """A date without a timezone can span UTC+14 midnight to UTC−12 end-of-day.

    Cover the whole possible interval or accept the phone row. In particular, noon UTC
    cannot prove that an activity happened after a same-day Polar registration.
    """
    midnight = datetime.datetime.combine(day, datetime.time(), tzinfo=datetime.UTC)
    return _covers(
        coverage,
        source_app=source_app,
        kind=kind,
        first=midnight - datetime.timedelta(hours=14),
        last=midnight + datetime.timedelta(days=1, hours=12),
    )


async def upload_is_cloud_covered(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    source: ObservationSource | str,
    source_app: str | None,
    kind: str,
    at: datetime.datetime | datetime.date,
) -> bool:
    """The singleton routes' check. Only platform uploads are ever covered."""
    if source != ObservationSource.health_app.value or source_app is None:
        return False
    coverage = await cloud_coverage(session, family_id=family_id, member_id=member_id)
    if not isinstance(at, datetime.datetime):
        return cloud_covered_date(coverage, source_app=source_app, kind=kind, day=at)
    return cloud_covered(coverage, source_app=source_app, kind=kind, at=at)
