"""File-import helpers that need a session and/or an open crypto boundary.

The pure half — the parsers, ``MAX_PARSE_ROWS`` and ``count_failed_rows`` — lives in
``app.services.health_import``. This module owns the parts that have to touch the
database or decrypt, so the import endpoint has exactly ONE definition of each and no
call site grows a local variant.
"""

from __future__ import annotations

import datetime
import json
import math
import uuid
from dataclasses import asdict, dataclass
from typing import Literal, cast

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import ActorType
from app.models.family import FamilyMember
from app.models.import_run import ImportRun
from app.models.measurement import (
    HealthDataSource,
    Measurement,
    MeasurementChunk,
    MetricType,
    ObservationSource,
    SourceKind,
)
from app.schemas import (
    ImportIssue,
    ImportLimits,
    ImportPreviewOut,
    ImportRejection,
    ImportSeriesSummary,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.health_import import FORMAT_LABELS, ImportedSample, count_failed_rows
from app.services.import_issues import (
    MAX_IMPORT_ISSUES,
    ImportIssueCode,
    ParsedImportIssue,
    format_import_issue,
    make_import_issue,
    safe_import_warning,
    unreadable_warning,
    valid_import_issue_fields,
)
from app.services.integration_authority import subject_live
from app.services.measurement import (
    ChunkReading,
    MeasurementDraft,
    MeasurementReadTooLarge,
    MeasurementValue,
    _custom_metric_tokens,
    create_measurements_bulk,
    read_series,
)
from app.services.measurement_units import (
    MeasurementRefusal,
    measurement_ingest_unit,
    measurement_storage_unit,
    prepare_measurement_value,
)
from app.services.measurement_window import inclusive_instant_successor
from app.services.profile_sync import (
    lock_measurement_families,
    lock_profile_families,
    mirror_measurements_bulk,
    require_profile_source_write,
)


def minute_key(dt: datetime.datetime) -> datetime.datetime:
    """Truncate to the minute in UTC, tz-normalised.

    THE one definition. The importer stamps tz-AWARE UTC but a driver can hand the
    stored column back NAIVE (SQLite does), and an aware datetime never equals a naive
    one — without this the dedup set silently missed every row and a re-uploaded export
    doubled the data.
    """
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.UTC)
    return aware.astimezone(datetime.UTC).replace(second=0, microsecond=0)


DedupKey = tuple[MetricType, str | None, datetime.datetime]


def reading_key(
    metric_type: MetricType, custom_metric: str | None, measured_at: datetime.datetime
) -> DedupKey:
    """THE dedup key tuple for one reading: (metric_type, custom_metric, minute_key(...)).

    Pulled out so `existing_reading_keys`, `plan_import` and
    `commit_import`'s late-duplicate pass all build the SAME tuple, instead of three
    inline copies that the next person changing the key shape could update two of and
    miss the third. Takes the three components explicitly rather than an
    ``ImportedSample``/``Measurement`` duck type — the call sites don't share one input
    shape, and guessing at attribute names here would just move the drift risk rather
    than remove it.
    """
    return (metric_type, custom_metric, minute_key(measured_at))


class ImportDedupWindowTooLarge(RuntimeError):
    """The file's window covers more existing readings than can be checked for duplicates.
    Callers roll back and answer 422 ``import_dedup_window_too_large``."""


