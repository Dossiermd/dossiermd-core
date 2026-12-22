"""The patient connector's read tools: thin wrappers over the reads the apps already make.

Every tool is scope ``read`` and, before any lookup:

- checks ``public_api`` (``read``, ``token``) and its own domain flag for the token's ONE family,
  answering ``{"present": false, "reason": "feature_off"}`` when either is off;
- resolves ``member_id`` through ``members.get_member`` in that family, answering
  ``unknown_person`` for a person outside it (IDOR) or pending erasure.

Private rows (``exclude_from_processing``, "Keep private") are filtered in SQL before any
limit, count or decryption, through the same private-filtered service reads the public API
uses. Decryption happens only inside those service functions. Every user-authored string
(names, titles, notes, document names) reaches the model only inside a fence.

Not registered, whatever the scope: cycle and reproductive data, journal text, genetics,
insurance, intake, inbox and support. A handler flushes and never commits.
"""

from __future__ import annotations

import asyncio
import datetime
import enum
import math
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from app.api import documents as documents_api
from app.api import measurement as measurement_api
from app.api import schedule as schedule_api
from app.audit.log import record_audit
from app.deps import CurrentUser
from app.localization import is_valid_timezone
from app.mcp import shape
from app.mcp.registry import Tool, ToolContext, ToolRefused, ToolResult
from app.models.audit import AuditAction
from app.models.document import Document, ScanStatus
from app.models.erasure import ErasureRequest
from app.models.exercise import WorkoutSession
from app.models.family import FamilyMember
from app.models.lab import LabPanel
from app.models.measurement import GRAIN_DAY, Measurement, MeasurementChunk, MetricType
from app.models.record import MedicalRecord, RecordType
from app.models.schedule import CalendarEvent, EventType
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement
from app.models.user import User
from app.schemas import DocumentOut, EventOut, RecordOut, SupplementOut
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.security.kms import KMSBusy
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_member_names_with_cipher, is_blinded
from app.services.dose_schedule import describe_schedule
from app.services.erasure.guard import pending_erasure_predicate
from app.services.exercise import list_workout_sessions
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.hubs.grain import grain_for_span
from app.services.lab import (
    analyte_series_page,
    list_panels_page,
    resolve_flag,
    result_out,
    stored_ref_source,
)
from app.services.mcp_connector.tokens import public_origin
from app.services.measurement import (
    MeasurementDataUnreadable,
    MeasurementReadTooLarge,
    _chunks_available,
    list_measurements,
    read_series,
)
from app.services.measurement_summary import (
    MeasurementSummaryTooLarge,
    summarise_series,
    summary_for_egress,
)
from app.services.measurement_window import MeasurementWindow
from app.services.members import get_member
from app.services.private_egress import source_predicate
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT
from app.services.records import decrypt_concept, decrypt_details, record_out
from app.services.report_share import _session_duration_seconds
from app.services.sleep import eligible_asleep_minutes, list_sleep_entries
from app.services.supplement import account_day, list_supplements

SERIES_MAX_POINTS = 500
RECORDS_MAX = 200
EVENTS_MAX = 200
DOCUMENTS_MAX = 200
CUSTOM_PREFIX = "custom:"
# Reminder kinds that would disclose an area that is off in v1 (cycle, journal, questionnaires).
HIDDEN_EVENT_TYPES = frozenset({EventType.cycle, EventType.journal, EventType.assessment})
# Reminders that name a regimen item: shown only while both regimen flags allow it.
REGIMEN_EVENT_TYPES = frozenset({EventType.supplement, EventType.medication})
# Treatment-cycle days: shown only while the ``treatments`` flag allows them.
TREATMENT_EVENT_TYPES = frozenset({EventType.treatment})
REGIMEN_FLAGS = ("supplements", "medications")
REGIMEN_KINDS = frozenset({"supplement", "medication"})

Run = Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]


# --- Context ---------------------------------------------------------------------------------


def family_id(ctx: ToolContext) -> uuid.UUID:
    value: uuid.UUID = ctx.extra["family_id"]
    return value


def user(ctx: ToolContext) -> User:
    value: User = ctx.extra["user"]
    return value


def principal(ctx: ToolContext) -> Principal:
    return Principal.user(str(user(ctx).id))


def current(ctx: ToolContext) -> CurrentUser:
    """The internal caller shape the session routes' functions take."""
    return CurrentUser(user=user(ctx), principal=principal(ctx))


def account_tz(ctx: ToolContext) -> str | None:
    tz = user(ctx).timezone
    return tz if tz and is_valid_timezone(tz) else None


def today(ctx: ToolContext) -> datetime.date:
    return account_day(user(ctx).timezone, ctx.now, ctx.now.date())


def closed(value: Any, vocabulary: type[enum.Enum] | frozenset[str]) -> str | None:
    """A Tier-0 string the model may read bare only when it belongs to a closed server
    vocabulary at the point of output; anything else is fenced as patient text."""
    if value is None:
        return None
    text = str(getattr(value, "value", value))
    known = (
        vocabulary
        if isinstance(vocabulary, frozenset)
        else frozenset(str(m.value) for m in vocabulary)
    )
    return text if text in known else shape.fence(text)


def link(path: str) -> str:
    """A deep link into an existing web route."""
    return public_origin() + path


async def allowed(ctx: ToolContext, *features: str) -> bool:
    """``public_api`` for a token read, then each domain flag, for the token's family."""
    actor = PolicyActor(user(ctx).id)
    try:
        await require_target_policy(
            ctx.session, actor, family_id(ctx), "public_api", PolicyAction("read", "token")
        )
        for feature in features:
            await require_target_policy(
                ctx.session, actor, family_id(ctx), feature, PolicyAction("read")
            )
    except HTTPException:
        return False
    return True


