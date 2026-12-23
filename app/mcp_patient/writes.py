"""The patient connector's write tools: one reading, one dose or one event per confirmed call.

Every tool is scope ``write`` (listed only for a write grant whose login can still write in the
family) and runs the preview -> confirm handshake (``app/mcp/writes.py``):

- ``confirm: false`` (the default) validates exactly as the commit will and writes nothing. It
  returns the normalised entry, with the person's name and every other patient-authored string
  fenced, and a ``preview_token`` signed over that entry and the ``idempotency_key``.
- ``confirm: true`` re-normalises the arguments, refuses unless the token matches them and is
  under ten minutes old, and only then writes, through the same service calls as the app's own
  quick-log route, under the same locks and checks.
- The ``idempotency_key`` is the existing ``idempotency_keys`` receipt, and it is read before the
  token: once a key has written, a preview or a confirm of the same entry answers
  ``already_written`` with the first result, however old its token is or whichever connection
  sends it. That answer writes nothing, so it needs no token.

A validation failure answers ``would_fail`` with a closed code, before any token is read. The
domain policies mirror the matching routes: ``public_api`` for a token write, then
``measurements``, or ``supplements``/``medications`` by the item's kind; events have no domain
flag. Only this module stamps ``source="assistant"``: the client-facing schemas
refuse it. A handler flushes and never commits; the realtime publish runs after the endpoint's
commit (``ToolResult.after_commit``). No soft confirms in v1.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError
from sqlalchemy import select

from app.api import measurement as measurement_api
from app.api.supplement import _get_supplement
from app.deps import (
    CurrentUser,
    require_family_member,
    require_locked_family_access,
)
from app.mcp import shape
from app.mcp.registry import Tool, ToolContext, ToolRefused, ToolResult
from app.mcp.writes import preview_signer_for
from app.mcp_patient import reads
from app.models.idempotency import IdempotencyKey
from app.models.mcp_connector import McpGrant, McpToken
from app.models.measurement import Measurement, ObservationSource
from app.models.schedule import CalendarEvent, EventType
from app.models.supplement import Supplement, SupplementIntake
from app.realtime import publish_change
from app.schemas import ASSISTANT_SOURCE_CONTEXT, DoseTime, EventCreate, MeasurementCreate
from app.schemas.measurement_reference import measurement_refusal_from_errors
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.kms import KMSBusy
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import custom_metric_lookup_values
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.idempotency import Replayed, queue_endpoint, receipt_for, reserve_key
from app.services.mcp_connector import tokens
from app.services.measurement import MeasurementValue, create_measurement, decrypt_measurement
from app.services.measurement_units import measurement_storage_unit, normalise_unit
from app.services.members import get_member
from app.services.private_egress import source_predicate
from app.services.profile_sync import (
    lock_measurement_families,
    lock_profile_families,
    mirror_measurement,
    require_profile_source_write,
)
from app.services.schedule import EventContent, create_event, decrypt_event
from app.services.supplement import intake_day, log_intake

INSTRUCTION = (
    "Show this to the user. Only if they confirm, call again with confirm=true, the same "
    "idempotency_key and this preview_token."
)
# The clock-skew grace manual entry allows (MeasurementCreate._not_in_future).
FUTURE_GRACE = datetime.timedelta(minutes=5)
ASSISTANT = "assistant"
SOURCE_APP_MAX = 120  # Measurement.source_app
# Ordinary calendar entries. Regimen, treatment and self-log reminders have their own flows
# (and flags); the assistant does not create them.
EventKind = Literal["appointment", "test", "screening", "vaccination", "review", "other"]

Answer = dict[str, Any]
Commit = Callable[[], Awaitable[ToolResult]]


@dataclass(frozen=True)
class Prepared:
    """A validated entry: ``entry`` is what the preview token signs (JSON primitives, numbers
    already normalised), ``view`` what the user is shown, ``endpoint`` the receipt's
    discriminator, ``wrote`` whether the row a receipt names holds this entry (true for a row
    that is gone), ``commit`` the write itself."""

    entry: dict[str, Any]
    view: dict[str, Any]
    endpoint: str
    wrote: Callable[[uuid.UUID], Awaitable[bool]]
    commit: Commit


Prepare = Callable[[ToolContext, Any], Awaitable[Answer | Prepared]]


def would_fail(code: str, **data: Any) -> Answer:
    return {"would_fail": True, "written": False, "code": code, **data}


def _utc(at: datetime.datetime | None) -> datetime.datetime | None:
    if at is None:
        return None
    return at.astimezone(datetime.UTC) if at.tzinfo else at.replace(tzinfo=datetime.UTC)


def _iso(at: datetime.datetime | None) -> str | None:
    return at.isoformat() if at is not None else None


# --- Authority -------------------------------------------------------------------------------


async def writable(ctx: ToolContext, *features: str) -> bool:
    """``public_api`` for a token write, then each domain flag's write, for the token's family
    (D8; the same pair ``require_scope`` checks for a PAT write)."""
    actor = PolicyActor(reads.user(ctx).id)
    try:
        await require_target_policy(
            ctx.session,
            actor,
            reads.family_id(ctx),
            "public_api",
            PolicyAction("write", "token"),
        )
        for feature in features:
            await require_target_policy(
                ctx.session, actor, reads.family_id(ctx), feature, PolicyAction("write")
            )
    except HTTPException:
        return False
    return True


def _aware(at: datetime.datetime) -> datetime.datetime:
    return at if at.tzinfo else at.replace(tzinfo=datetime.UTC)


async def refreshed_writer(ctx: ToolContext) -> CurrentUser:
    """The credential re-read under the write's locks (the v1 ``refresh_api_caller`` rule):
    the token and its grant still live, the login still allowed to write here, not a demo."""
    session = ctx.session
    token = await session.get(McpToken, ctx.credential_id, populate_existing=True)
    grant = await session.get(McpGrant, ctx.extra["grant_id"], populate_existing=True)
    if (
        token is None
        or token.revoked_at is not None
        or _aware(token.expires_at) <= ctx.now
        or grant is None
        or grant.revoked_at is not None
        or grant.family_id != reads.family_id(ctx)
    ):
        raise ToolRefused("not_authorised")
    try:
        user, scopes = await tokens.grant_scopes(session, grant)
    except tokens.GrantUnusable:
        raise ToolRefused("not_authorised") from None
    if "write" not in scopes or user.is_demo:
        raise ToolRefused("not_authorised")
    return CurrentUser(user=user, principal=Principal.user(str(user.id)))


async def source_app(ctx: ToolContext) -> str:
    """The name the patient approved, as stored on the grant: a connector
    token's own name, or a hosted connection's consent label, e.g. "Claude (claude.ai)"
    (``tokens.consent_label``). Never the client's live, refreshable metadata."""
    grant = await ctx.session.get(McpGrant, ctx.extra["grant_id"])
    if grant is None:
        raise ToolRefused("not_authorised")
    return grant.name[:SOURCE_APP_MAX]