class UnreadableStored:
    """Stored data in a file's window that can't be read, found by its plain columns."""

    def __init__(
        self, cipher: FamilyCipher, items: list[MeasurementChunk | Measurement | ChunkReading]
    ) -> None:
        self._cipher = cipher
        self._names: dict[str | None, list[str | None]] = {None: [None]}
        self._rows: set[DedupKey] = set()
        self._days: dict[
            tuple[MetricType, datetime.date],
            list[tuple[datetime.datetime, datetime.datetime, str | None]],
        ] = {}
        for item in items:
            if isinstance(item, MeasurementChunk):
                start, end = minute_key(item.start_at), minute_key(item.end_at)
                self._days.setdefault((item.metric_type, start.date()), []).append(
                    (start, end, item.custom_metric)
                )
            else:
                self._rows.add(reading_key(item.metric_type, item.custom_metric, item.measured_at))

    def may_hold(self, sample: ImportedSample) -> bool:
        """Whether some of it is at this reading's minute, in a series that may be this one."""
        if not self._rows and not self._days:
            return False
        name = sample.custom_metric
        if name is not None and name not in self._names:
            self._names[name] = list(_custom_metric_tokens(self._cipher, name))
        names = self._names[name]
        at = minute_key(sample.measured_at)
        return any((sample.metric_type, stored, at) in self._rows for stored in names) or any(
            start <= at <= end and stored in names
            for start, end, stored in self._days.get((sample.metric_type, at.date()), ())
        )


async def existing_reading_keys(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher,
    start: datetime.datetime,
    end: datetime.datetime,
) -> tuple[set[DedupKey], UnreadableStored]:
    """THE dedup key set for an import: raw rows AND packed chunks.

    Goes through ``read_series`` — the shared reader that merges Measurement rows with
    exploded MeasurementChunk readings. A rows-only query is wrong once a family's
    history is compacted: the raw rows are gone, so re-importing the same export DOUBLES
    the data. Per-reading timestamps live INSIDE the chunk ciphertext, so there is no
    Tier-0 shortcut — an already-open cipher is required and is injected, the same way
    the trigger engine and the physician report inject theirs, so the whole import still
    costs ONE ``open_family_cipher`` / one ``key_unwrap`` audit row.

    Key: (metric_type, custom_metric, minute_key(measured_at)) — unchanged. Within what
    ``read_series`` returns, the set is COMPLETE: the read budget caps the read at 100,000 existing
    candidates across the file's whole window and refuses above it
    (``ImportDedupWindowTooLarge``) — it never deduplicates from a prefix, so a re-import
    cannot double readings that a truncated read left out.

    Stored data that can't be read comes back beside the keys. A file reading it may hold is left
    out (``plan_import``): a file can be imported again, and it writes under a source of its own,
    so it would double the stored reading if that ever became readable.
    """
    unreadable: list[MeasurementChunk | Measurement | ChunkReading] = []
    try:
        series = await read_series(
            session,
            family_id=family_id,
            cipher=cipher,
            member_id=member_id,
            start=start,
            end=inclusive_instant_successor(end) if end is not None else None,
            unreadable=unreadable,
        )
    except MeasurementReadTooLarge as exc:
        raise ImportDedupWindowTooLarge() from exc
    if series.exploded_truncated:
        raise ImportDedupWindowTooLarge()
    return (
        {reading_key(m.metric_type, m.custom_metric, m.measured_at) for m, _ in series.items},
        UnreadableStored(cipher, unreadable),
    )


# How long a staged preview survives before the cron reaps it. `expires_at` is stamped at
# preview time as `now + PENDING_RUN_TTL`; commit returns 410 past it. There is deliberately
# NO discard endpoint — abandonment IS the discard, so this TTL plus
# the daily retention sweep is the only thing that cleans up a superseded staging row.
PENDING_RUN_TTL = datetime.timedelta(hours=24)

# The uniqueness key for a file-import provenance source: ONE per (member, format).
FILE_IMPORT_EXTERNAL_ID = "file_import:{format}"

# Acronyms that `metric.value.replace("_", " ").capitalize()` would mangle into "Bmi"/"Hrv".
_LABEL_OVERRIDES: dict[MetricType, str] = {
    MetricType.bmi: "BMI",
    MetricType.hrv: "HRV",
    MetricType.hrv_sdnn: "HRV (SDNN)",
    MetricType.vo2max: "VO2 max",
}