async def show_names(ctx: ToolContext, people: list[FamilyMember]) -> None:
    """Put each person's name back in memory: a self-keyed family keeps names only as
    ciphertext, and the column holds a blank."""
    if not any(m.display_name_ciphertext for m in people):
        return
    async with open_family_cipher(
        ctx.session, family_id(ctx), principal(ctx), reason="mcp people", for_write=False
    ) as cipher:
        for m in people:
            hydrate_member_names_with_cipher(cipher, m)


async def person(
    ctx: ToolContext, member_id: uuid.UUID, *, named: bool = True
) -> FamilyMember | None:
    """The addressed person of this family. A confirmed write passes ``named=False`` (see
    ``get_member``): its family locks come later and refuse a pending key audit row."""
    try:
        return await get_member(ctx.session, family_id(ctx), member_id, named=named)
    except HTTPException:
        return None


# --- Metrics ---------------------------------------------------------------------------------


def metric_key(metric_type: MetricType | str, custom: str | None) -> str:
    """The id a tool takes for a series. A custom series' name is the patient's own text, so it
    travels hex-encoded: an id never carries readable free text outside a fence."""
    value = metric_type.value if isinstance(metric_type, MetricType) else str(metric_type)
    if value == MetricType.other.value and custom:
        return CUSTOM_PREFIX + custom.encode().hex()
    return value


def parse_metric(key: str) -> tuple[MetricType, str | None] | None:
    if key.startswith(CUSTOM_PREFIX):
        try:
            name = bytes.fromhex(key.removeprefix(CUSTOM_PREFIX)).decode()
        except ValueError:
            return None
        # A blind index is never a series name: writing one would store it as the name.
        return (MetricType.other, name) if name and not is_blinded(name) else None
    try:
        metric = MetricType(key)
    except ValueError:
        return None
    return None if metric is MetricType.other else (metric, None)


def metric_label(metric_type: MetricType | str, custom: str | None) -> str | None:
    value = metric_type.value if isinstance(metric_type, MetricType) else str(metric_type)
    if value == MetricType.other.value and custom:
        return shape.fence(custom)
    if value not in {m.value for m in MetricType}:
        return shape.fence(value)
    return value.replace("_", " ").capitalize()


def metric_link(member_id: uuid.UUID, key: str) -> str:
    query = "" if key.startswith(CUSTOM_PREFIX) else f"?metric={key}"
    return link(f"/measurements/{member_id}{query}")