async def _receipt(ctx: ToolContext, endpoint: str, key: str) -> IdempotencyKey | None:
    try:
        return await receipt_for(ctx.session, key, reads.user(ctx).id, endpoint)
    except HTTPException:  # 409: the key already made a different kind of entry
        raise ToolRefused("idempotency_key_used") from None


async def _reserve(ctx: ToolContext, endpoint: str, key: str) -> Any:
    try:
        return await reserve_key(ctx.session, reads.user(ctx).id, endpoint, key)
    except HTTPException as exc:
        if exc.status_code == 409:  # the key already made a different kind of entry
            raise ToolRefused("idempotency_key_used") from None
        raise


async def _replayed(prepared: Prepared, resource_id: uuid.UUID) -> ToolResult:
    """A committed key's answer. The written row is compared with this call's entry: the same
    entry is ``already_written``; a different one under a reused key (two previews, one key) is
    ``idempotency_key_used``, so the user is never told an entry they confirmed was saved when
    it was not. A row deleted since still counts as written."""
    if not await prepared.wrote(resource_id):
        return ToolResult(would_fail("idempotency_key_used"))
    return ToolResult({"written": True, "already_written": True, "id": resource_id})


async def _written_row(ctx: ToolContext, model: Any, row_id: uuid.UUID) -> Any:
    return await ctx.session.scalar(
        select(model).where(model.id == row_id, model.family_id == reads.family_id(ctx))
    )