def _series_label(metric: MetricType, custom: str | None) -> str:
    if custom:
        return custom.replace("_", " ").strip().capitalize()
    return _LABEL_OVERRIDES.get(metric) or metric.value.replace("_", " ").capitalize()


@dataclass(frozen=True)
class ImportPlan:
    """The outcome of dedup -> reject -> normalise -> cap, in that order.

    ``rows`` deliberately EXCLUDES the truncated tail: it is what this run considered, and
    it satisfies `rows == len(staged) + duplicates + len(rejected)`. The "In file"
    figure is `rows + truncated + skipped`, and the server sends every addend so no client
    has to derive one.
    """

    staged: list[ImportedSample]
    duplicates: int
    truncated: int
    rejected: list[ImportRejection]
    normalised_units: dict[str, str]
    span_start: datetime.datetime | None
    span_end: datetime.datetime | None
    # Of ``rejected``: left out because stored data that can't be read may hold them.
    unreadable: int = 0

    @property
    def rows(self) -> int:
        return len(self.staged) + self.duplicates + len(self.rejected)


def normalise_and_validate_sample(sample: ImportedSample) -> ImportedSample | ImportRejection:
    """Canonicalise one imported reading and reject physiologically impossible values.

    This is the shared value/unit boundary for file and server-pull ingestion. Identity
    policy deliberately stays with each caller: file imports deduplicate by minute before
    invoking this helper, while Polar uses exact source-scoped instants.
    """
    try:
        measurement_storage_unit(sample.metric_type, sample.unit)
        unit = measurement_ingest_unit(sample.metric_type, sample.unit)
        prepare_measurement_value(sample.metric_type, sample.value, sample.value2, unit)
    except MeasurementRefusal as exc:
        secondary = exc.detail["field"] == "value2"
        value = sample.value2 if secondary else sample.value
        return ImportRejection(
            metric=sample.custom_metric or sample.metric_type.value,
            value=value if value is not None and math.isfinite(value) else None,
            unit=sample.unit,
            measured_at=sample.measured_at,
            reason=(
                "unsupported unit for this metric"
                if exc.detail["field"] == "unit"
                else "second value outside the plausible range for this metric"
                if secondary
                else "outside the plausible range for this metric"
            ),
        )
    return sample


def plan_import(
    samples: list[ImportedSample],
    *,
    existing: set[DedupKey],
    max_rows: int,
    unreadable: UnreadableStored | None = None,
) -> ImportPlan:
    """Dedup, validate provider lookup units while keeping originals, THEN cap.

    The cap goes LAST on purpose (design B2). The legacy endpoint capped first, so a
    re-import re-read the same first 10,000 rows forever and "import again to continue"
    never advanced. ``existing`` is copied, not mutated, and grows as we go so a file that
    repeats a reading against ITSELF counts as a duplicate too.
    """
    seen = set(existing)
    kept: list[ImportedSample] = []
    rejected: list[ImportRejection] = []
    normalised: dict[str, str] = {}
    duplicates = 0
    in_doubt = 0
    considered_at: list[datetime.datetime] = []

    for s in samples:
        key = reading_key(s.metric_type, s.custom_metric, s.measured_at)
        if key in seen:
            duplicates += 1
            considered_at.append(s.measured_at)
            continue
        if unreadable is not None and unreadable.may_hold(s):
            in_doubt += 1
            rejected.append(
                ImportRejection(
                    metric=s.custom_metric or s.metric_type.value,
                    value=s.value if math.isfinite(s.value) else None,
                    unit=s.unit,
                    measured_at=s.measured_at,
                    reason="a stored reading from this time can't be read",
                )
            )
            considered_at.append(s.measured_at)
            continue
        checked = normalise_and_validate_sample(s)
        lookup = measurement_ingest_unit(s.metric_type, s.unit)
        if s.unit and lookup and lookup != s.unit:
            normalised[s.unit] = lookup
        if isinstance(checked, ImportRejection):
            rejected.append(checked)
            considered_at.append(s.measured_at)
            continue
        seen.add(key)
        kept.append(checked)

    truncated = max(0, len(kept) - max_rows)
    staged = kept[:max_rows]
    stamps = considered_at + [s.measured_at for s in staged]
    return ImportPlan(
        staged=staged,
        duplicates=duplicates,
        truncated=truncated,
        rejected=rejected,
        normalised_units=normalised,
        span_start=min(stamps) if stamps else None,
        span_end=max(stamps) if stamps else None,
        unreadable=in_doubt,
    )