async def metric_series(ctx: ToolContext, member_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """Every series a person (or the family) holds, from Tier-0 columns only: rows plus packed
    chunks, so compacted history still counts."""
    fid = family_id(ctx)
    found: dict[tuple[uuid.UUID, str, str | None], dict[str, Any]] = {}

    def merge(member: uuid.UUID, metric: Any, custom: str | None, n: int, latest: Any) -> None:
        key = (member, str(getattr(metric, "value", metric)), custom)
        entry = found.setdefault(key, {"count": 0, "latest": None})
        entry["count"] += int(n or 0)
        if latest is not None and (entry["latest"] is None or latest > entry["latest"]):
            entry["latest"] = latest

    rows = select(
        Measurement.member_id,
        Measurement.metric_type,
        Measurement.custom_metric,
        func.count(),
        func.max(Measurement.measured_at),
    ).where(
        Measurement.family_id == fid,
        # Never a person pending erasure (the rule every other egress read applies).
        ~pending_erasure_predicate(family_id=fid, member_id=Measurement.member_id),
    )
    if member_id is not None:
        rows = rows.where(Measurement.member_id == member_id)
    for row in await ctx.session.execute(
        rows.group_by(Measurement.member_id, Measurement.metric_type, Measurement.custom_metric)
    ):
        merge(*row)
    if await _chunks_available(ctx.session):
        chunks = select(
            MeasurementChunk.member_id,
            MeasurementChunk.metric_type,
            MeasurementChunk.custom_metric,
            func.sum(MeasurementChunk.count),
            func.max(MeasurementChunk.end_at),
        ).where(
            MeasurementChunk.family_id == fid,
            ~pending_erasure_predicate(family_id=fid, member_id=MeasurementChunk.member_id),
        )
        if member_id is not None:
            chunks = chunks.where(MeasurementChunk.member_id == member_id)
        for row in await ctx.session.execute(
            chunks.group_by(
                MeasurementChunk.member_id,
                MeasurementChunk.metric_type,
                MeasurementChunk.custom_metric,
            )
        ):
            merge(*row)
    names = await _custom_series_names(ctx, {(m, c) for m, _, c in found if is_blinded(c)})
    merged: dict[tuple[uuid.UUID, str, str | None], dict[str, Any]] = {}
    for (member, metric, custom), entry in found.items():
        if is_blinded(custom):
            custom = names.get((member, custom))
            if custom is None:
                continue  # a name this grant cannot read is never shown as a blind index
        into = merged.setdefault((member, metric, custom), {"count": 0, "latest": None})
        into["count"] += entry["count"]
        if entry["latest"] is not None and (
            into["latest"] is None or entry["latest"] > into["latest"]
        ):
            into["latest"] = entry["latest"]
    out = []
    for (member, metric, custom), entry in sorted(merged.items(), key=lambda kv: str(kv[0])):
        key = metric_key(metric, custom)
        out.append(
            {
                "member_id": member,
                "metric": key,
                "label": metric_label(metric, custom),
                "count": entry["count"],
                "latest_at": entry["latest"],
            }
        )
    return out


async def _custom_series_names(
    ctx: ToolContext, blinded: set[tuple[uuid.UUID, str | None]]
) -> dict[tuple[uuid.UUID, str | None], str]:
    """A self-keyed family stores custom series names as blind indexes: each one's name comes
    from its newest reading, decrypted through the shared series reader."""
    if not blinded:
        return {}
    out: dict[tuple[uuid.UUID, str | None], str] = {}
    async with open_family_cipher(
        ctx.session, family_id(ctx), principal(ctx), reason="mcp series names", for_write=False
    ) as cipher:
        for member, token in sorted(blinded, key=str):
            try:
                result = await read_series(
                    ctx.session,
                    family_id=family_id(ctx),
                    cipher=cipher,
                    member_id=member,
                    metric_type=MetricType.other,
                    custom_metric=token,
                    limit=1,
                )
            except PrivateSlotUnavailableError:
                continue
            for row, _reading in result.items:
                name = getattr(row, "_raw_custom_metric", None) or row.custom_metric
                if name and not is_blinded(name):
                    out[(member, token)] = name
    return out


# --- Tool plumbing ---------------------------------------------------------------------------


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(Args):
    pass


class PersonArgs(Args):
    member_id: uuid.UUID


def _refusal_code(exc: HTTPException) -> str:
    detail = exc.detail
    code = detail.get("code") if isinstance(detail, dict) else None
    return code if isinstance(code, str) and code.isidentifier() else "refused"


def parse_arguments[A: BaseModel](arguments: type[A], raw: dict[str, Any]) -> A:
    """A tool's arguments, or ``invalid_arguments`` naming the schema's own fields only: a
    client's unknown key never comes back."""
    try:
        return arguments.model_validate(raw)
    except ValidationError as exc:
        fields = sorted(
            {
                str(err["loc"][0])
                if err["loc"] and err["loc"][0] in arguments.model_fields
                else "unexpected"
                for err in exc.errors()
            }
        )
        raise ToolRefused("invalid_arguments", {"fields": fields}) from None


def tool(
    name: str,
    title: str,
    description: str,
    arguments: type[BaseModel],
    run: Run,
    *,
    features: tuple[str, ...] = (),
) -> Tool:
    """A scope-``read`` tool: arguments validated, policy checked, then the person."""

    async def handler(ctx: ToolContext, raw: dict[str, Any]) -> ToolResult:
        parsed = parse_arguments(arguments, raw)
        if not await allowed(ctx, *features):
            return ToolResult(shape.absent("feature_off"))
        member_id = getattr(parsed, "member_id", None)
        if member_id is not None and await person(ctx, member_id) is None:
            return ToolResult(shape.absent("unknown_person"))
        try:
            return ToolResult(await run(ctx, parsed))
        except (MeasurementReadTooLarge, MeasurementSummaryTooLarge):
            raise ToolRefused("window_too_large") from None
        except MeasurementDataUnreadable:
            raise ToolRefused("data_unreadable") from None
        except KMSBusy:
            raise ToolRefused("temporarily_unavailable") from None
        except HTTPException as exc:
            raise ToolRefused(_refusal_code(exc)) from None

    return Tool(
        name=name,
        title=title,
        description=description,
        input_schema=arguments.model_json_schema(),
        output_schema=None,
        read_only=True,
        scope="read",
        handler=handler,
    )


# --- People and what is recorded -------------------------------------------------------------


async def _list_people(ctx: ToolContext, _: NoArgs) -> dict[str, Any]:
    pending = (
        select(ErasureRequest.id)
        .where(
            ErasureRequest.scope == "person",
            ErasureRequest.target_member_id == FamilyMember.id,
            ErasureRequest.completed_at.is_(None),
        )
        .exists()
    )
    people = list(
        (
            await ctx.session.execute(
                select(FamilyMember)
                .where(
                    FamilyMember.family_id == family_id(ctx),
                    FamilyMember.erasure_requested_at.is_(None),
                    ~pending,
                )
                .order_by(FamilyMember.created_at, FamilyMember.id)
            )
        ).scalars()
    )
    await show_names(ctx, people)
    return {
        "people": [
            {
                "id": m.id,
                "name": shape.fence(m.display_name),
                "relationship": shape.fence(m.relationship_label),
                "you": m.user_id == user(ctx).id,
                "url": link(f"/people/{m.id}"),
            }
            for m in people
        ]
    }


def _domain(count: int, tool_name: str, **extra: Any) -> dict[str, Any]:
    if not count:
        return {**shape.absent("not_recorded"), "tool": tool_name}
    return {"present": True, "count": count, "tool": tool_name, **extra}


async def _count(ctx: ToolContext, stmt: Any) -> int:
    return int(await ctx.session.scalar(stmt) or 0)


async def data_overview(ctx: ToolContext, member_id: uuid.UUID) -> dict[str, Any]:
    """Per domain: whether this person holds data, roughly how much, and which tool reads it.
    Private rows are excluded in SQL, so they are never counted."""
    fid = family_id(ctx)

    def count_of(model: Any, kind: str, *where: Any, **predicate: Any) -> Any:
        return (
            select(func.count())
            .select_from(model)
            .where(
                model.member_id == member_id,
                source_predicate(kind, family_id=fid, **predicate),
                *where,
            )
        )

    async def domain(tool_name: str, features: tuple[str, ...], build: Any) -> dict[str, Any]:
        if not await allowed(ctx, *features):
            return {**shape.absent("feature_off"), "tool": tool_name}
        result: dict[str, Any] = await build()
        return result

    async def measurements() -> dict[str, Any]:
        series = [
            {k: v for k, v in s.items() if k != "member_id"}
            for s in await metric_series(ctx, member_id)
        ]
        return _domain(
            sum(s["count"] for s in series),
            "get_measurement_summary",
            series=series,
            also="get_measurement_series",
        )

    async def labs() -> dict[str, Any]:
        panels = await _count(ctx, count_of(LabPanel, "lab_panels"))
        return _domain(panels, "get_labs")

    async def records() -> dict[str, Any]:
        return _domain(await _count(ctx, count_of(MedicalRecord, "medical_records")), "get_records")

    async def medications() -> dict[str, Any]:
        active = count_of(Supplement, "supplements", Supplement.active.is_(True))
        return _domain(await _count(ctx, active), "get_medications")

    async def events() -> dict[str, Any]:
        visible = await event_conditions(ctx)
        return _domain(
            await _count(ctx, count_of(CalendarEvent, "calendar_events", *visible)), "get_events"
        )

    async def sleep() -> dict[str, Any]:
        return _domain(await _count(ctx, count_of(SleepEntry, "sleep_entries")), "get_sleep")

    async def exercise() -> dict[str, Any]:
        return _domain(
            await _count(ctx, count_of(WorkoutSession, "workout_sessions")), "get_exercise"
        )

    async def documents() -> dict[str, Any]:
        stmt = count_of(
            Document, "documents", Document.scan_status != ScanStatus.blocked, check_scan=False
        )
        return _domain(await _count(ctx, stmt), "list_documents")

    return {
        "member_id": member_id,
        "domains": {
            "measurements": await domain(
                "get_measurement_summary", ("measurements",), measurements
            ),
            "labs": await domain("get_labs", ("labs",), labs),
            "records": await domain("get_records", (), records),
            "medications": await domain("get_medications", REGIMEN_FLAGS, medications),
            "events": await domain("get_events", (), events),
            "sleep": await domain("get_sleep", ("sleep",), sleep),
            "exercise": await domain("get_exercise", ("exercise",), exercise),
            "documents": await domain("list_documents", ("documents",), documents),
        },
    }


async def _list_data(ctx: ToolContext, args: PersonArgs) -> dict[str, Any]:
    return await data_overview(ctx, args.member_id)


# --- Measurements ----------------------------------------------------------------------------

Days = Literal[7, 30, 90, 365]
# The summary's heavy breakdowns stay with the apps: the assistant gets the figures.
_SUMMARY_EXCLUDE: Any = {
    "metric_type": True,
    "custom_metric": True,
    "member_id": True,
    "policy_version": True,
    "generated_at": True,
    "histogram": True,
    "bands": True,
    "by_hour": True,
    "by_weekday": True,
    "profile": True,
    "prompts": True,
    "suggested_range": True,
    "suppressed": True,
    "consensus_distributions": True,
    "histogram_basis": True,
    "patterns_basis": True,
    "value2": {"histogram", "by_hour", "by_weekday"},
    "daily_totals": {"histogram"},
}


class MetricArgs(PersonArgs):
    metric: str = Field(
        min_length=1,
        max_length=200,
        description="A series id from list_data, e.g. 'weight' or 'blood_pressure'.",
    )
    days: Days = Field(default=30, description="Window in days: 7, 30, 90 or 365.")


def _metric(args: MetricArgs) -> tuple[MetricType, str | None]:
    parsed = parse_metric(args.metric)
    if parsed is None:
        raise ToolRefused("unknown_metric")
    return parsed


async def measurement_summary(
    ctx: ToolContext, member_id: uuid.UUID, metric: str, days: int
) -> dict[str, Any]:
    parsed = parse_metric(metric)
    if parsed is None:
        raise ToolRefused("unknown_metric")
    metric_type, custom = parsed
    tz = account_tz(ctx)
    window = MeasurementWindow(ctx.now - datetime.timedelta(days=days), None, tz or "UTC", not tz)
    rows = await summarise_series(
        ctx.session,
        family_id(ctx),
        member_id,
        metric_type,
        principal(ctx),
        window=window,
        generated_at=ctx.now,
        custom_metric=custom,
    )
    shaped = [
        fence_units(summary_for_egress(row).model_dump(mode="json", exclude=_SUMMARY_EXCLUDE))
        for row in rows
        if row.n
    ]
    if not shaped:
        return shape.absent("not_recorded")
    head: dict[str, Any] = {
        "present": True,
        "metric": metric,
        "label": metric_label(metric_type, custom),
        "window_days": days,
        "url": metric_link(member_id, metric),
    }
    # One series per stored unit; more than one only when the person logged several units.
    return {**head, **shaped[0]} if len(shaped) == 1 else {**head, "by_unit": shaped}


async def _summary(ctx: ToolContext, args: MetricArgs) -> dict[str, Any]:
    return await measurement_summary(ctx, args.member_id, args.metric, args.days)


def _compact(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if v is not None}


def fence_units(doc: Any) -> Any:
    """A unit is the patient's own text (a custom series takes any unit): fence every one."""
    if isinstance(doc, list):
        return [fence_units(item) for item in doc]
    if not isinstance(doc, dict):
        return doc
    return {
        k: shape.fence(v) if k == "unit" and isinstance(v, str) else fence_units(v)
        for k, v in doc.items()
    }


async def _series(ctx: ToolContext, args: MetricArgs) -> dict[str, Any]:
    metric_type, custom = _metric(args)
    fid, member_id = family_id(ctx), args.member_id
    head = {
        "metric": args.metric,
        "label": metric_label(metric_type, custom),
        "window_days": args.days,
        "url": metric_link(member_id, args.metric),
    }
    if grain_for_span(args.days) == "raw":
        # Readings through the shared reader (rows + compacted chunks), newest kept.
        rows = await list_measurements(
            ctx.session,
            fid,
            member_id,
            metric_type,
            principal(ctx),
            start=ctx.now - datetime.timedelta(days=args.days),
            limit=SERIES_MAX_POINTS + 1,
            custom_metric=custom,
        )
        if not rows:
            return shape.absent("not_recorded")
        shown = rows[-SERIES_MAX_POINTS:]
        points = [
            _compact(
                {
                    "at": m.measured_at,
                    "value": reading.value,
                    "value2": reading.value2,
                    "unit": shape.fence(m.unit),
                    "note": shape.fence(reading.notes),
                }
            )
            for m, reading in shown
        ]
        return {
            "present": True,
            **head,
            "grain": "raw",
            "points": points,
            "shown": len(points),
            "truncated": len(rows) > SERIES_MAX_POINTS,
        }
    # Wider windows: one exact bucket per day from the rollup cache, never reading statistics.
    daily = await measurement_api.get_measurements_daily(
        family_id=fid,
        member_id=member_id,
        metric_type=metric_type,
        custom_metric=custom,
        grain=GRAIN_DAY,
        # The account's own day, the basis of the raw window and the summary.
        start=today(ctx) - datetime.timedelta(days=args.days),
        end=None,
        limit=SERIES_MAX_POINTS,
        current=current(ctx),
        session=ctx.session,
    )
    if not daily.coverage.complete or daily.coverage.rebuilding:
        return shape.absent("rollups_unavailable")
    if not daily.days:
        return shape.absent("not_recorded")
    points = [
        _compact(
            {
                "day": d.day,
                "count": d.count,
                "mean": d.mean,
                "min": d.min,
                "max": d.max,
                "total": d.total,
                "unit": shape.fence(d.unit),
                "value2_mean": d.value2_mean,
                "value2_min": d.value2_min,
                "value2_max": d.value2_max,
            }
        )
        for d in daily.days
    ]
    return {
        "present": True,
        **head,
        "grain": "day",
        "points": points,
        "shown": len(points),
        "truncated": bool(daily.coverage.truncated),
    }


# --- Labs ------------------------------------------------------------------------------------


class LabArgs(PersonArgs):
    analyte: str | None = Field(
        default=None,
        min_length=1,
        max_length=60,
        pattern=r"^[a-z0-9_]+$",
        description="An analyte key (e.g. 'hba1c') for its history; omit for the latest of each.",
    )


async def labs_view(ctx: ToolContext, member_id: uuid.UUID, analyte: str | None) -> dict[str, Any]:
    fid = family_id(ctx)
    url = link(f"/labs/{member_id}")
    if analyte is not None:
        page = await analyte_series_page(
            ctx.session,
            fid,
            member_id,
            analyte,
            principal(ctx),
            limit=HISTORY_DEFAULT_LIMIT,
            cursor=None,
            exclude_private=True,
        )
        if not page.items:
            return shape.absent("not_recorded")
        return {
            "present": True,
            # The key may be a custom slug the patient chose: readable only inside a fence,
            # raw only inside the opaque id.
            "id": f"lab:{member_id}:{analyte}",
            "analyte": shape.fence(analyte),
            "results": [
                _compact(
                    {
                        "collected_on": r.collected_on,
                        "value": d.get("value"),
                        "value_text": shape.fence(d.get("value_text")),
                        "unit": shape.fence(d.get("unit")),
                        "ref_low": d.get("ref_low"),
                        "ref_high": d.get("ref_high"),
                        # Where the range came from (report / user / suggested): an assistant
                        # must never read our suggestion as the lab's printed range.
                        "ref_source": stored_ref_source(d),
                        "flag": resolve_flag(d, r.analyte).value,
                    }
                )
                for r, d in page.items
            ],
            "truncated": page.next_cursor is not None,
            "url": url,
        }
    panels = await list_panels_page(
        ctx.session,
        fid,
        member_id,
        principal(ctx),
        route="mcp-labs",
        limit=HISTORY_DEFAULT_LIMIT,
        cursor=None,
        exclude_private=True,
        # A read lease: a prompt reads measurements first, and a shared lock is never
        # upgraded to the writer's.
        for_write=False,
    )
    latest: dict[str, dict[str, Any]] = {}
    for panel, content, results in panels.items:  # newest panel first
        for result, payload in results:
            out = result_out(result, payload)
            latest.setdefault(
                out.analyte,
                _compact(
                    {
                        "id": f"lab:{member_id}:{out.analyte}",
                        "analyte": shape.fence(out.analyte),
                        "value": out.value,
                        "value_text": shape.fence(out.value_text),
                        "unit": shape.fence(out.unit),
                        "ref_low": out.ref_low,
                        "ref_high": out.ref_high,
                        "ref_text": shape.fence(out.ref_text),
                        "ref_source": out.ref_source,
                        "flag": out.flag.value,
                        "collected_on": panel.collected_on,
                        "panel": shape.fence(content.panel_name),
                        "notes": shape.fence(out.notes),
                    }
                ),
            )
    if not latest:
        return shape.absent("not_recorded")
    return {
        "present": True,
        "latest": [latest[key] for key in sorted(latest)],
        "panels_read": len(panels.items),
        "truncated": panels.next_cursor is not None,
        "url": url,
    }


async def _labs(ctx: ToolContext, args: LabArgs) -> dict[str, Any]:
    return await labs_view(ctx, args.member_id, args.analyte)


# --- Records ---------------------------------------------------------------------------------


def record_date_label(record: RecordOut) -> str:
    """The record-dates rules (``web/src/lib/records.ts`` recordDateLabel) with ISO days: a
    year never becomes January 1, and an undated record says so."""
    if record.date_precision == "year" and record.occurred_year:
        year = f"{record.occurred_year:04d}"
        return f"Around {year}" if record.occurred_on_approximate else year
    if record.date_precision == "day" and record.occurred_on:
        day = record.occurred_on.isoformat()
        return f"~{day}" if record.occurred_on_approximate else day
    return "Date unknown"


def record_view(record: RecordOut) -> dict[str, Any]:
    return _compact(
        {
            "id": record.id,
            "member_id": record.member_id,
            "record_type": record.record_type.value,
            "title": shape.fence(record.title),
            "notes": shape.fence(record.body),
            "date": record_date_label(record),
            "date_precision": record.date_precision,
            "occurred_on": record.occurred_on,
            "occurred_year": record.occurred_year,
            "ended_on": record.ended_on,
            "code_system": record.code_system.value if record.code_system else None,
            "code": shape.fence(record.code),
            "code_display": shape.fence(record.code_display),
            "is_hereditary": record.is_hereditary,
            "onset_age_years": record.onset_age_years,
            "onset_age_precision": record.onset_age_precision,
            "url": link(f"/history/{record.member_id}"),
        }
    )


async def read_records(
    ctx: ToolContext,
    *,
    member_id: uuid.UUID | None = None,
    record_type: RecordType | None = None,
    record_id: uuid.UUID | None = None,
    limit: int = RECORDS_MAX,
) -> list[RecordOut]:
    """The public API's records read (``app/api/v1/records.py``): private records are
    filtered in SQL, so one is never decrypted; newest first."""
    fid = family_id(ctx)
    stmt = select(MedicalRecord).where(
        MedicalRecord.family_id == fid,
        source_predicate("medical_records", family_id=fid),
    )
    if member_id is not None:
        stmt = stmt.where(MedicalRecord.member_id == member_id)
    if record_type is not None:
        stmt = stmt.where(MedicalRecord.record_type == record_type)
    if record_id is not None:
        stmt = stmt.where(MedicalRecord.id == record_id)
    stmt = stmt.order_by(
        MedicalRecord.occurred_on.desc().nulls_last(), MedicalRecord.created_at.desc()
    ).limit(limit)
    records = list((await ctx.session.execute(stmt)).scalars())
    if not records:
        return []
    # A read lease (the family's SHARED crypto lock): search and prompts read several domains in
    # one transaction, and a shared lock is never upgraded.
    async with open_family_cipher(
        ctx.session, fid, principal(ctx), reason="mcp: list records", for_write=False
    ) as cipher:

        def _decrypt_all() -> list[RecordOut]:
            out = []
            for r in records:
                code, code_display = decrypt_concept(cipher, r)
                out.append(
                    record_out(
                        r,
                        title=cipher.decrypt_str(
                            r.title_ciphertext, context=r.aad_context("title_ciphertext")
                        ),
                        body=cipher.decrypt_str(
                            r.body_ciphertext, context=r.aad_context("body_ciphertext")
                        )
                        if r.body_ciphertext
                        else None,
                        code=code,
                        code_display=code_display,
                        details=decrypt_details(cipher, r),
                    )
                )
            return out

        decoded = await asyncio.to_thread(_decrypt_all)
    await record_audit(
        ctx.session,
        actor_type=principal(ctx).actor_type,
        actor_id=principal(ctx).actor_id,
        action=AuditAction.record_read,
        family_id=fid,
        reason=f"api: listed {len(decoded)} records",
    )
    return decoded


class RecordArgs(PersonArgs):
    record_type: RecordType | None = Field(
        default=None, description="Only this kind, e.g. 'condition', 'allergy', 'procedure'."
    )


async def _records(ctx: ToolContext, args: RecordArgs) -> dict[str, Any]:
    rows = await read_records(
        ctx, member_id=args.member_id, record_type=args.record_type, limit=RECORDS_MAX + 1
    )
    if not rows:
        return shape.absent("not_recorded")
    return {
        "present": True,
        "records": [record_view(r) for r in rows[:RECORDS_MAX]],
        "truncated": len(rows) > RECORDS_MAX,
    }


# --- Medications and supplements -------------------------------------------------------------


def regimen_link(item: SupplementOut) -> str:
    page = "medications" if item.kind == "medication" else "supplements"
    return link(f"/{page}/{item.member_id}?item={item.id}")


def regimen_view(item: SupplementOut) -> dict[str, Any]:
    availability = item.adherence_availability
    return _compact(
        {
            "id": item.id,
            "member_id": item.member_id,
            "name": shape.fence(item.name),
            "kind": closed(item.kind, REGIMEN_KINDS),
            "active": item.active,
            "dose": item.dose,
            "dose_unit": shape.fence(item.dose_unit),
            "form": shape.fence(item.form),
            "schedule": describe_schedule(item.schedule),
            "adherence_30d": item.adherence_30d,
            # Why adherence_30d is null: "as needed" and "too little history" differ.
            "adherence_availability": availability.model_dump(mode="json")
            if availability is not None
            else None,
            "taken_today": item.taken_today,
            "doses_today": item.doses_today,
            "target_per_day": item.target_per_day,
            "due_today": item.due_today,
            "url": regimen_link(item),
        }
    )


async def regimen(
    ctx: ToolContext,
    member_id: uuid.UUID | None,
    *,
    include_inactive: bool = False,
    kind: str | None = None,
    read_only: bool = True,
) -> list[SupplementOut]:
    """The public API's regimen read: private items filtered in SQL before decryption, and no
    supply computed (no egress path reads the ledger or the intakes' dose text).

    ``read_only`` takes the family's SHARED crypto lock, like every other read here, so a
    prompt or search that read another domain first never asks to upgrade it. A write tool
    that will take the writer lock afterwards passes False and takes it now instead."""
    return await list_supplements(
        ctx.session,
        family_id(ctx),
        member_id,
        include_inactive,
        principal(ctx),
        today(ctx),
        kind=kind,
        exclude_private=True,
        now=ctx.now,
        read_only=read_only,
        include_supply=False,
    )


async def _medications(ctx: ToolContext, args: PersonArgs) -> dict[str, Any]:
    items = await regimen(ctx, args.member_id)
    if not items:
        return shape.absent("not_recorded")
    return {"present": True, "items": [regimen_view(i) for i in items]}


# --- Events ----------------------------------------------------------------------------------


class EventArgs(Args):
    member_id: uuid.UUID | None = Field(default=None, description="Omit for the whole family.")
    days_back: int = Field(default=30, ge=0, le=366)
    days_ahead: int = Field(default=60, ge=0, le=366)


async def event_conditions(ctx: ToolContext) -> list[Any]:
    """Which events an assistant may see, in SQL (for counts): never the areas off in v1, no
    regimen reminder or regimen-linked event unless both regimen flags allow it, and no
    document-linked event unless ``documents`` does, and no treatment-cycle event or
    treatment reminder unless ``treatments`` does."""
    conditions: list[Any] = [CalendarEvent.event_type.not_in(list(HIDDEN_EVENT_TYPES))]
    if not await allowed(ctx, *REGIMEN_FLAGS):
        conditions += [
            CalendarEvent.event_type.not_in(list(REGIMEN_EVENT_TYPES)),
            CalendarEvent.supplement_id.is_(None),
        ]
    if not await allowed(ctx, "documents"):
        conditions.append(CalendarEvent.document_id.is_(None))
    if not await allowed(ctx, "treatments"):
        conditions += [
            CalendarEvent.event_type.not_in(list(TREATMENT_EVENT_TYPES)),
            CalendarEvent.treatment_cycle_id.is_(None),
        ]
    return conditions


def event_shown(
    event: EventOut, *, regimen_ok: bool, documents_ok: bool, treatments_ok: bool
) -> bool:
    """``event_conditions`` for a read event."""
    if event.event_type in HIDDEN_EVENT_TYPES:
        return False
    if not regimen_ok and (
        event.event_type in REGIMEN_EVENT_TYPES or event.supplement_id is not None
    ):
        return False
    if not treatments_ok and (
        event.event_type in TREATMENT_EVENT_TYPES or event.treatment_cycle_id is not None
    ):
        return False
    return documents_ok or event.document_id is None


async def _events(ctx: ToolContext, args: EventArgs) -> dict[str, Any]:
    day = today(ctx)
    regimen_ok = await allowed(ctx, *REGIMEN_FLAGS)
    documents_ok = await allowed(ctx, "documents")
    treatments_ok = await allowed(ctx, "treatments")
    events = await schedule_api._list_calendar_events(
        family_id=family_id(ctx),
        member_id=args.member_id,
        event_status=None,
        start=day - datetime.timedelta(days=args.days_back),
        end=day + datetime.timedelta(days=args.days_ahead),
        limit=None,
        current=current(ctx),
        session=ctx.session,
        exclude_private=True,
    )
    visible = [
        e
        for e in events
        if event_shown(
            e, regimen_ok=regimen_ok, documents_ok=documents_ok, treatments_ok=treatments_ok
        )
    ]
    if not visible:
        return shape.absent("not_recorded")
    return {
        "present": True,
        "today": day,
        "events": [
            _compact(
                {
                    "id": e.id,
                    "member_id": e.member_id,
                    "event_type": e.event_type.value,
                    "date": e.scheduled_for,
                    "time": e.scheduled_time,
                    "timezone": e.timezone,
                    "status": e.status.value,
                    "title": shape.fence(e.title),
                    "notes": shape.fence(e.notes),
                    "location": shape.fence(e.location),
                    "repeats_every": e.recurrence_interval,
                    "repeat_unit": e.recurrence_unit.value if e.recurrence_unit else None,
                    "url": link(f"/calendar/{e.id}"),
                }
            )
            for e in visible[:EVENTS_MAX]
        ],
        "truncated": len(visible) > EVENTS_MAX,
    }


# --- Sleep and exercise ----------------------------------------------------------------------


class WindowArgs(PersonArgs):
    days: int = Field(default=30, ge=1, le=366, description="Nights or days back from today.")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


async def _sleep(ctx: ToolContext, args: WindowArgs) -> dict[str, Any]:
    day = today(ctx)
    rows = await list_sleep_entries(
        ctx.session,
        family_id(ctx),
        args.member_id,
        principal(ctx),
        start=day - datetime.timedelta(days=args.days - 1),
        end=day,
        exclude_private=True,
    )
    if not rows:
        return shape.absent("not_recorded")
    nights = []
    asleep: list[float] = []
    for entry, payload in rows:
        minutes = eligible_asleep_minutes(payload)  # never the time in bed
        if minutes is not None:
            asleep.append(minutes)
        nights.append(
            _compact(
                {
                    "night_of": entry.night_of,
                    "asleep_min": minutes,
                    "in_bed_min": payload.get("in_bed_min"),
                    "duration_basis": payload.get("duration_basis"),
                    "quality": payload.get("quality"),
                    "awakenings": payload.get("awakenings"),
                    "latency_min": payload.get("latency_min"),
                    "sleep_start": payload.get("sleep_start"),
                    "sleep_end": payload.get("sleep_end"),
                    "source": entry.source.value,
                }
            )
        )
    return {
        "present": True,
        "window_days": args.days,
        "nights_logged": len({entry.night_of for entry, _ in rows}),
        "nights_with_asleep_time": len(asleep),
        "average_asleep_min": round(sum(asleep) / len(asleep), 1) if asleep else None,
        "nights": nights,
        "url": link(f"/sleep/{args.member_id}"),
    }


def _workout_view(row: dict[str, Any]) -> dict[str, Any]:
    set_seconds = 0.0
    set_distance = 0.0
    exercises = []
    for exercise in row.get("exercises") or []:
        done = [s for s in exercise.get("sets") or [] if s.get("completed")]
        for s in done:
            seconds, distance = _number(s.get("duration_seconds")), _number(s.get("distance_m"))
            set_seconds += seconds if seconds and seconds > 0 else 0
            set_distance += distance if distance and distance > 0 else 0
        exercises.append({"name": shape.fence(exercise.get("name")), "completed_sets": len(done)})
    duration = _session_duration_seconds(
        moving_seconds=row.get("moving_seconds"),
        source=str(row.get("source")),
        started_at=row.get("started_at"),
        ended_at=row.get("ended_at"),
        duration_min=row.get("duration_min"),
        completed_set_seconds=set_seconds,
    )
    distance_m = set_distance if set_distance > 0 else row.get("total_distance_m")
    return _compact(
        {
            "performed_on": row["performed_on"],
            # Free strings on the workout model (any activity, status or source an app sends).
            "activity_type": shape.fence(row.get("activity_type")),
            "status": shape.fence(row.get("status")),
            "title": shape.fence(row.get("title")),
            "notes": shape.fence(row.get("notes")),
            "duration_seconds": duration,
            "distance_km": distance_m / 1000 if distance_m else None,
            "avg_hr": row.get("avg_hr"),
            "max_hr": row.get("max_hr"),
            "calories": row.get("calories"),
            "source": shape.fence(row.get("source")),
            "exercises": exercises or None,
        }
    )


async def _exercise(ctx: ToolContext, args: WindowArgs) -> dict[str, Any]:
    day = today(ctx)
    page = await list_workout_sessions(
        ctx.session,
        family_id(ctx),
        args.member_id,
        day - datetime.timedelta(days=args.days - 1),
        day,
        principal(ctx),
        limit=HISTORY_DEFAULT_LIMIT,
        cursor=None,
        exclude_private=True,
    )
    if not page.items:
        return shape.absent("not_recorded")
    return {
        "present": True,
        "window_days": args.days,
        "sessions": [_workout_view(row) for row in page.items],
        "truncated": page.next_cursor is not None,
        "url": link(f"/exercise/{args.member_id}"),
    }


# --- Documents -------------------------------------------------------------------------------


def document_view(doc: DocumentOut | Document) -> dict[str, Any]:
    """Metadata only: no bytes and no extracted text in v1."""
    return _compact(
        {
            "id": doc.id,
            "member_id": doc.member_id,
            "name": shape.fence(doc.display_name or doc.filename),
            "document_type": doc.document_type.value,
            "document_date": doc.document_date,
            "scan_status": doc.scan_status.value,
            "url": link(f"/documents/{doc.id}"),
        }
    )


async def documents(ctx: ToolContext, member_id: uuid.UUID | None, limit: int) -> list[DocumentOut]:
    """The public API's document list: private documents filtered in SQL before the limit."""
    return await documents_api._list_documents(
        family_id=family_id(ctx),
        member_id=member_id,
        document_type=None,
        year=None,
        record_id=None,
        collection_id=None,
        ungrouped=False,
        sort="newest",
        sort_by="document_date",
        limit=limit,
        offset=None,
        session=ctx.session,
        exclude_private=True,
    )


class DocumentArgs(Args):
    member_id: uuid.UUID | None = Field(default=None, description="Omit for the whole family.")


async def _documents(ctx: ToolContext, args: DocumentArgs) -> dict[str, Any]:
    rows = await documents(ctx, args.member_id, DOCUMENTS_MAX + 1)
    if not rows:
        return shape.absent("not_recorded")
    return {
        "present": True,
        "documents": [document_view(d) for d in rows[:DOCUMENTS_MAX]],
        "truncated": len(rows) > DOCUMENTS_MAX,
    }


TOOLS: tuple[Tool, ...] = (
    tool(
        "list_people",
        "List people",
        "The people in this family record: names, relationships and ids. Call first.",
        NoArgs,
        _list_people,
    ),
    tool(
        "list_data",
        "What is recorded",
        "For one person: which areas hold data, roughly how much, and which tool reads each. "
        "Call before the other tools.",
        PersonArgs,
        _list_data,
    ),
    tool(
        "get_measurement_summary",
        "Measurement summary",
        "One series over a window: count, mean, spread, min/max, latest and the person's own "
        "range, computed over every reading.",
        MetricArgs,
        _summary,
        features=("measurements",),
    ),
    tool(
        "get_measurement_series",
        "Measurement series",
        f"One series as points (at most {SERIES_MAX_POINTS}): readings for windows up to 14 "
        "days, one exact bucket per day beyond. 'grain' says which. Use the summary for "
        "statistics.",
        MetricArgs,
        _series,
        features=("measurements",),
    ),
    tool(
        "get_labs",
        "Lab results",
        "The latest result of each analyte with its stored flag and reference range, or one "
        "analyte's history.",
        LabArgs,
        _labs,
        features=("labs",),
    ),
    tool(
        "get_records",
        "Health records",
        "Conditions, allergies, procedures, immunisations, visits and notes, newest first, "
        "with their date as recorded.",
        RecordArgs,
        _records,
    ),
    tool(
        "get_medications",
        "Medications and supplements",
        "The current regimen with schedules, today's doses and 30-day adherence. A null "
        "adherence_30d is explained by adherence_availability.",
        PersonArgs,
        _medications,
        features=REGIMEN_FLAGS,
    ),
    tool(
        "get_events",
        "Appointments and events",
        "Appointments and other events from days_back days ago to days_ahead days ahead.",
        EventArgs,
        _events,
    ),
    tool(
        "get_sleep",
        "Sleep",
        "Nights in a window. asleep_min is only time asleep a device or the person reported; "
        "time in bed is never counted as sleep.",
        WindowArgs,
        _sleep,
        features=("sleep",),
    ),
    tool(
        "get_exercise",
        "Exercise",
        "Workout sessions in a window: activity, duration, distance and exercises.",
        WindowArgs,
        _exercise,
        features=("exercise",),
    ),
    tool(
        "list_documents",
        "Documents",
        "Document names, types, dates and scan state. Metadata only: no file contents.",
        DocumentArgs,
        _documents,
        features=("documents",),
    ),
)