def _open_written(ctx: ToolContext) -> AbstractAsyncContextManager[FamilyCipher]:
    return open_family_cipher(
        ctx.session,
        reads.family_id(ctx),
        reads.principal(ctx),
        reason="mcp compare repeated entry",
        for_write=False,
    )


def _matches(row: Any, identity: dict[str, Any]) -> bool:
    """Whether a written row's plain columns are this call's entry."""
    return all(
        wanted is _ANY or _same(getattr(row, name), wanted) for name, wanted in identity.items()
    )


_ANY = object()  # an identity part the confirm left to the server (a "now" time)


class _OneOf(tuple[Any, ...]):
    """An identity part any one of whose values is the same entry."""


async def _series_name_values(ctx: ToolContext, name: str | None) -> Any:
    """What the stored column holds for a custom series name: a self-keyed family stores a
    blind index of the name, folded the way the write folds it."""
    if name is None:
        return None
    folded = " ".join(name.split())
    values = {name, folded}
    values.update(await custom_metric_lookup_values(ctx.session, reads.family_id(ctx), folded))
    return _OneOf(sorted(values))


def _same(stored: Any, wanted: Any) -> bool:
    if isinstance(wanted, _OneOf):
        return any(_same(stored, w) for w in wanted)
    stored = getattr(stored, "value", stored)
    if isinstance(stored, datetime.datetime):
        return isinstance(wanted, datetime.datetime) and _aware(stored) == _aware(wanted)
    if isinstance(stored, str) and isinstance(wanted, str):
        # A custom series name is folded to the person's existing spelling when written.
        return " ".join(stored.split()).casefold() == " ".join(wanted.split()).casefold()
    return bool(stored == wanted)


# --- Tool plumbing ---------------------------------------------------------------------------


class WriteArgs(reads.Args):
    member_id: uuid.UUID
    idempotency_key: str = Field(
        pattern=r"^[A-Za-z0-9_-]{8,64}$",
        description="8-64 letters, digits, '_' or '-'. A new one for each new entry; the same "
        "one for the preview, its confirm and any retry.",
    )
    confirm: bool = Field(
        default=False, description="false: preview only. true: write the previewed entry."
    )
    preview_token: str | None = Field(
        default=None, max_length=128, description="The preview's token; required to confirm."
    )


def write_tool(
    name: str,
    title: str,
    description: str,
    arguments: type[WriteArgs],
    prepare: Prepare,
    *,
    features: tuple[str, ...] = (),
) -> Tool:
    """A scope-``write`` tool: arguments, policy, person, validation, then the handshake."""

    async def handler(ctx: ToolContext, raw: dict[str, Any]) -> ToolResult:
        args = reads.parse_arguments(arguments, raw)
        if not await writable(ctx, *features):
            return ToolResult(shape.absent("feature_off"))
        if await reads.person(ctx, args.member_id, named=not args.confirm) is None:
            return ToolResult(shape.absent("unknown_person"))
        try:
            prepared = await prepare(ctx, args)
            if not isinstance(prepared, Prepared):
                return ToolResult(prepared)
            signer = preview_signer_for("patient")
            key = args.idempotency_key
            receipt = await _receipt(ctx, prepared.endpoint, key)
            if receipt is not None:
                return await _replayed(prepared, receipt.resource_id)
            if not args.confirm:
                return ToolResult(
                    {
                        "requires_confirmation": True,
                        "written": False,
                        "preview": prepared.view,
                        "preview_token": signer.issue(
                            ctx.credential_id, name, prepared.entry, key, ctx.now
                        ),
                        "instruction": INSTRUCTION,
                    }
                )
            signer.verify(args.preview_token, ctx.credential_id, name, prepared.entry, key, ctx.now)
            return await prepared.commit()
        except KMSBusy:
            raise ToolRefused("temporarily_unavailable") from None
        except HTTPException as exc:
            raise ToolRefused(reads._refusal_code(exc)) from None

    return Tool(
        name=name,
        title=title,
        description=description
        + " Two calls: confirm=false previews and writes nothing; confirm=true with the same "
        "arguments, idempotency_key and the preview_token (valid 10 minutes) writes it.",
        input_schema=arguments.model_json_schema(),
        output_schema=None,
        read_only=False,
        scope="write",
        handler=handler,
    )