def series_summaries(staged: list[ImportedSample]) -> list[ImportSeriesSummary]:
    """Per-(metric, custom) ranges over the readings that WOULD be written.

    Computed from the decrypted staged payload and never persisted as a Tier-0 column —
    the "no value aggregates on a Tier-0 row" rule stated on MeasurementChunk applies to
    ImportRun for exactly the same reason.
    """
    groups: dict[tuple[MetricType, str | None], list[ImportedSample]] = {}
    for s in staged:
        groups.setdefault((s.metric_type, s.custom_metric), []).append(s)
    out = []
    for (metric, custom), items in groups.items():
        projected = [
            prepare_measurement_value(
                metric, s.value, s.value2, measurement_ingest_unit(metric, s.unit)
            )
            for s in items
        ]
        values = [
            p.canonical_value if p.canonical_value is not None else p.entered_value
            for p in projected
        ]
        secondary = [p.canonical_value2 for p in projected if p.canonical_value2 is not None]
        bp = metric == MetricType.blood_pressure
        out.append(
            ImportSeriesSummary(
                metric_type=metric,
                custom_metric=custom,
                label=_series_label(metric, custom),
                unit=projected[0].canonical_unit or next((s.unit for s in items if s.unit), None),
                count=len(items),
                min_value=min(values),
                max_value=max(values),
                min_value2=min(secondary) if bp and secondary else None,
                max_value2=max(secondary) if bp and secondary else None,
                value2_count=len(secondary) if bp else None,
                first_at=min(s.measured_at for s in items),
                last_at=max(s.measured_at for s in items),
            )
        )
    out.sort(key=lambda s: (-s.count, s.label))
    return out


# --- the encrypted staged payload ----------------------------------------------
# Short keys: a 10,000-reading payload is written and read back once, so the JSON is a
# transport format, not a schema anyone queries.


def _encode_samples(samples: list[ImportedSample]) -> bytes:
    return json.dumps(
        [
            {
                "m": s.metric_type.value,
                "v": s.value,
                "v2": s.value2,
                "u": s.unit,
                "t": s.measured_at.isoformat(),
                "c": s.custom_metric,
                "n": s.notes,
            }
            for s in samples
        ]
    ).encode()


def _decode_samples(blob: bytes) -> list[ImportedSample]:
    if not blob:
        return []
    return [
        ImportedSample(
            metric_type=MetricType(r["m"]),
            value=r["v"],
            value2=r["v2"],
            unit=r["u"],
            measured_at=datetime.datetime.fromisoformat(r["t"]),
            custom_metric=r["c"],
            notes=r["n"],
        )
        for r in json.loads(blob.decode())
    ]


@dataclass(frozen=True)
class ImportMessages:
    warnings: list[str]
    errors: list[str]
    rejected: list[ImportRejection]
    issues: list[ImportIssue]


def _public_issue(issue: ParsedImportIssue) -> ImportIssue:
    return ImportIssue(**asdict(issue), message=format_import_issue(issue))


def safe_import_messages(
    messages: list[str], issues: list[ParsedImportIssue] | None
) -> ImportMessages:
    """Partition fixed operational notices before replacing legacy diagnostics."""
    warnings: list[str] = []
    diagnostics = False
    for message in messages:
        warning = safe_import_warning(message)
        if warning is not None:
            if warning not in warnings:
                warnings.append(warning)
        elif message:
            diagnostics = True
    parsed = (
        issues[:MAX_IMPORT_ISSUES]
        if issues is not None
        else ([make_import_issue(code="unreadable_file")] if diagnostics else [])
    )
    public = [_public_issue(issue) for issue in parsed]
    return ImportMessages(warnings, [issue.message for issue in public], [], public)


def _encode_messages(
    warnings: list[str],
    errors: list[str],
    rejected: list[ImportRejection],
    issues: list[ImportIssue] | None = None,
) -> bytes:
    """Versioned Tier-1 diagnostics under the existing import-run AAD.

    History remains Tier-0; this compatibility codec adds no diagnostic read endpoint.
    """
    payload = {
        "version": 2,
        "warnings": warnings,
        "errors": errors,
        "rejected": [r.model_dump(mode="json") for r in rejected],
        "issues": [i.model_dump() for i in issues[:MAX_IMPORT_ISSUES]]
        if issues is not None
        else None,
    }
    safe = _decode_messages(json.dumps(payload).encode())
    return json.dumps(
        {
            "version": 2,
            "warnings": safe.warnings,
            "errors": safe.errors,
            "rejected": [r.model_dump(mode="json") for r in safe.rejected],
            "issues": [i.model_dump() for i in safe.issues],
        }
    ).encode()


def _decode_messages(blob: bytes) -> ImportMessages:
    fallback = _public_issue(make_import_issue(code="unreadable_file"))
    try:
        payload = json.loads(blob)
    except (ValueError, UnicodeError):
        return ImportMessages([], [fallback.message], [], [fallback])
    if type(payload) is not dict:
        return ImportMessages([], [fallback.message], [], [fallback])
    invalid = "version" in payload and (
        type(payload["version"]) is not int or payload["version"] != 2
    )
    messages: list[str] = []
    for key in ("warnings", "errors"):
        values = payload.get(key, [])
        if type(values) is not list:
            invalid = True
        else:
            invalid |= any(type(v) is not str for v in values)
            messages.extend(v for v in values if type(v) is str)
    parsed: list[ParsedImportIssue] | None = None
    structured = payload.get("issues")
    if payload.get("version") != 2 and structured is not None and structured != []:
        invalid = True
    if payload.get("version") == 2 and structured is not None:
        if type(structured) is not list or len(structured) > MAX_IMPORT_ISSUES:
            invalid = True
        else:
            parsed = []
            for item in structured:
                if (
                    type(item) is not dict
                    or set(item) != {"row", "column", "code", "value", "message"}
                    or type(item["message"]) is not str
                    or len(item["message"]) > 240
                ):
                    invalid = True
                    break
                fields = {k: v for k, v in item.items() if k != "message"}
                if not valid_import_issue_fields(fields):
                    invalid = True
                    break
                parsed.append(
                    ParsedImportIssue(
                        fields["row"],
                        fields["column"],
                        cast(ImportIssueCode, fields["code"]),
                        fields["value"],
                    )
                )
    rejected: list[ImportRejection] = []
    try:
        if type(payload.get("rejected", [])) is not list:
            raise ValueError
        rejected = [ImportRejection.model_validate(r) for r in payload.get("rejected", [])]
    except (ValidationError, ValueError):
        invalid = True
    safe = safe_import_messages(messages, parsed)
    if invalid:
        return ImportMessages(safe.warnings, [fallback.message], [], [fallback])
    return ImportMessages(safe.warnings, safe.errors, rejected, safe.issues)