# --- log_measurement -------------------------------------------------------------------------


class MeasurementArgs(WriteArgs):
    metric: str = Field(
        min_length=1,
        max_length=200,
        description="A metric, e.g. 'weight', 'blood_pressure', 'blood_glucose', or a series id "
        "from list_data.",
    )
    value: float = Field(allow_inf_nan=False, description="For blood pressure, the systolic.")
    value2: float | None = Field(
        default=None, allow_inf_nan=False, description="For blood pressure, the diastolic."
    )
    unit: str | None = Field(default=None, max_length=20, description="Omit for the default.")
    measured_at: datetime.datetime | None = Field(
        default=None, description="When it was taken (ISO 8601); omit for now."
    )


def _measurement_refusal(exc: ValidationError) -> Answer:
    errors = exc.errors()
    detail = measurement_refusal_from_errors([dict(err) for err in errors])
    if detail is not None:
        # Closed context only: the entered unit is the caller's own text.
        kept = {k: detail[k] for k in ("field", "min", "max", "allowed_units") if k in detail}
        return would_fail(str(detail["code"]), **kept)
    if any(err["loc"] and err["loc"][0] == "measured_at" for err in errors):
        return would_fail("measured_at_in_future")
    fields = sorted({str(err["loc"][0]) for err in errors if err["loc"]})
    return would_fail("invalid_entry", fields=fields)


async def _prepare_measurement(ctx: ToolContext, args: MeasurementArgs) -> Answer | Prepared:
    parsed = reads.parse_metric(args.metric)
    if parsed is None:
        return would_fail("unknown_metric")
    metric_type, custom = parsed
    try:
        req = MeasurementCreate.model_validate(
            {
                "member_id": args.member_id,
                "metric_type": metric_type,
                "custom_metric": custom,
                "unit": normalise_unit(metric_type, args.unit),
                "measured_at": _utc(args.measured_at),
                "value": args.value,
                "value2": args.value2,
                "source": ObservationSource.assistant,
                "source_app": await source_app(ctx),
            },
            context={ASSISTANT_SOURCE_CONTEXT: True},
        )
    except ValidationError as exc:
        return _measurement_refusal(exc)
    # Only the preview shows the name: a confirm must not open the key before its locks.
    member = await reads.person(ctx, args.member_id, named=not args.confirm)
    assert member is not None  # noqa: S101 - the handler resolved the person first
    measured_at = _iso(_utc(req.measured_at))
    entry = {
        "member_id": str(req.member_id),
        "metric_type": req.metric_type.value,
        "custom_metric": req.custom_metric,
        "value": req.value,
        "value2": req.value2,
        "unit": req.unit,
        "measured_at": measured_at,
        "source_app": req.source_app,
    }
    view = {
        "person": shape.fence(member.display_name),
        "metric": args.metric,
        "label": reads.metric_label(req.metric_type, req.custom_metric),
        "value": req.value,
        "value2": req.value2,
        "unit": shape.fence(req.unit),
        # null: the time of the confirm.
        "measured_at": measured_at,
        "source": ASSISTANT,
        # The label stamped on the reading: the name approved at consent.
        "source_app": shape.fence(req.source_app),
    }

    fid = reads.family_id(ctx)

    async def wrote(measurement_id: uuid.UUID) -> bool:
        row = await _written_row(ctx, Measurement, measurement_id)
        if row is None:
            return True
        stored_unit, _ = measurement_storage_unit(req.metric_type, req.unit)
        if not _matches(
            row,
            {
                "member_id": req.member_id,
                "metric_type": req.metric_type.value,
                "custom_metric": await _series_name_values(ctx, req.custom_metric),
                "unit": stored_unit,
                "measured_at": _utc(req.measured_at) or _ANY,
            },
        ):
            return False
        async with _open_written(ctx) as cipher:
            reading = decrypt_measurement(cipher, row)
        return (reading.value, reading.value2) == (req.value, req.value2)

    async def commit() -> ToolResult:
        session = ctx.session
        acting = reads.user(ctx).id
        # app/api/measurement.py log_measurement, in its order, minus the commit and publish.
        await lock_profile_families(session, source_family_ids={fid}, acting_user_id=acting)
        current = await refreshed_writer(ctx)
        await require_profile_source_write(session, family_id=fid, acting_user_id=acting)
        await require_locked_family_access(fid, current, session)
        await require_family_member(fid, current, session)
        subject = await get_member(session, fid, req.member_id)
        reservation = await _reserve(ctx, prepared.endpoint, args.idempotency_key)
        if isinstance(reservation, Replayed):
            return await _replayed(prepared, reservation.resource_id)
        await lock_measurement_families(
            session, family_id=fid, user_id=subject.user_id if subject.user_id == acting else None
        )
        reading = MeasurementValue(value=req.value, value2=req.value2, notes=None)
        measurement = await create_measurement(
            session,
            family_id=fid,
            member_id=req.member_id,
            metric_type=req.metric_type,
            unit=req.unit,
            measured_at=_utc(req.measured_at) or ctx.now,
            reading=reading,
            principal=current.principal,
            source=ObservationSource.assistant,
            source_app=req.source_app,
            custom_metric=req.custom_metric,
        )
        mirrored = await mirror_measurement(
            session,
            primary=measurement,
            member=subject,
            principal=current.principal,
            reading=reading,
            acting_user_id=acting,
        )
        reservation.resource_id = measurement.id
        await session.flush()
        mirror_owner = subject.user_id

        async def publish() -> None:
            await publish_change(ctx.redis, fid, "measurements")
            # A reading can satisfy a measurement reminder for the day.
            await publish_change(ctx.redis, fid, "notifications")
            if mirrored:
                await measurement_api._publish_member_families(
                    session, ctx.redis, mirror_owner, "measurements", skip=fid
                )

        return ToolResult({"written": True, "id": measurement.id}, after_commit=(publish,))

    prepared = Prepared(entry, view, queue_endpoint("mcp_measurement", fid), wrote, commit)
    return prepared