async def get_or_create_file_import_source(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    format: str,
) -> HealthDataSource:
    """THE one way a file import acquires provenance. Called from commit only.

    One source per (member, format) — NOT one per file, or the provenance inventory becomes
    a second, worse import history. Fixing provenance HERE, at the data layer, populates
    "Where your readings come from" on web, Android AND iOS with zero client change (the
    mobile clients never send a source_id), and it sets up the "Never synced" badge on a
    file import to be retired once its ``last_synced_at``/``reading_count`` get bumped —
    that bump is ``app.api.measurement._bump_source``, called by the commit ENDPOINT
    not by this function.

    Race note, matching the archive-import precedent: two concurrent commits can both miss
    and both insert. Tolerate it — a duplicate source row is cosmetic, and a unique
    constraint on (family_id, member_id, kind, external_id) is deliberately NOT added
    because HealthDataSource carries no such constraint today and adding one would need a
    backfill of existing rows.
    """
    external_id = FILE_IMPORT_EXTERNAL_ID.format(format=format)
    existing = (
        (
            await session.execute(
                select(HealthDataSource).where(
                    HealthDataSource.family_id == family_id,
                    HealthDataSource.member_id == member_id,
                    HealthDataSource.kind == SourceKind.file_import,
                    HealthDataSource.external_id == external_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return existing
    src = HealthDataSource(
        family_id=family_id,
        member_id=member_id,
        kind=SourceKind.file_import,
        label=f"{FORMAT_LABELS.get(format, format)} · file import",
        external_id=external_id,
        reading_count=0,
    )
    session.add(src)
    await session.flush()
    return src


async def stage_import(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher,
    requested_by: uuid.UUID | None,
    format: str,
    # The FROZEN type, not `str`. This is the one seam the contract types; `detect_format`
    # already returns this Literal on FormatGuess.detection, so it passes straight through
    # to the ImportPreviewOut construction below with no cast needed.
    detection: Literal["certain", "ask", "unknown"],
    filename: str,
    samples: list[ImportedSample],
    parse_errors: list[str],
    limits: ImportLimits,
    now: datetime.datetime,
    parse_limit_reached: bool = False,
    parse_issues: list[ParsedImportIssue] | None = None,
) -> ImportPreviewOut:
    """Stage a dry run: nothing is written to `measurements`, only to `import_runs`.

    Takes an ALREADY-OPEN cipher and uses it for both halves of the work — the dedup read
    over packed + raw history, and the encryption of the staged payload. That is what keeps
    a preview at ONE ``open_family_cipher`` / one ``key_unwrap`` audit row, which is the
    answer to the boundary-budget risk.
    """
    from app.security.boundary import validate_family_cipher

    validate_family_cipher(session, family_id, cipher)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    existing: set[DedupKey] = set()
    unreadable: UnreadableStored | None = None
    if samples:
        existing, unreadable = await existing_reading_keys(
            session,
            family_id=family_id,
            member_id=member_id,
            cipher=cipher,
            start=min(s.measured_at for s in samples),
            end=max(s.measured_at for s in samples),
        )
    plan = plan_import(
        samples, existing=existing, max_rows=limits.max_import_rows, unreadable=unreadable
    )

    messages = safe_import_messages(parse_errors, parse_issues)
    row_errors, warnings = messages.errors, messages.warnings
    if plan.truncated:
        warnings.insert(
            0,
            f"only the first {limits.max_import_rows} new readings will be imported "
            f"({plan.truncated} more are ready for a second import)",
        )
    if plan.duplicates:
        warnings.append(f"{plan.duplicates} reading(s) are already in this person's history")
    if plan.unreadable:
        warnings.append(unreadable_warning(plan.unreadable))
    if len(plan.rejected) > plan.unreadable:
        warnings.append(f"refused {len(plan.rejected) - plan.unreadable} implausible reading(s)")

    if parse_limit_reached:
        from app.services.parser_limits import STOP_WARNING, TAIL_WARNING

        warnings = [
            STOP_WARNING,
            TAIL_WARNING,
            *[w for w in warnings if w not in (STOP_WARNING, TAIL_WARNING)],
        ]

    run = ImportRun(
        id=uuid.uuid4(),  # pre-assigned so aad_context() works with no flush
        family_id=family_id,
        member_id=member_id,
        format=format,
        filename=filename,
        status="pending",
        rows=plan.rows,
        created=0,
        duplicates=plan.duplicates,
        skipped=count_failed_rows(parse_errors),
        truncated=plan.truncated,
        rejected_count=len(plan.rejected),
        requested_by=requested_by,
        expires_at=now + PENDING_RUN_TTL,
        staged_ciphertext=b"",
        errors_ciphertext=b"",
    )
    run.staged_ciphertext = cipher.encrypt(
        _encode_samples(plan.staged), context=run.aad_context("staged_ciphertext")
    )
    run.errors_ciphertext = cipher.encrypt(
        _encode_messages(warnings, row_errors, plan.rejected, messages.issues),
        context=run.aad_context("errors_ciphertext"),
    )
    session.add(run)
    await session.flush()

    return ImportPreviewOut(
        run_id=run.id,
        member_id=member_id,
        format=format,
        detection=detection,
        filename=filename,
        rows=plan.rows,
        staged=len(plan.staged),
        duplicates=plan.duplicates,
        skipped=run.skipped,
        truncated=plan.truncated,
        # UNCAPPED, deliberately. FROZEN R1 states `rows == staged + duplicates +
        # len(rejected)` unconditionally and the frozen ImportPreviewOut carries no cap, so
        # truncating here breaks the invariant ON THE WIRE — and with it the "In file"
        # figure (rows + truncated + skipped) — for exactly the files with the most
        # implausible readings, i.e. the users who most need the number to be right.
        # `errors` is capped because it is a message list; `rejected` is a COUNTED set.
        rejected=plan.rejected,
        normalised_units=plan.normalised_units,
        span_start=plan.span_start,
        span_end=plan.span_end,
        series=series_summaries(plan.staged),
        warnings=warnings,
        errors=row_errors[:25],
        issues=messages.issues,
        limits=limits,
        expires_at=run.expires_at,
    )


@dataclass(frozen=True)
class CommitResult:
    run: ImportRun
    created: int
    duplicates: int  # the run's FINAL figure: staged-time plus anything that landed since
    mirrored: int
    source_id: uuid.UUID


async def commit_import(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    run_id: uuid.UUID,
    principal: Principal,
    acting_user_id: uuid.UUID,
    now: datetime.datetime,
) -> CommitResult:
    """Own the complete family pre-lock and the run lock; callers pass only IDs."""
    if principal.actor_type != ActorType.user or principal.actor_id != str(acting_user_id):
        raise HTTPException(404, "import run not found")
    with session.no_autoflush:
        identity = (
            await session.execute(
                select(ImportRun.family_id, ImportRun.member_id).where(
                    ImportRun.id == run_id, ImportRun.family_id == family_id
                )
            )
        ).one_or_none()
    if identity is None:
        raise HTTPException(404, "import run not found")
    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=acting_user_id
    )
    await require_profile_source_write(session, family_id=family_id, acting_user_id=acting_user_id)
    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    await require_target_policy(
        session,
        PolicyActor(acting_user_id),
        family_id,
        "integration_file_import",
        PolicyAction("execute", "integration"),
    )
    run = await session.scalar(
        select(ImportRun)
        .where(ImportRun.id == run_id, ImportRun.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or run.member_id != identity.member_id:
        raise HTTPException(409, "import run changed")
    if run.status != "pending":
        raise HTTPException(409, f"import run already {run.status}")
    expires = run.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=datetime.UTC)
    if expires <= now:
        raise HTTPException(410, "import run expired")
    if not await subject_live(session, family_id=family_id, member_id=run.member_id):
        raise HTTPException(404, "person not found")
    member = await session.scalar(
        select(FamilyMember)
        .where(FamilyMember.id == run.member_id, FamilyMember.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    async with open_family_cipher(
        session, family_id, principal, reason="commit a file import"
    ) as cipher:
        return await _commit_locked_import(
            session,
            run=run,
            family_id=family_id,
            member=member,
            cipher=cipher,
            principal=principal,
            acting_user_id=acting_user_id,
            now=now,
        )


async def _commit_locked_import(
    session: AsyncSession,
    *,
    run: ImportRun,
    family_id: uuid.UUID,
    member: FamilyMember,
    cipher: FamilyCipher,
    principal: Principal,
    acting_user_id: uuid.UUID,
    now: datetime.datetime,
) -> CommitResult:
    from app.security.boundary import validate_family_cipher

    validate_family_cipher(session, family_id, cipher)
    await lock_measurement_families(
        session,
        family_id=family_id,
        user_id=member.user_id if member.user_id == acting_user_id else None,
    )
    await session.refresh(run, ["staged_ciphertext"])
    samples = _decode_samples(
        cipher.decrypt(run.staged_ciphertext, context=run.aad_context("staged_ciphertext"))
    )

    existing: set[DedupKey] = set()
    unreadable: UnreadableStored | None = None
    if samples:
        existing, unreadable = await existing_reading_keys(
            session,
            family_id=family_id,
            member_id=run.member_id,
            cipher=cipher,
            start=min(s.measured_at for s in samples),
            end=max(s.measured_at for s in samples),
        )

    source = await get_or_create_file_import_source(
        session, family_id=family_id, member_id=run.member_id, format=run.format
    )
    drafts: list[MeasurementDraft] = []
    late_duplicates = late_unreadable = 0
    for s in samples:
        key = reading_key(s.metric_type, s.custom_metric, s.measured_at)
        if key in existing:
            late_duplicates += 1
            continue
        if unreadable is not None and unreadable.may_hold(s):
            late_unreadable += 1
            continue
        existing.add(key)
        drafts.append(
            MeasurementDraft(
                member_id=run.member_id,
                metric_type=s.metric_type,
                unit=s.unit,
                measured_at=s.measured_at,
                reading=MeasurementValue(value=s.value, value2=s.value2, notes=s.notes),
                source=ObservationSource.health_app,
                source_id=source.id,
                custom_metric=s.custom_metric,
            )
        )

    rows = await create_measurements_bulk(
        session,
        family_id=family_id,
        drafts=drafts,
        write_mode="ingest",
        principal=principal,
        reason="commit a file import",
        cipher=cipher,  # reuse THIS boundary: one unwrap for decrypt + dedup + write
    )
    mirrored = await mirror_measurements_bulk(
        session,
        primaries=[(m, member, d.reading) for m, d in zip(rows, drafts, strict=True)],
        principal=principal,
        acting_user_id=acting_user_id,
        feature="integration_file_import",
    )

    run.created = len(rows)
    run.duplicates += late_duplicates
    run.rejected_count += late_unreadable
    run.source_id = source.id
    run.status = "completed"
    run.completed_at = now
    run.staged_ciphertext = b""
    return CommitResult(
        run=run,
        created=len(rows),
        duplicates=run.duplicates,
        mirrored=mirrored,
        source_id=source.id,
    )


async def mark_import_run_failed(
    session: AsyncSession, run_id: uuid.UUID, *, family_id: uuid.UUID
) -> None:
    """Flip a run to `failed` in its own transaction, after the commit attempt rolled back.

    A run left `pending` after a write error would keep offering a Commit button that can
    never succeed; `failed` is visible in history and tells the user to re-upload. Only a
    run of ``family_id`` (the path's family) is ever touched.
    """
    run = await session.get(ImportRun, run_id)
    if run is None or run.family_id != family_id or run.status != "pending":
        return
    run.status = "failed"
    run.completed_at = datetime.datetime.now(tz=datetime.UTC)
    run.staged_ciphertext = b""
    await session.commit()