# --- log_dose --------------------------------------------------------------------------------


class DoseArgs(WriteArgs):
    medication_id: uuid.UUID = Field(description="A medication or supplement id.")
    taken_at: DoseTime | None = Field(
        default=None, description="When it was taken (ISO 8601); omit for now."
    )
    dose: str | None = Field(
        default=None, max_length=120, description="Only when it differed from the usual dose."
    )


_REGIMEN_FEATURE = {"supplement": "supplements", "medication": "medications"}


async def _regimen_row(ctx: ToolContext, args: DoseArgs) -> tuple[str, bool] | None:
    """The item's kind and whether it is active: only for an item of this person in this family
    that is not private. Anything else reads as missing, so nothing confirms a private item."""
    fid = reads.family_id(ctx)
    row = (
        await ctx.session.execute(
            select(Supplement.kind, Supplement.active).where(
                Supplement.id == args.medication_id,
                Supplement.family_id == fid,
                Supplement.member_id == args.member_id,
                source_predicate("supplements", family_id=fid),
            )
        )
    ).one_or_none()
    return None if row is None else (str(row.kind), bool(row.active))


async def _prepare_dose(ctx: ToolContext, args: DoseArgs) -> Answer | Prepared:
    found = await _regimen_row(ctx, args)
    feature = _REGIMEN_FEATURE.get(found[0]) if found is not None else None
    if found is None or feature is None:
        return shape.absent("not_found")
    kind, active = found
    if not await writable(ctx, feature):
        return shape.absent("feature_off")
    endpoint = queue_endpoint("mcp_dose", reads.family_id(ctx))
    # A dose already written under this key is answered as such even if the item stopped since.
    if not active and await _receipt(ctx, endpoint, args.idempotency_key) is None:
        return would_fail("medication_inactive")
    taken_at = _utc(args.taken_at)
    if taken_at is not None and taken_at > ctx.now + FUTURE_GRACE:
        return would_fail("taken_at_in_future")
    item = next(
        (
            i
            for i in await reads.regimen(
                ctx, args.member_id, include_inactive=not active, kind=kind, read_only=False
            )
            if i.id == args.medication_id
        ),
        None,
    )
    if item is None:
        return shape.absent("not_found")
    fid = reads.family_id(ctx)
    supp = await _get_supplement(ctx.session, fid, args.medication_id)
    taken_on = intake_day(supp, taken_at, now=ctx.now, account_tz=reads.user(ctx).timezone)
    dose = (args.dose or "").strip() or None
    entry = {
        "member_id": str(args.member_id),
        "medication_id": str(args.medication_id),
        "taken_at": _iso(taken_at),
        "taken_on": taken_on.isoformat(),
        "dose": dose,
    }
    # Only the preview shows the name: a confirm must not open the key before its locks.
    member = await reads.person(ctx, args.member_id, named=not args.confirm)
    assert member is not None  # noqa: S101 - the handler resolved the person first
    view = {
        "person": shape.fence(member.display_name),
        "medication": shape.fence(item.name),
        "kind": reads.closed(item.kind, reads.REGIMEN_KINDS),
        "taken_on": taken_on.isoformat(),
        # null: the time of the confirm.
        "taken_at": _iso(taken_at),
        "dose": shape.fence(dose),
        "usual_dose": item.dose,
        "dose_unit": shape.fence(item.dose_unit),
        "source": ASSISTANT,
    }

    async def wrote(intake_id: uuid.UUID) -> bool:
        row = await _written_row(ctx, SupplementIntake, intake_id)
        if row is None:
            return True
        # ``taken_on`` is left out: "now" confirmed late can fall on the next day.
        if not _matches(row, {"supplement_id": args.medication_id, "taken_at": taken_at}):
            return False
        if row.dose_ciphertext is None:
            return dose is None
        async with _open_written(ctx) as cipher:
            stored = cipher.decrypt_str(
                row.dose_ciphertext, context=row.aad_context("dose_ciphertext")
            )
        return bool(stored == dose)

    async def commit() -> ToolResult:
        session = ctx.session
        # app/api/supplement.py log_supplement, with the v1 route's lock-then-refresh.
        await acquire_family_crypto_lock(session, fid, blocking=True)
        current = await refreshed_writer(ctx)
        await require_family_member(fid, current, session)
        await get_member(session, fid, args.member_id)
        if await _regimen_row(ctx, args) != (kind, True):
            raise ToolRefused("not_found")
        reservation = await _reserve(ctx, prepared.endpoint, args.idempotency_key)
        if isinstance(reservation, Replayed):
            return await _replayed(prepared, reservation.resource_id)
        intake = await log_intake(
            session,
            supp=await _get_supplement(session, fid, args.medication_id),
            taken_on=taken_on,
            source=ASSISTANT,
            principal=current.principal,
            taken_at=taken_at,
            dose=dose,
        )
        reservation.resource_id = intake.id
        await session.flush()

        async def publish() -> None:
            await publish_change(ctx.redis, fid, "supplements")
            # A dose can satisfy the day's reminder.
            await publish_change(ctx.redis, fid, "notifications")

        return ToolResult({"written": True, "id": intake.id}, after_commit=(publish,))

    prepared = Prepared(entry, view, endpoint, wrote, commit)
    return prepared


# --- add_event -------------------------------------------------------------------------------


class EventArgs(WriteArgs):
    title: str = Field(min_length=1, max_length=200)
    date: datetime.date = Field(description="The day (YYYY-MM-DD).")
    time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$", description="HH:MM.")
    event_type: EventKind = "appointment"
    notes: str | None = Field(default=None, max_length=2000)
    reminder_days_before: int = Field(default=7, ge=0, le=365)


async def _prepare_event(ctx: ToolContext, args: EventArgs) -> Answer | Prepared:
    try:
        req = EventCreate(
            member_id=args.member_id,
            event_type=EventType(args.event_type),
            scheduled_for=args.date,
            scheduled_time=args.time,
            # A clock time is the person's own, so it keeps their zone.
            timezone=reads.user(ctx).timezone if args.time else None,
            title=args.title,
            notes=args.notes,
            reminder_days_before=args.reminder_days_before,
        )
    except ValidationError as exc:
        fields = sorted({str(err["loc"][0]) for err in exc.errors() if err["loc"]})
        return would_fail("invalid_entry", fields=fields)
    entry = {
        "member_id": str(req.member_id),
        "event_type": req.event_type.value,
        "date": req.scheduled_for.isoformat(),
        "time": req.scheduled_time,
        "timezone": req.timezone,
        "title": req.title,
        "notes": req.notes,
        "reminder_days_before": req.reminder_days_before,
    }
    # Only the preview shows the name: a confirm must not open the key before its locks.
    member = await reads.person(ctx, args.member_id, named=not args.confirm)
    assert member is not None  # noqa: S101 - the handler resolved the person first
    view = {
        "person": shape.fence(member.display_name),
        "event_type": req.event_type.value,
        "date": req.scheduled_for.isoformat(),
        "time": req.scheduled_time,
        "timezone": req.timezone,
        "title": shape.fence(req.title),
        "notes": shape.fence(req.notes),
        "reminder_days_before": req.reminder_days_before,
    }

    fid = reads.family_id(ctx)

    async def wrote(event_id: uuid.UUID) -> bool:
        row = await _written_row(ctx, CalendarEvent, event_id)
        if row is None:
            return True
        if not _matches(
            row,
            {
                "member_id": req.member_id,
                "event_type": req.event_type.value,
                "scheduled_for": req.scheduled_for,
                "scheduled_time": req.scheduled_time,
                "reminder_days_before": req.reminder_days_before,
            },
        ):
            return False
        if row.exclude_from_processing:
            return True  # made private since: its text is never opened here
        async with _open_written(ctx) as cipher:
            content = decrypt_event(cipher, row)
        return (content.title, content.notes or None) == (req.title, req.notes or None)

    async def commit() -> ToolResult:
        session = ctx.session
        # app/api/schedule.py _create_calendar_event, minus the commit and publish.
        await acquire_family_crypto_lock(session, fid, blocking=True)
        current = await refreshed_writer(ctx)
        await require_family_member(fid, current, session)
        await get_member(session, fid, req.member_id)
        reservation = await _reserve(ctx, prepared.endpoint, args.idempotency_key)
        if isinstance(reservation, Replayed):
            return await _replayed(prepared, reservation.resource_id)
        event = await create_event(
            session,
            family_id=fid,
            member_id=req.member_id,
            event_type=req.event_type,
            scheduled_for=req.scheduled_for,
            scheduled_time=req.scheduled_time,
            timezone=req.timezone,
            content=EventContent(title=req.title, notes=req.notes, location=None),
            recurrence_interval=None,
            recurrence_unit=None,
            reminder_days_before=req.reminder_days_before,
            record_id=None,
            principal=current.principal,
        )
        reservation.resource_id = event.id
        await session.flush()

        async def publish() -> None:
            await publish_change(ctx.redis, fid, "events")

        return ToolResult({"written": True, "id": event.id}, after_commit=(publish,))

    prepared = Prepared(entry, view, queue_endpoint("mcp_event", fid), wrote, commit)
    return prepared


TOOLS: tuple[Tool, ...] = (
    write_tool(
        "log_measurement",
        "Log a measurement",
        "Add one reading for a person: a known metric (blood pressure as one call with value "
        "and value2) or an existing custom series, checked against the same units and limits "
        "as the app.",
        MeasurementArgs,
        _prepare_measurement,
        features=("measurements",),
    ),
    write_tool(
        "log_dose",
        "Log a dose",
        "Record one dose taken of an active medication or supplement (an id from "
        "get_medications), dated on its schedule's own day.",
        DoseArgs,
        _prepare_dose,
    ),
    write_tool(
        "add_event",
        "Add an appointment",
        "Add one calendar event (appointment, test, screening, vaccination, review or other) "
        "with an optional reminder. No repeats.",
        EventArgs,
        _prepare_event,
    ),
)
