"""Measurement endpoints: log readings, fetch a decrypted time-series, delete.

Readings are encrypted at rest (Tier-1) and decrypted through the audited
boundary on read so the client can chart them. Logging a reading auto-advances
the matching due measurement reminder for that person+metric.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import uuid
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from pydantic_core import PydanticCustomError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.api.uploads import read_capped, reject_oversized_body, scan_uploads_if_warm
from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    OFFSET_MAX,
    CurrentUser,
    get_current_user,
    get_redis,
    note_foreign_refusal,
    refresh_current_user,
    require_family_access,
    require_family_member,
    require_locked_family_access,
    require_locked_family_member,
)
from app.models.annotation import MeasurementAnnotation
from app.models.audit import ActorType, AuditAction
from app.models.document import Document
from app.models.dose import DoseLog
from app.models.family import FamilyMember, Membership
from app.models.import_run import ImportRun
from app.models.measurement import (
    DAY_BUCKET_HOUR,
    GRAIN_DAY,
    ROLLUP_GRAINS,
    SOURCE_KIND_OBSERVATION,
    HealthDataSource,
    Measurement,
    MetricType,
    ObservationSource,
)
from app.models.metric_range import MetricRange
from app.realtime import (
    publish_change,
    publish_respelled_reminders,
    publish_search_change,
)
from app.schemas import (
    DoseLogCreate,
    DoseLogOut,
    HealthSourceCreate,
    HealthSourceOut,
    IdempotentReplayOut,
    ImportLimits,
    ImportPreviewOut,
    ImportRejection,
    ImportRunListOut,
    ImportRunOut,
    MeasurementAnnotationCreate,
    MeasurementAnnotationOut,
    MeasurementBatch,
    MeasurementBatchOut,
    MeasurementCreate,
    MeasurementCreateReplayOut,
    MeasurementImportResult,
    MeasurementIndexOut,
    MeasurementOut,
    MeasurementUpdate,
    MetricRangeFavorite,
    MetricRangeOut,
    MetricRangeUpsert,
    ParserErrorOut,
)
from app.schemas.measurement_reference import (
    MeasurementBatchRejectionOut,
    MeasurementReferenceOut,
    MeasurementRefusalResponse,
    MeasurementSchemaRejectionOut,
    MeasurementSchemaValidationResponse,
    MetricBoundsOut,
    measurement_refusal_from_errors,
    reject_measurement_canonical_fields,
)

# Re-export the existing names for consumers of app.api.measurement.
from app.schemas.measurement_summary import AgpSlot as AgpSlot
from app.schemas.measurement_summary import BandStat as BandStat
from app.schemas.measurement_summary import HistogramBin as HistogramBin
from app.schemas.measurement_summary import HourStat as HourStat
from app.schemas.measurement_summary import (
    MeasurementSummaryQueryRefusalResponse,
    MeasurementSummaryRefusalResponse,
    SeriesSummaryOut,
)
from app.schemas.measurement_summary import PairedSummary as PairedSummary
from app.schemas.measurement_summary import WeekdayStat as WeekdayStat
from app.schemas.measurement_window import MeasurementWindowErrorOut, MeasurementWindowErrorResponse
from app.schemas.read_budgets import (
    IMPORT_DEDUP_WINDOW_TOO_LARGE_MESSAGE,
    RAW_READING_CAP,
    ImportDedupWindowTooLargeOut,
    RawWindowTooLargeOut,
)
from app.schemas.recent_auth import BULK_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.tno_metadata import (
    custom_metric_lookup_values,
    hydrate_custom_metric_with_cipher,
    hydrate_custom_metrics,
    seal_custom_metric,
    show_custom_metric,
)
from app.services import measurement_units
from app.services.cost_admission import admit_latest_measurements, admit_measurement_index
from app.services.device_precedence import (
    CloudCoverage,
    cloud_coverage,
    cloud_covered,
    measurement_kind,
)
from app.services.health_import import (
    MAX_PARSE_ROWS,
    count_failed_rows,
)
from app.services.idempotency import (
    Replayed,
    form_endpoint,
    queue_endpoint,
    reserve,
    reserve_idempotent,
)
from app.services.import_issues import unreadable_warning
from app.services.integration_registry import integration_enabled_for
from app.services.malware import MalwareScanner, get_scanner
from app.services.measurement import (
    MeasurementDraft,
    MeasurementValue,
    Overwrite,
    RollupKey,
    _custom_key,
    _folds_custom_name,
    _rollup_payload_usable,
    _utc_us,
    affected_rollup_keys,
    canonical_custom_metric,
    create_annotation,
    create_dose,
    create_measurement,
    create_measurements_bulk,
    custom_metric_names,
    delete_chunk_reading,
    delete_source_chunks,
    find_chunk_for_reading,
    find_held_copies,
    find_keyless_duplicate,
    find_overwrite_measurements,
    lacks_keys_to_replace,
    latest_per_series,
    list_daily_rollups,
    list_measurements,
    lock_rollup_families,
    measurement_computation,
    measurement_writer_source,
    mirror_rollup_keys,
    overwrite_chunk_readings,
    rebuild_sealed_rollups,
    recompute_rollups,
    refresh_mirror_rollups,
    require_keys_to_replace,
    retire_sealed_mirror_series,
    retire_sealed_series,
    rollup_coverage,
    rollup_key,
    rollup_stats,
    stored_already,
    stored_custom_name,
    stored_spelling,
    update_measurement_value,
)
from app.services.measurement_compaction import pack_on_read
from app.services.measurement_export import build_measurements_csv
from app.services.measurement_import import (
    ImportDedupWindowTooLarge,
    commit_import,
    existing_reading_keys,
    mark_import_run_failed,
    plan_import,
    safe_import_messages,
    stage_import,
)
from app.services.measurement_index import measurement_index
from app.services.measurement_summary import (
    BandRequest,
    MeasurementThresholdUnitInvalid,
    canonical_thresholds,
    summarise_series,
)
from app.services.measurement_units import (
    METRIC_BOUNDS,
    canonical_unit,
    measurement_registry_descriptor,
    within_soft_bounds,
)
from app.services.measurement_window import (
    MeasurementWindow,
    MeasurementWindowInvalid,
    parse_measurement_window,
)
from app.services.members import get_member
from app.services.output_encoding import content_disposition
from app.services.parser_algorithms import health_reservation, parse_health_isolated
from app.services.parser_limits import STOP_WARNING, TAIL_WARNING
from app.services.private_egress import source_predicate
from app.services.profile_sync import (
    CopiedInstants,
    backfill_user_measurements,
    copied_instants,
    leave_copies,
    lock_measurement_families,
    lock_profile_families,
    mirror_measurement,
    mirror_measurements_bulk,
    profile_source_family_ids,
    require_profile_source_write,
    undeletable_copies,
    unwritable_copies,
)
from app.services.questionnaire_catalog import urgent_medical_resources_for
from app.services.ratelimit import rate_limit
from app.services.recent_auth import admit_bulk_egress, admitted_response
from app.services.upload_authority import (
    UploadAuthority,
    recheck_session_upload_authority,
    release_upload_authority,
)
from parser_runner.algorithms import HEALTH_FORMATS, HealthResult
from parser_runner.contract import ParserCode, ParserFailure

log = logging.getLogger("app.measurement")


async def _reject_measurement_canonical_fields(request: Request) -> None:
    """Inspect request fields before validation/replay, never uploaded file contents."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    is_form = content_type in {"multipart/form-data", "application/x-www-form-urlencoded"}
    try:
        if is_form and request._form is not None:
            # FastAPI has already parsed forms; the stream is consumed, but form() is cached.
            reject_measurement_canonical_fields(dict(await request.form()))
        else:
            # JSON routes cache the body even with false form headers; commit caps it below.
            if (await request.body()).lstrip().startswith((b"{", b"[")):
                try:
                    body = await request.json()
                except ValueError:
                    pass
                else:
                    reject_measurement_canonical_fields(body)
            if is_form:
                reject_measurement_canonical_fields(dict(await request.form()))
    except PydanticCustomError as exc:
        raise RequestValidationError(
            [{"type": exc.type, "loc": ("body",), "msg": exc.message()}]
        ) from None


async def _reject_measurement_import_commit_fields(request: Request) -> None:
    """Bound the body-free commit's optional fields before inspection or replay."""
    # Unlike the two form routes, FastAPI has not read this body. Its middleware cap is
    # the JSON limit, so retain the import preflight's own file cap + 1 MiB allowance.
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    reject_oversized_body(request, max_bytes)
    body_cap = max_bytes + (1 << 20)
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > body_cap:
            raise HTTPException(413, "file exceeds the upload size limit")
        chunks.append(chunk)
    request._body = b"".join(chunks)
    await _reject_measurement_canonical_fields(request)


router = APIRouter(prefix="/families/{family_id}", tags=["measurements"])

# Plausibility bounds aren't family data — they're a property of the metric, so they hang
# off the root rather than under /families/{id}.
bounds_router = APIRouter(tags=["measurements"])


@bounds_router.get("/measurement-reference", response_model=MeasurementReferenceOut)
async def get_measurement_reference(
    response: Response, current: CurrentUser = Depends(get_current_user)
) -> MeasurementReferenceOut:
    response.headers["Cache-Control"] = "no-store"
    return MeasurementReferenceOut(
        **measurement_registry_descriptor(),
        urgent_resources=urgent_medical_resources_for(current.user.country),
    )


@bounds_router.get("/measurement-bounds", response_model=list[MetricBoundsOut])
async def get_measurement_bounds(
    current: CurrentUser = Depends(get_current_user),
) -> list[MetricBoundsOut]:
    """The per-metric plausibility bounds every client validates against.

    Published rather than duplicated so web, Android and iOS can't drift from the server's
    own limits — a bound the client enforces but the server doesn't (or vice versa) is how
    an ingress hole opens.
    """
    return [
        MetricBoundsOut(
            metric_type=metric,
            unit=canonical_unit(metric),
            hard_min=b.hard_min,
            hard_max=b.hard_max,
            soft_min=b.soft_min,
            soft_max=b.soft_max,
            value2_hard_min=b.value2_hard_min,
            value2_hard_max=b.value2_hard_max,
        )
        for metric, b in sorted(METRIC_BOUNDS.items(), key=lambda kv: kv[0].value)
    ]


def _today() -> datetime.date:
    return datetime.datetime.now(tz=datetime.UTC).date()


async def _bump_source(
    session: AsyncSession, family_id: uuid.UUID, source_id: uuid.UUID | None, n: int
) -> None:
    """Record a sync against a registered source (last_synced_at + count)."""
    if source_id is None:
        return
    src = await session.get(HealthDataSource, source_id)
    if src is not None and src.family_id == family_id:
        src.last_synced_at = datetime.datetime.now(tz=datetime.UTC)
        src.reading_count += n


async def _source_labels(
    session: AsyncSession, family_id: uuid.UUID, source_ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, str]:
    """Resolve registered-source ids → their friendly labels, for per-row provenance."""
    ids = {sid for sid in source_ids if sid is not None}
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(HealthDataSource.id, HealthDataSource.label).where(
                HealthDataSource.family_id == family_id, HealthDataSource.id.in_(ids)
            )
        )
    ).all()
    return {sid: label for sid, label in rows}


async def publish_member_families(
    session: AsyncSession,
    redis,
    user_id: uuid.UUID | None,
    resource: str,
    *,
    skip: uuid.UUID | None = None,
) -> None:
    """Publish each committed mirror destination once, using the writer's receipt."""
    if user_id is None:
        return
    for fid in sorted(session.info.pop("profile_mirror_families", set())):
        if fid != skip:
            await publish_change(redis, fid, resource)


def _out(
    measurement: Measurement,
    reading: MeasurementValue,
    source_label: str | None = None,
) -> MeasurementOut:
    return MeasurementOut(
        id=measurement.id,
        member_id=measurement.member_id,
        metric_type=measurement.metric_type,
        unit=measurement.unit,
        measured_at=measurement.measured_at,
        original_unit=measurement_units.measurement_original_unit(
            measurement.metric_type, measurement.unit, measurement.original_unit
        ),
        canonical_value=reading.canonical_value,
        canonical_value2=reading.canonical_value2,
        canonical_unit=reading.canonical_unit,
        canonical_status=reading.canonical_status,
        canonical_version=reading.canonical_version,
        value=reading.value,
        value2=reading.value2,
        notes=reading.notes,
        source=measurement.source,
        source_id=measurement.source_id,
        source_label=source_label,
        source_app=measurement.source_app,
        document_id=measurement.document_id,
        custom_metric=measurement.custom_metric,
    )


async def _source_document(
    session: AsyncSession, family_id: uuid.UUID, req: MeasurementCreate, current: CurrentUser
) -> uuid.UUID | None:
    """The document to link the reading to. One that is gone gives no link, as if it had been
    deleted after the save: a phone may send a reading long after its document was deleted, and
    the reading must not be lost. For an API token a private document is gone too. Another
    person's document is refused."""
    if req.document_id is None:
        return None
    stmt = select(Document.member_id).where(
        Document.id == req.document_id, Document.family_id == family_id
    )
    if current.scopes is not None:
        stmt = stmt.where(source_predicate("documents", family_id=family_id, check_scan=False))
    found = (await session.execute(stmt)).first()
    if found is None:
        return None
    if found.member_id != req.member_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "linked document not found")
    return req.document_id


def _may_read_measurements(current: CurrentUser) -> bool:
    return current.scopes is None or "measurements:read" in current.scopes


async def _held_copies(
    session: AsyncSession,
    family_id: uuid.UUID,
    items: list[tuple[list[Measurement], MeasurementDraft]],
    current: CurrentUser,
) -> list[Measurement | None]:
    """``find_held_copies`` for a caller that may read measurements. Its answer tells whether the
    value sent equals the stored one, so for an API token that may only write nothing is compared
    and the overwrite goes ahead."""
    if not _may_read_measurements(current):
        return [None] * len(items)
    return await find_held_copies(
        session, family_id=family_id, items=items, principal=current.principal
    )


async def _retire_writable_copies(
    session: AsyncSession, primaries: set[uuid.UUID], unwritable: dict[uuid.UUID, uuid.UUID]
) -> dict[uuid.UUID, set[RollupKey]]:
    """Delete the copies of ``primaries`` except the ``unwritable`` ones, and return the rollup
    buckets they were in, by unit. Every unit here is locked: the caller may write to it."""
    copies = list(
        await session.scalars(
            select(Measurement).where(
                Measurement.origin_id.in_(primaries), Measurement.id.not_in(unwritable)
            )
        )
    )
    if not copies:
        return {}
    ids = [c.id for c in copies]
    keys = await mirror_rollup_keys(session, ids, own=True)
    for c in copies:
        await retire_sealed_series(
            session, c.family_id, [(c.member_id, c.metric_type, c.measured_at)]
        )
    await session.execute(delete(Measurement).where(Measurement.id.in_(ids)))
    return keys


async def _keep_in_place(
    session: AsyncSession,
    family_id: uuid.UUID,
    kept: list[tuple[Measurement, datetime.datetime]],
    unwritable: dict[uuid.UUID, uuid.UUID],
    old_mirrors: dict[uuid.UUID, set[RollupKey]],
) -> CopiedInstants:
    """Before ``create_measurements_bulk`` edits these readings where they are (each with its new
    time): their ``unwritable`` copies stay as they are, and the others are deleted to be made
    again from the new value. Returns the ``copied_instants`` and adds to ``old_mirrors``."""
    ids = {m.id for m, _ in kept}
    copied = await copied_instants(session, ids)
    for fid, keys in (await _retire_writable_copies(session, ids, unwritable)).items():
        old_mirrors.setdefault(fid, set()).update(keys)
    await retire_sealed_series(
        session,
        family_id,
        [(m.member_id, m.metric_type, t) for m, new_at in kept for t in (m.measured_at, new_at)],
    )
    return copied


async def _refresh_replaced_mirrors(
    session: AsyncSession,
    old: dict[uuid.UUID, set[RollupKey]],
    created: list[uuid.UUID],
    current: CurrentUser,
    *,
    own: bool = False,
) -> None:
    """An overwrite deleted the ``old`` mirrors and wrote new ones, which refreshed their own
    buckets. Refresh the rest: a mirror edited since, or left behind by an edit of its original,
    sat in another day. Its family is locked already, because only mirrors the caller may write to
    are deleted (``unwritable_copies``). ``own``: the same for the readings themselves, when a
    day's total moved."""
    if old:
        new = await mirror_rollup_keys(session, created, own=own)
        await refresh_mirror_rollups(
            session,
            {fid: keys - new.get(fid, set()) for fid, keys in old.items()},
            current.principal,
        )
        session.info.setdefault("profile_mirror_families", set()).update(old)


async def _require_profile_write(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await refresh_current_user(session, current)
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    return current


async def _require_profile_import(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    # Deny unavailable authority before parsing; freeze and revalidate only after
    # external parser work so no family crypto lock crosses that phase.
    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    try:
        await require_target_policy(
            session,
            PolicyActor(current.user_id),
            family_id,
            "integration_file_import",
            PolicyAction("execute", "integration"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    return current


@router.post(
    "/measurements",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_description="Original create result or previously committed acknowledgement",
    response_model=MeasurementOut | MeasurementCreateReplayOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        201: {"description": "Created measurement or acknowledgement of the original keyed create"},
        422: {
            "model": MeasurementRefusalResponse | MeasurementSchemaValidationResponse,
            "description": "Measurement refused or failed validation",
        },
    },
)
async def log_measurement(
    family_id: uuid.UUID,
    req: MeasurementCreate,
    request: Request,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            description="Optional create key; 8–64 ASCII letters, digits, underscores or hyphens. "
            "Invalid keys are ignored. Retry the same key and request to acknowledge "
            "the original create.",
        ),
    ] = None,
    current: CurrentUser = Depends(_require_profile_write),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeasurementOut | MeasurementCreateReplayOut:
    from app.security.grant_context import (
        accept_background_write,
        keyless_write_permitted,
        vault_locked_exception,
    )

    # A keyless write is taken only from a request that says so (the background-write marker).
    accept_background_write(family_id)
    # Keyless writes may only ADD: without this family's keys an overwrite degrades to
    # add-only with a Tier-0 dedup below and never deletes a stored reading.
    keyless = await lacks_keys_to_replace(session, family_id)
    if req.overwrite and keyless and not keyless_write_permitted():
        raise vault_locked_exception(family_id=family_id)
    # Offline-replay dedup: a replayed Idempotency-Key
    # answers with the original create's id instead of double-logging. Reserved BEFORE the
    # create so the receipt commits with the reading: a replay racing a still-running
    # original waits on the key instead of finding no receipt and logging it again.
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    reservation = await reserve_idempotent(
        session,
        request,
        current.user_id,
        queue_endpoint("measurement", family_id),
        subject={Measurement.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation  # type: ignore[return-value]
    member = await get_member(session, family_id, req.member_id)
    await lock_measurement_families(
        session,
        family_id=family_id,
        user_id=member.user_id if member.user_id == current.user.id else None,
    )

    # After the family lock, so the document can't be deleted before the reading is stored.
    document_id = await _source_document(session, family_id, req, current)

    measured_at = req.measured_at or datetime.datetime.now(tz=datetime.UTC)
    reading = MeasurementValue(value=req.value, value2=req.value2, notes=req.notes)
    # A typed series name takes its stored spelling before the overwrite looks for the reading
    # it replaces, as create_measurement does before storing it.
    custom_metric = req.custom_metric
    typed_name: str | None = None
    if custom_metric and _folds_custom_name(req.metric_type, req.source, None):
        typed_name = custom_metric
        custom_metric = await canonical_custom_metric(
            session, family_id, req.member_id, typed_name, current.principal
        )
    draft = MeasurementDraft(
        member_id=req.member_id,
        metric_type=req.metric_type,
        unit=req.unit,
        measured_at=measured_at,
        reading=reading,
        source=req.source,
        source_app=req.source_app,
        custom_metric=custom_metric,
    )
    held: Measurement | None = None
    old_mirrors: dict[uuid.UUID, set[RollupKey]] = {}
    replaced_copies: CopiedInstants = set()
    kept: Measurement | None = None
    if req.overwrite and keyless:
        # A reading already there is acknowledged, not replaced: a changed value waits for a
        # keyed write. Only a reading this same login wrote matches (``written_by_user_id``,
        # stamped by the server — ``source``/``source_app`` alone come from the body and are
        # guessable), so the stored id it answers with is always the caller's own row.
        existing = await find_keyless_duplicate(
            session,
            family_id=family_id,
            writer_user_id=current.user_id,
            draft=draft,
        )
        if existing is not None:
            if reservation is not None:
                reservation.resource_id = existing
            await session.commit()
            return MeasurementCreateReplayOut(id=existing, idempotent_replay=True)
    # Re-import overwrite: drop an existing reading at the same (member, metric, time) so a
    # document re-parse replaces rather than duplicates. A copy mirrored from another unit
    # that already holds this reading stays: replacing it would mirror a duplicate back there.
    elif req.overwrite:
        [replacing] = await find_overwrite_measurements(
            session,
            family_id=family_id,
            overwrites=[
                Overwrite(
                    member_id=req.member_id,
                    metric_type=req.metric_type,
                    custom_metric=custom_metric,
                    measured_at=measured_at,
                    typed_name=typed_name,
                )
            ],
            principal=current.principal,
        )
        if typed_name and replacing:
            draft.custom_metric = stored_custom_name(replacing[0])
        [held] = await _held_copies(session, family_id, [(replacing, draft)], current)
        if held is not None:
            replacing = []
        # As in a batch: a reading with a copy that must stay is edited where it is.
        unwritable = await unwritable_copies(
            session, primaries=replacing, acting_user_id=current.user_id
        )
        kept = next((m for m in replacing if m.id in unwritable.values()), None)
        replacing = [m for m in replacing if m is not kept]
        if kept is not None:
            await leave_copies(
                session,
                await undeletable_copies(
                    session, primaries=replacing, acting_user_id=current.user_id
                ),
            )
        if replacing:
            await retire_sealed_series(
                session, family_id, [(r.member_id, r.metric_type, r.measured_at) for r in replacing]
            )
            await retire_sealed_mirror_series(session, [r.id for r in replacing])
            old_mirrors = await mirror_rollup_keys(session, [r.id for r in replacing])
            replaced_copies = await copied_instants(session, [r.id for r in replacing])
            await session.execute(
                delete(Measurement).where(Measurement.id.in_([r.id for r in replacing]))
            )
        if kept is not None:
            replaced_copies |= await _keep_in_place(
                session, family_id, [(kept, measured_at)], unwritable, old_mirrors
            )
    if held is not None:
        measurement = held
        if document_id is not None:
            held.document_id = document_id
    else:
        if kept is not None:
            [measurement] = await create_measurements_bulk(
                session,
                family_id=family_id,
                drafts=[draft],
                principal=current.principal,
                names_resolved=True,
                in_place={0: kept},
            )
            measurement.document_id = document_id
        else:
            measurement = await create_measurement(
                session,
                family_id=family_id,
                member_id=req.member_id,
                metric_type=req.metric_type,
                unit=req.unit,
                measured_at=measured_at,
                reading=reading,
                principal=current.principal,
                source=req.source,
                source_app=req.source_app,
                document_id=document_id,
                custom_metric=draft.custom_metric,
                name_resolved=True,
            )
        # Mirror into this person's selves in their other units (only the person's
        # own readings propagate, and only to units they belong to — see profile_sync).
        await mirror_measurement(
            session,
            primary=measurement,
            member=member,
            principal=current.principal,
            reading=reading,
            acting_user_id=current.user_id,
            replaced=replaced_copies,
        )
        await _refresh_replaced_mirrors(session, old_mirrors, [measurement.id], current)
    if reservation is not None:
        reservation.resource_id = measurement.id
    await session.commit()
    if typed_name:  # maybe a new series, which the next search must find
        await publish_search_change(redis, family_id)
    await publish_change(redis, family_id, "measurements")
    # Logging a reading can satisfy a measurement reminder for the day (decoupled
    # model — doneness is computed from readings), so refresh the bell.
    await publish_change(redis, family_id, "notifications")
    await publish_respelled_reminders(session, redis, family_id)
    await publish_member_families(session, redis, current.user_id, "measurements", skip=family_id)
    return _out(measurement, reading)


@router.post(
    "/measurements/batch",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_model=MeasurementBatchOut | list[MeasurementOut],
    status_code=status.HTTP_201_CREATED,
    responses={
        422: {
            "model": MeasurementSchemaValidationResponse,
            "description": "Invalid fields or supplied server-derived fields",
        }
    },
)
async def batch_log_measurements(
    family_id: uuid.UUID,
    req: MeasurementBatch,
    # Annotated, never `= Query(default=False)`: app/api/v1/measurements.py calls this function
    # directly, where a Query() default is a truthy FieldInfo.
    report_skipped_cloud: Annotated[bool, Query()] = False,
    report_rejections: Annotated[bool, Query()] = False,
    current: CurrentUser = Depends(_require_profile_write),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeasurementBatchOut | list[MeasurementOut]:
    """Bulk ingest — the integration seam for device/wearable/health-platform
    sync (CGM, step counters, Apple/Google Health). Each reading is encrypted
    like a manual one; ``source`` defaults to ``device`` but per-reading source
    wins. Member ids are validated against this unit. The whole batch is stored
    through ONE boundary open + ONE flush + ONE aggregated audit row (see
    ``create_measurements_bulk``) — not per-row."""
    from app.security.grant_context import (
        accept_background_write,
        keyless_write_permitted,
        vault_locked_exception,
    )

    # The answer tells which readings are stored, whoever sent them.
    if req.keep_stored and not _may_read_measurements(current):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "keep_stored needs measurements:read")
    # A keyless write is taken only from a request that says so (the background-write marker).
    accept_background_write(family_id)
    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    if req.keep_stored and await lacks_keys_to_replace(session, family_id):
        raise vault_locked_exception(family_id=family_id)
    # req.source_id lands on EVERY draft below (and is passed to _bump_source). Two
    # different cases hide behind "the source doesn't resolve" and they get different
    # treatment — do not collapse them back together:
    #   - belongs to ANOTHER family: the real IDOR (a caller probing/reusing someone else's
    #     source id). Stays a 404.
    #   - doesn't exist at all: not an attack, just a deleted row. Both mobile clients cache
    #     their registered source id FOREVER and never revalidate it (Android
    #     DossierMDRepository.kt ensureSource/ensureCgmSource, iOS
    #     DossierMDRepository.swift the same), and `DELETE /health-sources/{id}` is a hard
    #     delete reachable from the web Import data page. 404ing here would permanently brick
    #     that device's sync the moment anyone deletes the source it's pinned to — every
    #     future batch would hit the same dead id forever. So an unknown source id is treated
    #     as "no source": the batch proceeds and every draft below gets source_id=None
    #     (never a dangling FK), exactly like the pre-branch code with no source_id at all.
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    effective_source_id = None
    if req.source_id is not None:
        src = await session.get(HealthDataSource, req.source_id)
        if src is not None and src.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
        if src is not None:
            effective_source_id = req.source_id

    members = {
        m.id: m
        for m in (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.erasure_requested_at.is_(None),
                )
            )
        ).scalars()
    }
    drafts: list[MeasurementDraft] = []
    draft_members: list[FamilyMember] = []
    draft_overwrites: list[bool] = []
    raw_overwrites: list[MeasurementDraft] = []
    # In-batch overwrite guard: corrections replace only the same writer (source family + origin),
    # matching the persisted delete. Equal facts from distinct uncovered writers both remain.
    draft_by_key: dict[
        tuple[
            uuid.UUID,
            MetricType,
            str | None,
            int | datetime.date,
            ObservationSource,
            str | None,
        ],
        list[int],
    ] = {}
    superseded: set[int] = set()
    # Typed series names: each member's spellings on file (plus the new ones in this batch), and
    # the names sent before they took one of them, by overwrite and by series and instant.
    spellings: dict[uuid.UUID, set[str]] = {}
    sent_names: dict[int, str] = {}
    sent_spellings: dict[tuple[uuid.UUID, str, int], set[str]] = {}
    skipped = 0
    skipped_cloud = 0
    skipped_stored = 0
    coverage_by_member: dict[uuid.UUID, dict[str, CloudCoverage]] = {}
    rejected: list[MeasurementBatchRejectionOut] = []
    for index, raw in enumerate(req.measurements):
        # Validate each reading individually so one bad row (e.g. a future timestamp from
        # device clock skew, or an unknown metric) is skipped, not a 422 for the whole sync.
        try:
            item = MeasurementCreate.model_validate(raw, context={"measurement_ingest": True})
        except ValidationError as exc:
            skipped += 1
            detail = measurement_refusal_from_errors(exc.errors())
            if detail is None:
                detail = MeasurementSchemaRejectionOut(
                    loc=list(exc.errors()[0]["loc"]), message="Invalid measurement fields"
                ).model_dump()
            rejected.append(MeasurementBatchRejectionOut(index=index, detail=detail))
            log.warning("batch: skipping invalid reading index=%d code=%s", index, detail["code"])
            continue
        member = members.get(item.member_id)
        if member is None:
            # Unknown member → skip this reading rather than failing the batch.
            skipped += 1
            rejected.append(
                MeasurementBatchRejectionOut(
                    index=index,
                    detail=MeasurementSchemaRejectionOut(
                        loc=["member_id"], message="Member is not in this unit"
                    ),
                )
            )
            log.warning("batch: skipping invalid member index=%d", index)
            continue
        measured_at = item.measured_at or datetime.datetime.now(tz=datetime.UTC)
        # An omitted per-row source inherits the batch source; an explicit one (manual included)
        # is kept. The old "manual means unset" guess turned explicit manual rows into health_app.
        effective_source = item.source if "source" in item.model_fields_set else req.source
        # Cloud precedence: dropped BEFORE the draft, so a covered row never reaches the overwrite
        # delete, encryption, mirroring or create.
        if effective_source == ObservationSource.health_app and item.source_app is not None:
            if item.member_id not in coverage_by_member:
                coverage_by_member[item.member_id] = await cloud_coverage(
                    session, family_id=family_id, member_id=item.member_id
                )
            if cloud_covered(
                coverage_by_member[item.member_id],
                source_app=item.source_app,
                kind=measurement_kind(item.metric_type, item.custom_metric),
                at=measured_at,
            ):
                skipped_cloud += 1
                continue
        # A typed series name takes its stored spelling (or the first one in this batch) before
        # it is matched against other readings. A device's name is matched exactly as sent.
        custom_metric = item.custom_metric
        typed = bool(custom_metric) and _folds_custom_name(item.metric_type, effective_source, None)
        if custom_metric and typed:
            at = (item.member_id, _custom_key(custom_metric), _utc_us(measured_at))
            sent_spellings.setdefault(at, set()).add(custom_metric.strip())
        if custom_metric and typed:
            if item.member_id not in spellings:
                spellings[item.member_id] = set(
                    await custom_metric_names(
                        session, family_id, item.member_id, current.principal, reminders=True
                    )
                )
            custom_metric = stored_spelling(spellings[item.member_id], custom_metric)
            spellings[item.member_id].add(custom_metric)
        draft = MeasurementDraft(
            member_id=item.member_id,
            metric_type=item.metric_type,
            unit=item.unit,
            measured_at=measured_at,
            reading=MeasurementValue(value=item.value, value2=item.value2, notes=item.notes),
            source=effective_source,
            source_id=effective_source_id,
            source_app=item.source_app,
            custom_metric=custom_metric,
            total_day=item.total_day,
        )
        if item.overwrite:
            raw_overwrites.append(draft)
            if typed and item.custom_metric:
                sent_names[id(draft)] = item.custom_metric
        key = (
            item.member_id,
            item.metric_type,
            draft.custom_metric,
            item.total_day or _utc_us(measured_at),
            measurement_writer_source(draft.source),
            draft.source_app,
        )
        if (item.overwrite or req.keep_stored) and key in draft_by_key:
            # It replaces every reading this batch already has there, not only the last one.
            *earlier, idx = draft_by_key[key]
            superseded.update(earlier)
            draft_by_key[key] = [idx]
            drafts[idx] = draft
            draft_members[idx] = member
            draft_overwrites[idx] |= item.overwrite
        else:
            draft_by_key.setdefault(key, []).append(len(drafts))
            drafts.append(draft)
            draft_members.append(member)
            draft_overwrites.append(item.overwrite)
    drafts = [d for i, d in enumerate(drafts) if i not in superseded]
    draft_members = [m for i, m in enumerate(draft_members) if i not in superseded]
    draft_overwrites = [o for i, o in enumerate(draft_overwrites) if i not in superseded]
    if req.keep_stored:
        adding = [i for i, overwrite in enumerate(draft_overwrites) if not overwrite]
        known = await stored_already(
            session,
            family_id=family_id,
            drafts=[drafts[i] for i in adding],
            principal=current.principal,
        )
        left_out = {i for i, stored in zip(adding, known, strict=True) if stored}
        skipped_stored = len(left_out)
        drafts = [d for i, d in enumerate(drafts) if i not in left_out]
        draft_members = [m for i, m in enumerate(draft_members) if i not in left_out]
        draft_overwrites = [o for i, o in enumerate(draft_overwrites) if i not in left_out]
    if any(draft_overwrites) and await lacks_keys_to_replace(session, family_id):
        # Without the marker the caller asked to replace, so it must learn that nothing was: a
        # phone keeps the reading (a day's fuller total) for a sync that has the keys.
        if not keyless_write_permitted():
            raise vault_locked_exception(family_id=family_id)
        # Keyless writes may only ADD (phones send overwrite on every background sync as a
        # "do not duplicate" signal): an overwrite draft whose reading is already stored is
        # skipped, never replaced — a changed value waits for a keyed sync — and the rest are
        # added. Nothing is deleted (overwrite_chunk_readings refuses deletion without keys).
        kept = [
            i
            for i, d in enumerate(drafts)
            if not draft_overwrites[i]
            or await find_keyless_duplicate(
                session, family_id=family_id, draft=d, writer_user_id=current.user_id
            )
            is None
        ]
        skipped_stored = len(drafts) - len(kept)
        if skipped_stored:
            log.info("batch: keyless overwrite skipped %d stored reading(s)", skipped_stored)
        drafts = [drafts[i] for i in kept]
        draft_members = [draft_members[i] for i in kept]
        draft_overwrites = [False] * len(drafts)
        raw_overwrites = []
    if raw_overwrites:
        # Crypto precedes rollup-state locks, as in compaction/repair/rebuild.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    await lock_measurement_families(
        session,
        family_id=family_id,
        user_id=current.user.id
        if any(m.user_id == current.user.id for m in draft_members)
        else None,
    )
    # Only the matched rows are deleted (overwrite_chunk_readings), and each is checked here:
    # another writer's untouched mirror must not prevent this write.
    lookups: list[Overwrite] = []
    for draft in raw_overwrites:
        # A name sent in two spellings for one instant is not folded any further: which stored
        # series each spelling meant is a guess, so both match only the name they resolved to.
        typed_name = sent_names.get(id(draft))
        if typed_name:
            at = (draft.member_id, _custom_key(typed_name), _utc_us(draft.measured_at))
            if len(sent_spellings[at]) > 1:
                typed_name = None
        lookups.append(
            Overwrite(
                member_id=draft.member_id,
                metric_type=draft.metric_type,
                custom_metric=draft.custom_metric,
                measured_at=draft.measured_at,
                writer_source=measurement_writer_source(draft.source),
                source_app=draft.source_app,
                typed_name=typed_name,
                total_day=draft.total_day,
            )
        )
    found = await find_overwrite_measurements(
        session, family_id=family_id, overwrites=lookups, principal=current.principal
    )
    matches: dict[int, list[Measurement]] = {}
    for draft, lookup, replacing in zip(raw_overwrites, lookups, found, strict=True):
        if lookup.typed_name and replacing:
            draft.custom_metric = stored_custom_name(replacing[0])
        matches[id(draft)] = replacing
    # A reading with a copy in a unit this person can't write to is edited where it is, like an
    # edit by hand: replacing it would delete that copy, and refusing it would stop a phone's
    # whole sync, on every run.
    unwritable = await unwritable_copies(
        session,
        primaries=[m for rows in matches.values() for m in rows],
        acting_user_id=current.user_id,
    )
    undeletable = set(unwritable.values())
    # A copy mirrored from another unit that already holds the reading stays, and the reading
    # is not stored again: that would mirror a duplicate back to the other unit.
    held = await _held_copies(
        session, family_id, [(matches.get(id(d), []), d) for d in drafts], current
    )
    answers = [
        _out(m, d.reading) if m is not None else None for m, d in zip(held, drafts, strict=True)
    ]
    new = [i for i, m in enumerate(held) if m is None]
    held_ids = {m.id for m in held if m is not None}
    held_drafts = {id(d) for m, d in zip(held, drafts, strict=True) if m is not None}
    in_place: dict[int, Measurement] = {}  # by position in `new`
    edited: set[uuid.UUID] = set()
    for n, i in enumerate(new):
        for m in matches.get(id(drafts[i]), []):
            if m.id in undeletable and m.id not in edited:
                in_place[n] = m
                edited.add(m.id)
                break
    # Every validated overwrite's match goes, including a superseded in-batch draft's.
    replaced = {
        m.id: m
        for draft_id, rows in matches.items()
        for m in rows
        if m.id not in held_ids
        and m.id not in edited
        # Beside a held total, one left behind for the same day would add to the day's sum.
        and (draft_id not in held_drafts or (m.left_at and m.total_day))
    }
    if unwritable:
        await leave_copies(
            session,
            await undeletable_copies(
                session, primaries=list(replaced.values()), acting_user_id=current.user_id
            ),
        )
    old_mirrors = await mirror_rollup_keys(session, replaced) if replaced else {}
    replaced_copies = await copied_instants(session, replaced) if replaced else set()
    if in_place:
        replaced_copies |= await _keep_in_place(
            session,
            family_id,
            [(m, drafts[new[n]].measured_at) for n, m in in_place.items()],
            unwritable,
            old_mirrors,
        )
    # Only a day's total can replace a reading of another instant, so of another UTC day.
    old_buckets = (
        await mirror_rollup_keys(session, replaced, own=True)
        if replaced and any(d.total_day for d in raw_overwrites)
        else {}
    )
    async with overwrite_chunk_readings(
        session,
        family_id=family_id,
        drafts=[drafts[i] for i in new],
        overwrites=[draft_overwrites[i] for i in new],
        raw_overwrites=[
            d for d in raw_overwrites if held_ids.isdisjoint(m.id for m in matches[id(d)])
        ],
        replaced=list(replaced.values()),
        held=[d for d, m in zip(drafts, held, strict=True) if m is not None],
        principal=current.principal,
    ) as cipher:
        rows = await create_measurements_bulk(
            session,
            family_id=family_id,
            drafts=[drafts[i] for i in new],
            write_mode="ingest",
            principal=current.principal,
            cipher=cipher,
            names_resolved=True,
            in_place=in_place,
        )
    for i, m in zip(new, rows, strict=True):
        answers[i] = _out(m, drafts[i].reading)
    out = [a for a in answers if a is not None]
    # Mirror into this person's selves in their other units — batched: one sibling
    # lookup for the whole batch, one boundary open per target family.
    await mirror_measurements_bulk(
        session,
        primaries=[
            (m, draft_members[i], drafts[i].reading) for i, m in zip(new, rows, strict=True)
        ],
        principal=current.principal,
        acting_user_id=current.user_id,
        replaced=replaced_copies,
    )
    await _refresh_replaced_mirrors(session, old_mirrors, [m.id for m in rows], current)
    await _refresh_replaced_mirrors(session, old_buckets, [m.id for m in rows], current, own=True)
    if skipped:
        log.warning("batch: imported %d reading(s), skipped %d invalid", len(out), skipped)
    await _bump_source(session, family_id, effective_source_id, len(out))
    await session.commit()
    await publish_change(redis, family_id, "measurements")
    await publish_respelled_reminders(session, redis, family_id)
    await publish_member_families(session, redis, current.user_id, "measurements", skip=family_id)
    if report_skipped_cloud or report_rejections:
        return MeasurementBatchOut(
            measurements=out,
            skipped_cloud=skipped_cloud,
            skipped_invalid=skipped,
            skipped_stored=skipped_stored,
            rejected=rejected,
        )
    return out


_WINDOW_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": MeasurementWindowErrorResponse,
        "description": "Invalid measurement dates or time zone",
    }
}

#: Raw reads: invalid window, or more than 100,000 candidate readings.
_RAW_WINDOW_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": MeasurementWindowErrorResponse | RawWindowTooLargeOut,
        "description": (
            "Invalid measurement dates or time zone, or the window holds more than 100,000 "
            "readings (raw_window_too_large): choose a shorter range or the hourly/daily views."
        ),
    }
}


def _import_dedup_refusal() -> HTTPException:
    """The file's span covers too much existing history for a COMPLETE duplicate
    check. Nothing is written; the caller has already rolled back."""
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        {
            "code": "import_dedup_window_too_large",
            "message": IMPORT_DEDUP_WINDOW_TOO_LARGE_MESSAGE,
            "max_readings": RAW_READING_CAP,
        },
    )


def _measurement_window(start: str | None, end: str | None, tz: str | None) -> MeasurementWindow:
    try:
        return parse_measurement_window(start, end, tz)
    except MeasurementWindowInvalid:
        raise HTTPException(422, MeasurementWindowErrorOut().model_dump()) from None


def _window_headers(window: MeasurementWindow) -> dict[str, str]:
    return {
        "X-Measurement-Time-Zone": window.tz,
        "X-Measurement-Time-Zone-Source": "default-utc" if window.assumed_utc else "explicit",
    }


@router.get("/measurements", response_model=list[MeasurementOut], responses=_RAW_WINDOW_RESPONSES)
async def get_measurements(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    custom_metric: str | None = Query(
        default=None,
        description="Narrow to one custom series (metric_type=other), so `limit` means the "
        "newest N of THAT series rather than of every custom series.",
    ),
    start: str | None = Query(
        default=None, description="ISO date or offset-bearing timestamp; start is inclusive."
    ),
    end: str | None = Query(
        default=None, description="ISO date (inclusive) or offset-bearing timestamp (exclusive)."
    ),
    limit: int | None = Query(
        default=None, ge=1, le=100000, description="Cap DB rows (most-recent N)."
    ),
    offset: int | None = Query(
        default=None,
        ge=0,
        le=OFFSET_MAX,
        description="Skip the newest N rows before applying `limit` — with `limit`, "
        "server-side pagination newest-first (page 2 is older data). Bounded so an "
        "absurd value is a 422, not a Postgres bigint-overflow 500.",
    ),
    max_points: int | None = Query(
        default=None,
        ge=10,
        le=5000,
        description="Downsample each metric series to ~this many points (LTTB) so long "
        "histories scale; omit for full resolution.",
    ),
    tz: str | None = Query(default=None, description="IANA zone for date bounds; defaults to UTC."),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MeasurementOut]:
    """Decrypted readings, ascending by time.

    **Default window: the last 90 days.** When `start`, `end` and `limit` are ALL
    absent, the server applies `start = now - 90 days` so an unbounded call never
    decrypts a whole multi-year history. Any explicit `start`/`end`/`limit` wins —
    pass a `start` far in the past for all-time history.
    """
    window = _measurement_window(start, end, tz)
    start_at, end_at = window.start, window.end_exclusive
    response.headers.update(_window_headers(window))
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    if start_at is None and end_at is None and limit is None:
        start_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=90)
    rows = await list_measurements(
        session,
        family_id,
        member_id,
        metric_type,
        current.principal,
        start=start_at,
        end=end_at,
        limit=limit,
        offset=offset,
        max_points=max_points,
        custom_metric=custom_metric,
    )
    labels = await _source_labels(session, family_id, {m.source_id for m, _ in rows})
    return [_out(m, reading, labels.get(m.source_id)) for m, reading in rows]


@router.get("/measurements/latest", response_model=list[MeasurementOut])
async def get_latest_measurements(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    active_days: int = Query(
        default=365,
        ge=1,
        le=3650,
        description="Only surface series with data in this many days.",
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> list[MeasurementOut]:
    """The newest reading of every active series, one decrypt per series.

    Pairs with `GET /measurements/daily` on a snapshot: a bucket draws the line but can
    never be the headline, because it has no reading identity or timestamp and cannot
    pair a systolic with its own diastolic. Ascending by `measured_at`; one entry per
    `(member_id, metric_type, custom_metric)`.
    """
    await admit_latest_measurements(redis, family_id)
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    rows = await latest_per_series(
        session, family_id, current.principal, member_id=member_id, active_days=active_days
    )
    labels = await _source_labels(session, family_id, {m.source_id for m, _ in rows})
    return [_out(m, reading, labels.get(m.source_id)) for m, reading in rows]


@router.get(
    "/measurements/index", response_model=MeasurementIndexOut, responses=_RAW_WINDOW_RESPONSES
)
async def get_measurement_index(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeasurementIndexOut:
    """One person's series over the last 90 days, without reading a dense series in full.

    Names every series, its first and newest readings, and the body measurements, all from one
    answer. A person with at most 1,000 readings in the window gets all of them (`complete`).
    """
    await admit_measurement_index(redis, family_id)
    await get_member(session, family_id, member_id, allow_missing=True)
    index = await measurement_index(
        session,
        family_id,
        member_id,
        current.principal,
        start=datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=90),
    )
    labels = await _source_labels(session, family_id, {m.source_id for m, _ in index.readings})
    return MeasurementIndexOut(
        complete=index.complete,
        readings=[_out(m, reading, labels.get(m.source_id)) for m, reading in index.readings],
    )


@router.get("/measurements/export.csv", responses={**_WINDOW_RESPONSES, **BULK_RESPONSES})
async def export_measurements_csv(
    family_id: uuid.UUID,
    request: Request,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    custom_metric: str | None = Query(
        default=None,
        description="Narrow to one custom series (metric_type=other), as GET /measurements "
        "does — so the table's custom-series filter exports that series alone.",
    ),
    source: ObservationSource | None = Query(
        default=None, description="Only readings from this source (matches the table's filter)."
    ),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    tz: str | None = Query(default=None, description="IANA zone for date bounds; defaults to UTC."),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    step_up_token: str | None = Header(default=None, alias="X-Step-Up-Token"),
) -> Response:
    """Full, decrypted CSV of a member's readings — the scale-safe replacement for the
    client-side table export (which could only ever write the rows paged into the browser).
    Built with CONSTANT server memory (keyset-paginated rows + exploded chunks into a spooled
    temp file) so a decades-long series can't OOM the API. Audited via the crypto boundary."""
    window = _measurement_window(start, end, tz)
    start_at, end_at = window.start, window.end_exclusive
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    await rate_limit(redis, f"measurecsv:user:{current.user.id}", limit=6, window_seconds=3600)
    grant = await admit_bulk_egress(
        session,
        redis,
        current,
        request,
        family_id,
        token=step_up_token,
        kind="measurement_csv",
    )
    # One snapshot across both stores: compaction between passes must not export both copies.
    # Auth already began a transaction, so end it before changing isolation (Postgres-only).
    # The caller still commits the audit row written by the boundary below.
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.commit()
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    spool = await build_measurements_csv(
        session,
        family_id=family_id,
        principal=current.principal,
        member_id=member_id,
        metric_type=metric_type,
        custom_metric=custom_metric,
        source=source,
        start=start_at,
        end=end_at,
    )
    try:
        await session.commit()  # the key_unwrap audit row from the export's boundary open
    except BaseException:
        spool.close()
        raise

    spool.seek(0, 2)
    size = spool.tell()
    spool.seek(0)

    def _iter():  # sync generator: Starlette iterates it in a threadpool
        while True:
            chunk = spool.read(1 << 20)
            if not chunk:
                break
            yield chunk

    response = StreamingResponse(
        _iter(),
        media_type="text/csv",
        headers={
            "content-disposition": content_disposition("measurements.csv"),
            "content-length": str(size),
            "cache-control": "no-store",
            **_window_headers(window),
        },
        background=BackgroundTask(spool.close),
    )

    return admitted_response(response, current, request, family_id, grant, kind="measurement_csv")


class MeasurementDailyOut(BaseModel):
    """One decrypted aggregate BUCKET for a metric series — the wide-window chart shape
    served from the rollup table so a wide view never decrypts raw rows.

    Every number here is EXACT for the bucket, never sampled: ``min``/``max`` are the
    true extremes (with ``min_at``/``max_at`` saying when they happened), so a chart can
    draw the bucket as a real range band. ``mean`` is the representative value.
    ``grain`` says which resolution this is — ``day`` or ``hour`` — and clients MUST
    label a bucketed chart as such rather than passing it off as a reading-level line.
    ``value2_*`` mirror the second value (BP diastolic).
    """

    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None = None
    day: datetime.date
    grain: str = GRAIN_DAY
    # -1 for a whole-day bucket; 0-23 for an hour bucket (UTC).
    hour: int = DAY_BUCKET_HOUR
    count: int
    n_total: int = 0
    excluded_unconvertible: int = 0
    canonical_version: int | None = None
    unavailable_reason: str | None = None
    input_units: dict[str, int] = Field(default_factory=dict)
    original_units: dict[str, int] = Field(default_factory=dict)
    mean: float | None = None
    min: float | None = None
    max: float | None = None
    first: float | None = None
    last: float | None = None
    total: float | None = None
    sd: float | None = None
    sd_sample: float | None = None
    min_at: datetime.datetime | None = None
    max_at: datetime.datetime | None = None
    # The bucket's modal unit, and whether it mixed units at all. A bucket that mixed
    # lb and kg must NOT be unit-converted by the client — averaging across units is
    # meaningless, so `mixed_units` is a signal to fall back to raw for that series.
    unit: str | None = None
    mixed_units: bool = False
    sources: list[str] = Field(default_factory=list)
    value2_mean: float | None = None
    value2_min: float | None = None
    value2_max: float | None = None
    value2_first: float | None = None
    value2_last: float | None = None
    value2_count: int | None = None
    value2_sd: float | None = None


class RollupCoverage(BaseModel):
    """Whether the aggregate cache may be drawn at all.

    Without this a client cannot tell "this family has no readings" from "this family's
    rollups were never built" — a restored, imported or newly-upgraded family would get
    a confidently EMPTY chart over data that exists. When ``complete`` is false the
    clients must fall back to raw rows (or show a rebuilding state), never render.
    ``truncated`` says the requested span exceeded the row cap and the OLDEST buckets
    were dropped — silently truncating would understate a history.
    ``rebuilding`` asks for another read: each one builds the cache further.
    """

    version: int
    complete: bool
    rebuilding: bool = False
    built_through: datetime.date | None = None
    built_at: datetime.datetime | None = None
    truncated: bool = False


class MeasurementDailyResponse(BaseModel):
    coverage: RollupCoverage
    days: list[MeasurementDailyOut] = Field(default_factory=list)


class OutlierOut(MeasurementOut):
    """One reading worth a second look, and why."""

    reason: str


# An outlier whose saved personal range can't be converted into the reading's unit.
RANGE_UNIT_REVIEW = "Unit needs review — your range can't be compared with this reading"


@router.get(
    "/measurements/outliers", response_model=list[OutlierOut], responses=_RAW_WINDOW_RESPONSES
)
async def get_measurement_outliers(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    tz: str | None = Query(default=None, description="IANA zone for date bounds; defaults to UTC."),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[OutlierOut]:
    """Readings outside the metric's *soft* band — the "these look unusual" review.

    The soft band is an ENTRY-plausibility check (is this likely a typo?), not a reference
    range: the reason says "usual entry range" and never implies a clinical verdict.

    The plausibility bounds stop NEW corruption, but rows written before them are still
    stored, and a migration must never rewrite someone's readings unasked. This is the
    remedy: the person finds their own bad data and corrects it.

    Deliberately the SOFT band, not the hard one: a hard-bound value can no longer be
    written, so a review built on hard bounds would find nothing on a healthy install and
    miss exactly the legacy rows it exists for. It follows the same override→default
    resolution the charts use, so a person who has set their own range is judged
    against it — an athlete's 38 bpm resting heart rate is not an anomaly to them.

    **Default window: the last 5 years**, matching the rollup default — wide enough to reach
    imported history, bounded so "find my bad data" can't decrypt a decade unasked.
    """
    window = _measurement_window(start, end, tz)
    start_at, end_at = window.start, window.end_exclusive
    response.headers.update(_window_headers(window))
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    if start_at is None and end_at is None:
        start_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(
            days=get_settings().rollup_default_window_days
        )
    rows = await list_measurements(
        session, family_id, member_id, metric_type, current.principal, start=start_at, end=end_at
    )
    if not rows:
        return []

    range_rows = list(
        (
            await session.execute(select(MetricRange).where(MetricRange.family_id == family_id))
        ).scalars()
    )
    await hydrate_custom_metrics(session, family_id, range_rows)
    overrides = {(r.member_id, r.metric_type, r.custom_metric): r for r in range_rows}

    out: list[OutlierOut] = []
    for m, reading in rows:
        projected = measurement_computation(m, reading)
        o = overrides.get((m.member_id, m.metric_type, m.custom_metric))
        if projected is None:
            reason = "Unit needs review — excluded from calculations"
        elif o is not None and any(
            v is not None for v in (o.low, o.high, o.value2_low, o.value2_high)
        ):
            entered_bounds = (o.low, o.high, o.value2_low, o.value2_high)
            bounds = [
                measurement_units.convert_metric_value(
                    m.metric_type, value, o.unit, projected.unit
                ).value
                if value is not None
                else None
                for value in entered_bounds
            ]
            # The person's own range is in a unit this reading can't be compared with.
            # Skipping it would call the reading in range, so it is listed for review.
            uncomparable = any(
                value is not None and bound is None
                for value, bound in zip(entered_bounds, bounds, strict=True)
            )
            low, high, low2, high2 = bounds
            outside = (
                uncomparable
                or (low is not None and projected.value < low)
                or (high is not None and projected.value > high)
            )
            if projected.value2 is not None:
                outside = (
                    outside
                    or (low2 is not None and projected.value2 < low2)
                    or (high2 is not None and projected.value2 > high2)
                )
            if not outside:
                continue
            reason = (
                RANGE_UNIT_REVIEW
                if uncomparable
                else f"outside your range for {m.metric_type.value}"
            )
        else:
            if within_soft_bounds(m.metric_type, projected.value, projected.unit):
                continue
            # Plausibility of an ENTRY (a likely typo), never a clinical reference range.
            reason = f"outside the usual entry range for {m.metric_type.value}"
        out.append(OutlierOut(**_out(m, reading).model_dump(), reason=reason))
        if len(out) >= limit:
            break
    # Newest first — the most recent oddity is the one most likely still fixable from memory.
    out.sort(key=lambda x: _utc_us(x.measured_at), reverse=True)
    return out


@router.get(
    "/measurements/summary",
    response_model=list[SeriesSummaryOut],
    responses={
        422: {
            "description": "Invalid measurement window, thresholds, or summary window too large.",
            "model": MeasurementSummaryRefusalResponse
            | MeasurementSchemaValidationResponse
            | MeasurementSummaryQueryRefusalResponse
            | MeasurementWindowErrorResponse,
        },
    },
)
async def get_measurements_summary(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    custom_metric: str | None = Query(
        default=None, description="Narrow to one custom series (metric_type=other)."
    ),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    hist_bins: int = Query(
        default=12, ge=1, le=60, description="Equal-width distribution bins to return."
    ),
    threshold_unit: str | None = Query(default=None),
    bands: str | None = Query(
        default=None,
        description="Comma-separated ascending thresholds for time-in-range, e.g. "
        "'3.0,3.9,10.0,13.9'. N thresholds return N+1 bands with reading counts and "
        "time-weighted seconds.",
    ),
    tz: str | None = Query(
        default=None,
        description="IANA zone for date bounds and by-hour/by-weekday breakdowns (default UTC). "
        "'By time of day' means the person's own clock, not the server's.",
    ),
    agp_slots: int = Query(
        default=0,
        ge=0,
        le=288,
        description="Return a day-overlay (AGP) percentile envelope cut into this many "
        "time-of-day slots (0 = omit; 24 = hourly, 96 = every 15 minutes).",
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[SeriesSummaryOut]:
    """Reading-level statistics for each metric series in the window.

    **Default window: the last 90 days** when both `start` and `end` are omitted, matching
    `GET /measurements`, so an unbounded call never decrypts a whole multi-year history.

    Deliberately has no `max_points`/`limit`: this endpoint exists precisely because
    statistics taken from a decimated series are wrong.
    """
    window = _measurement_window(start, end, tz)
    generated_at = datetime.datetime.now(tz=datetime.UTC)
    response.headers.update(_window_headers(window))
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    if window.start is None and window.end_exclusive is None:
        window = MeasurementWindow(
            generated_at - datetime.timedelta(days=90), None, window.tz, window.assumed_utc
        )
    thresholds: list[float] | None = None
    if bands:
        try:
            thresholds = [float(p) for p in bands.split(",") if p.strip() != ""]
        except ValueError:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "bands must be a comma-separated list of numbers",
            ) from None
        if len(thresholds) > 12:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "at most 12 band thresholds")
    try:
        canonical_thresholds(metric_type, thresholds, threshold_unit)
        if thresholds:
            BandRequest(threshold_unit or "", tuple(thresholds))
    except MeasurementThresholdUnitInvalid:
        raise HTTPException(
            422,
            {
                "code": "measurement_threshold_unit_invalid",
                "message": "Choose a supported unit for range thresholds.",
            },
        ) from None
    rows = await summarise_series(
        session,
        family_id,
        member_id,
        metric_type,
        current.principal,
        window=window,
        generated_at=generated_at,
        hist_bins=hist_bins,
        thresholds=thresholds,
        threshold_unit=threshold_unit,
        agp_slots=agp_slots,
        custom_metric=custom_metric,
    )
    return [SeriesSummaryOut.model_validate(r) for r in rows]


def _daily_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """One response row per same-unit series in a stored bucket.

    A custom series logged in two units on one day (500 ml and 0.5 l of water) is stored as
    one bucket with a ``custom_subseries`` reduction per unit. Sent as one row, it had no
    mean and no unit, so the day vanished from both the ml and the l chart. Each scale gets
    its own row instead, as the hub reader (``hubs.series.read_buckets``) and the archive's
    ``viewer.daily_buckets`` already split it; the scales are never added together.
    """
    if payload.get("unavailable_reason") != "mixed_custom_units":
        return [payload]
    rows = []
    for i, (unit, part) in enumerate(sorted(payload["custom_subseries"].items())):
        # Exclusions are counted once, on the first scale, so the day's total is unchanged.
        excluded = payload.get("excluded_unconvertible", 0) if i == 0 else 0
        rows.append(
            {
                **part,
                "units": {unit: part["count"]},
                "n_total": part["count"] + excluded,
                "excluded_unconvertible": excluded,
                # Custom readings convert nothing, so the stored unit IS the entered one. The
                # spelling histogram is per bucket, not per scale, and is not split here.
                "input_units": {unit: part["count"]},
                "original_units": {},
                "sources": payload.get("sources") or [],
            }
        )
    return rows


@router.get("/measurements/daily", response_model=MeasurementDailyResponse)
async def get_measurements_daily(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    custom_metric: str | None = Query(
        default=None, description="Narrow to one custom series (metric_type=other)."
    ),
    grain: str = Query(
        default=GRAIN_DAY,
        description="Bucket resolution: 'day' or 'hour'. Hour buckets let a 90-day "
        "chart render at ~2-hour resolution with exact per-bucket extremes.",
    ),
    start: datetime.date | None = Query(default=None, description="Only days at/after this date."),
    end: datetime.date | None = Query(default=None, description="Only days at/before this date."),
    limit: int | None = Query(default=None, ge=1, le=20000),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeasurementDailyResponse:
    """Per-bucket aggregates for a metric series, served from the rollup table.

    Use this for **wide windows** (months/years, the all-time view): it returns one
    point per bucket per series with the bucket's exact min/max, without decrypting the
    raw readings. For a narrow window, or for anything that needs individual readings
    (time-in-range, distributions, time-of-day patterns, per-reading edit/provenance),
    keep using ``GET /measurements`` — those cannot be computed from any aggregate.

    Bounded on purpose: an unbounded call over a decade of hourly buckets would decrypt
    millions of rows, which is the very failure this endpoint exists to prevent.
    """
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    if grain not in ROLLUP_GRAINS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"grain must be one of {', '.join(ROLLUP_GRAINS)}",
        )
    settings = get_settings()
    today = datetime.datetime.now(tz=datetime.UTC).date()
    if start is None and end is None:
        start = today - datetime.timedelta(days=settings.rollup_default_window_days)
    span_from = start or datetime.date(1900, 1, 1)
    span_to = end or today
    if (span_to - span_from).days > settings.rollup_max_days:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"window too wide: at most {settings.rollup_max_days} days per request "
            "(narrow the range, or request grain=day)",
        )
    cap = min(limit or settings.rollup_max_rows, settings.rollup_max_rows)
    coverage_before = await rollup_coverage(session, family_id)
    unfinished = False
    if not coverage_before["complete"]:
        unfinished = await rebuild_sealed_rollups(session, family_id, current.principal)
        coverage_before = await rollup_coverage(session, family_id)
    elif await pack_on_read(session, family_id, current.principal):
        # Reading ids changed (rows to packed days), so open pages load them again.
        await publish_change(redis, family_id, "measurements")
    rows = await list_daily_rollups(
        session,
        family_id,
        member_id,
        metric_type,
        current.principal,
        start=start,
        end=end,
        custom_metric=custom_metric,
        grain=grain,
        limit=cap,
    )
    coverage = await rollup_coverage(session, family_id)
    # A rebuild may commit between READ COMMITTED statements. Certify only buckets
    # bracketed by the same complete state, never a partial set fetched before completion.
    if not coverage_before["complete"] or coverage_before != coverage:
        coverage["complete"] = False
        # The next read goes on with the rebuild: the client asks again until it is done.
        coverage["rebuilding"] = coverage["rebuilding"] or unfinished
    out: list[MeasurementDailyOut] = []
    for r, stored in rows:
        if not _rollup_payload_usable(stored):
            coverage["complete"] = False
            continue
        for payload in _daily_rows(stored):
            stats = rollup_stats(payload)
            out.append(
                MeasurementDailyOut(
                    member_id=r.member_id,
                    metric_type=r.metric_type,
                    custom_metric=r.custom_metric,
                    day=r.day,
                    grain=r.grain,
                    hour=r.hour,
                    n_total=stats["n_total"],
                    excluded_unconvertible=stats["excluded_unconvertible"],
                    canonical_version=stats["canonical_version"],
                    unavailable_reason=stats["unavailable_reason"],
                    input_units=stats["input_units"],
                    original_units=stats["original_units"],
                    count=payload["count"],
                    mean=stats["mean"],
                    min=payload["min"],
                    max=payload["max"],
                    first=payload["first"],
                    last=payload["last"],
                    total=payload["total"],
                    sd=stats["sd"],
                    sd_sample=stats.get("sd_sample"),
                    min_at=stats.get("min_at"),
                    max_at=stats.get("max_at"),
                    unit=stats.get("unit"),
                    mixed_units=bool(stats.get("mixed_units")),
                    sources=stats.get("sources") or [],
                    value2_mean=stats.get("value2_mean"),
                    value2_min=stats.get("value2_min"),
                    value2_max=stats.get("value2_max"),
                    value2_first=stats.get("value2_first"),
                    value2_last=stats.get("value2_last"),
                    value2_count=stats.get("value2_count"),
                    value2_sd=stats.get("value2_sd"),
                )
            )
    return MeasurementDailyResponse(
        coverage=RollupCoverage(**coverage, truncated=len(rows) >= cap),
        days=out,
    )


@router.patch(
    "/measurements/{measurement_id}",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_model=MeasurementOut,
    responses={
        422: {
            "model": MeasurementRefusalResponse | MeasurementSchemaValidationResponse,
            "description": "Measurement refused or failed validation",
        }
    },
)
async def update_measurement(
    family_id: uuid.UUID,
    measurement_id: uuid.UUID,
    req: MeasurementUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeasurementOut:
    """Edit one reading (tabular CRUD). Re-encrypts the value/notes under the same AAD; only
    fields the client sent change. Does not re-mirror (edits are local to this unit)."""
    # Without this family's keys a stored reading is never edited (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    measurement, reading = await update_measurement_value(
        session,
        family_id=family_id,
        measurement_id=measurement_id,
        updates=req.model_dump(exclude_unset=True),
        principal=current.principal,
    )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.measurement_update,
        family_id=family_id,
        resource=str(measurement_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "measurements")
    return _out(measurement, reading)


@router.delete("/measurements/{measurement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_measurement(
    family_id: uuid.UUID,
    measurement_id: uuid.UUID,
    current: CurrentUser = Depends(_require_profile_write),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored reading is never deleted (428 ``vault_locked``): a
    # bare session token, a write-only token or a background write may only add.
    await require_keys_to_replace(session, family_id)
    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    measurement = await session.scalar(
        select(Measurement)
        .where(Measurement.id == measurement_id, Measurement.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if measurement is None or measurement.family_id != family_id:
        # A packed reading (synthetic id): erase the sample via chunk rewrite so
        # per-reading deletion keeps working on compacted device history.
        located = await find_chunk_for_reading(session, family_id, measurement_id)
        if located is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "measurement not found")
        chunk, index = located
        await delete_chunk_reading(
            session, family_id=family_id, chunk=chunk, index=index, principal=current.principal
        )
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.measurement_delete,
            family_id=family_id,
            resource=str(measurement_id),
            reason="deleted a packed reading (chunk rewritten)",
        )
        await session.commit()
        await publish_change(redis, family_id, "measurements")
        return
    mirror_keys = await mirror_rollup_keys(session, [measurement.id])
    await lock_rollup_families(session, {family_id, *mirror_keys})
    # A copy in a unit this person may not edit stays there, as that unit's own reading.
    staying = await undeletable_copies(
        session, primaries=[measurement], acting_user_id=current.user_id
    )
    if staying:
        await leave_copies(session, staying)
        mirror_keys = await mirror_rollup_keys(session, [measurement.id])
    key = rollup_key(measurement)
    await retire_sealed_series(
        session,
        family_id,
        [(measurement.member_id, measurement.metric_type, measurement.measured_at)],
    )
    await retire_sealed_mirror_series(session, [measurement.id])
    await session.delete(measurement)
    await session.flush()
    # Recompute that day's rollup from the remaining rows (deletes it if the day is now
    # empty). Opens one boundary since no cipher is held here.
    await recompute_rollups(session, family_id=family_id, keys={key}, principal=current.principal)
    await refresh_mirror_rollups(session, mirror_keys, current.principal)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.measurement_delete,
        family_id=family_id,
        resource=str(measurement_id),
    )
    await session.commit()
    for changed in (family_id, *mirror_keys):
        await publish_change(redis, changed, "measurements")


@router.delete("/measurements", status_code=status.HTTP_204_NO_CONTENT)
async def bulk_delete_measurements(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    source: str,
    source_id: uuid.UUID | None = None,
    current: CurrentUser = Depends(_require_profile_write),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Delete a member's readings from one `source` (e.g. 'health_app') — used to re-import after
    a sync fix. Pass `source_id` to scope the wipe to ONE registered source (e.g. the Health
    Connect connection) so a "re-import" of synced data never also wipes FILE imports, which
    share the coarse `health_app` observation source but carry a different/absent `source_id`."""
    await require_keys_to_replace(session, family_id)
    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    await _require_member(session, family_id, member_id)
    try:
        obs = ObservationSource(source)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "unknown source") from exc
    conditions = [
        Measurement.family_id == family_id,
        Measurement.member_id == member_id,
        Measurement.source == obs,
    ]
    if source_id is not None:
        conditions.append(Measurement.source_id == source_id)
    mirror_keys = await mirror_rollup_keys(session, select(Measurement.id).where(*conditions))
    await lock_rollup_families(session, {family_id, *mirror_keys})
    deleting = list(await session.scalars(select(Measurement).where(*conditions)))
    staying = await undeletable_copies(session, primaries=deleting, acting_user_id=current.user_id)
    if staying:  # as in delete_measurement
        await leave_copies(session, staying)
        mirror_keys = await mirror_rollup_keys(session, [m.id for m in deleting])
    # Capture the affected rollup buckets (rows AND packed chunks) before the delete,
    # then recompute them from what remains (a day may still hold other sources).
    keys = await affected_rollup_keys(session, family_id=family_id, member_id=member_id, source=obs)
    # Their mirrors in the login's other families cascade with them.
    await retire_sealed_mirror_series(session, [m.id for m in deleting])
    await session.execute(delete(Measurement).where(*conditions))
    # Packed history from this source must go too, or a wipe-and-resync duplicates it.
    packed = await delete_source_chunks(
        session, family_id=family_id, member_id=member_id, source=obs, source_id=source_id
    )
    if deleting or packed:
        # The deleted rows' series, plus every series when packed history went too (a
        # chunk delete by source does not say which metrics it held).
        await retire_sealed_series(
            session,
            family_id,
            [(member_id, None, None)]
            if packed
            else [(m.member_id, m.metric_type, m.measured_at) for m in deleting],
        )
    await session.flush()
    await recompute_rollups(session, family_id=family_id, keys=keys, principal=current.principal)
    await refresh_mirror_rollups(session, mirror_keys, current.principal)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.measurement_delete,
        family_id=family_id,
        reason=f"bulk delete measurements from source {source} for member {member_id}",
    )
    await session.commit()
    for changed in (family_id, *mirror_keys):
        await publish_change(redis, changed, "measurements")


# --- Connected health sources + file import -------------------------------
# The manageable seam for inbound vitals: register a source (the on-device mobile
# companion registers a Google Health Connect / Apple Health source and POSTs
# /measurements/batch with its source_id), and import a file now.

MAX_IMPORT_ROWS = 10_000


async def _require_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    member = await get_member(session, family_id, member_id)
    return member


# --- Per-person reference ranges ------------------------------------------
# Tier-0 overrides of a metric's chart "normal" band (e.g. a personal glucose
# target). Unset metrics fall back to the clients' built-in adult defaults.


@router.get("/metric-ranges", response_model=list[MetricRangeOut])
async def list_metric_ranges(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MetricRange]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(MetricRange).where(MetricRange.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(MetricRange.member_id == member_id)
    rows = list((await session.execute(stmt)).scalars())
    await hydrate_custom_metrics(session, family_id, rows)
    return rows


async def _find_metric_range(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    metric_type: MetricType,
    custom: str | None,
) -> MetricRange | None:
    """The person's row for one series. A custom name is matched by its stored value (the
    blind index on a tno_v3 vault)."""
    stmt = select(MetricRange).where(
        MetricRange.family_id == family_id,
        MetricRange.member_id == member_id,
        MetricRange.metric_type == metric_type,
    )
    if custom is None:
        stmt = stmt.where(MetricRange.custom_metric.is_(None))
    else:
        stmt = stmt.where(
            MetricRange.custom_metric.in_(
                await custom_metric_lookup_values(session, family_id, custom)
            )
        )
    return (await session.execute(stmt)).scalars().first()


async def _reread_range(
    session: AsyncSession, family_id: uuid.UUID, row: MetricRange, custom: str | None
) -> None:
    await session.refresh(row)
    if custom is not None:
        show_custom_metric(row, custom)


@router.put("/metric-ranges", response_model=MetricRangeOut)
async def set_metric_range(
    family_id: uuid.UUID,
    req: MetricRangeUpsert,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MetricRange:
    """Create or replace one person's reference range for a metric series."""
    await _require_member(session, family_id, req.member_id)
    custom = req.custom_metric if req.metric_type == MetricType.other else None
    existing = await _find_metric_range(session, family_id, req.member_id, req.metric_type, custom)
    if existing is None:
        existing = MetricRange(
            family_id=family_id, member_id=req.member_id, metric_type=req.metric_type
        )
        await seal_custom_metric(session, family_id, existing, custom)
        session.add(existing)
    existing.unit = req.unit
    existing.low = req.low
    existing.high = req.high
    existing.target = req.target
    existing.value2_low = req.value2_low
    existing.value2_high = req.value2_high
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.metric_range_set,
        family_id=family_id,
        resource=str(existing.id),
        reason=req.metric_type.value,
    )
    await session.commit()
    await _reread_range(session, family_id, existing, custom)
    await publish_change(redis, family_id, "metric-ranges")
    return existing


@router.put("/metric-ranges/favorite", response_model=MetricRangeOut | None)
async def set_metric_favorite(
    family_id: uuid.UUID,
    req: MetricRangeFavorite,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MetricRange | None:
    """Pin/unpin a metric series into the person's sparklines. Find-or-create the row and set
    the star; if unstarring leaves a band-less row (it existed only for the star), delete it."""
    await _require_member(session, family_id, req.member_id)
    custom = req.custom_metric if req.metric_type == MetricType.other else None
    existing = await _find_metric_range(session, family_id, req.member_id, req.metric_type, custom)
    if existing is None:
        if not req.favorite:
            return None  # nothing to unstar
        existing = MetricRange(
            family_id=family_id, member_id=req.member_id, metric_type=req.metric_type
        )
        await seal_custom_metric(session, family_id, existing, custom)
        session.add(existing)
    existing.favorite = req.favorite
    # A row with neither a band nor a star has no reason to exist.
    band_unset = (
        existing.low is None
        and existing.high is None
        and existing.target is None
        and existing.value2_low is None
        and existing.value2_high is None
    )
    if not existing.favorite and band_unset:
        await session.delete(existing)
        existing = None
    else:
        await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.metric_range_set,
        family_id=family_id,
        reason=f"{req.metric_type.value} favorite={req.favorite}",
    )
    await session.commit()
    if existing is not None:
        await _reread_range(session, family_id, existing, custom)
    await publish_change(redis, family_id, "metric-ranges")
    return existing


@router.delete("/metric-ranges/{range_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_metric_range(
    family_id: uuid.UUID,
    range_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Remove the person's own range - the metric is then judged against nothing (the product's
    proposal stays a suggestion only). A favourited series keeps its star: the whole band
    (systolic/primary and diastolic) is cleared, the pin stays."""
    row = await session.get(MetricRange, range_id)
    if row is None or row.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "metric range not found")
    if row.favorite:
        row.unit = None
        row.low = None
        row.high = None
        row.target = None
        row.value2_low = None
        row.value2_high = None
    else:
        await session.delete(row)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.metric_range_delete,
        family_id=family_id,
        resource=str(range_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "metric-ranges")


# --- ad-hoc dose log (insulin units, one-off meds) ------------------------
# Tier-1 payload (name/amount/unit/notes), decrypted through the boundary. `source`
# lets a future companion / CGM / connected-pen import stamp doses.


@router.get("/doses", response_model=list[DoseLogOut])
async def list_doses(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    kind: str | None = Query(default=None),
    start: datetime.datetime | None = Query(
        default=None, description="Only doses taken at/after this time."
    ),
    end: datetime.datetime | None = Query(
        default=None, description="Only doses taken at/before this time."
    ),
    limit: int | None = Query(
        default=None, ge=1, le=100000, description="Cap DB rows (most-recent N)."
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[DoseLogOut]:
    """Ad-hoc dose log, newest first.

    **Default window: the last 366 days.** When `start`, `end` and `limit` are ALL
    absent, the server applies `start = now - 366 days` so an unbounded call never
    decrypts a whole multi-year history. Any explicit `start`/`end`/`limit` wins —
    pass a `start` far in the past for all-time history.
    """
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    if start is None and end is None and limit is None:
        start = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=366)
    stmt = select(DoseLog).where(DoseLog.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(DoseLog.member_id == member_id)
    if kind is not None:
        stmt = stmt.where(DoseLog.kind == kind)
    if start is not None:
        stmt = stmt.where(DoseLog.taken_at >= start)
    if end is not None:
        stmt = stmt.where(DoseLog.taken_at <= end)
    # The response is newest-first, so LIMIT on the DESC order IS most-recent-N.
    stmt = stmt.order_by(DoseLog.taken_at.desc())
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = list((await session.execute(stmt)).scalars())
    if not rows:
        return []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read doses", for_write=False
    ) as c:

        def _decrypt_all() -> list[DoseLogOut]:
            # One thread hop for the whole decrypt loop (AES-GCM releases the GIL).
            decrypted: list[DoseLogOut] = []
            for d in rows:
                data = json.loads(
                    c.decrypt_str(d.payload_ciphertext, context=d.aad_context("payload_ciphertext"))
                )
                decrypted.append(
                    DoseLogOut(
                        id=d.id,
                        member_id=d.member_id,
                        taken_at=d.taken_at,
                        kind=d.kind,
                        source=d.source,
                        name=data.get("name", ""),
                        amount=data.get("amount"),
                        unit=data.get("unit"),
                        notes=data.get("notes"),
                    )
                )
            return decrypted

        out = await asyncio.to_thread(_decrypt_all)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.dose_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/doses",
    response_description="Original create result or previously committed acknowledgement",
    response_model=DoseLogOut | IdempotentReplayOut,
    status_code=status.HTTP_201_CREATED,
)
async def log_dose(
    family_id: uuid.UUID,
    req: DoseLogCreate,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> DoseLogOut:
    # Reserved before the create, like log_measurement: the receipt commits with the dose.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("dose", family_id),
        subject={DoseLog.member_id: req.member_id},
    )
    if isinstance(reservation, JSONResponse):
        return reservation  # type: ignore[return-value]
    await get_member(session, family_id, req.member_id)
    dose = await create_dose(
        session,
        family_id=family_id,
        member_id=req.member_id,
        name=req.name,
        amount=req.amount,
        unit=req.unit,
        kind=req.kind,
        notes=req.notes,
        taken_at=req.taken_at,
        source=req.source,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = dose.id
    await session.commit()
    await publish_change(redis, family_id, "doses")
    return DoseLogOut(
        id=dose.id,
        member_id=dose.member_id,
        taken_at=dose.taken_at,
        kind=dose.kind,
        source=dose.source,
        name=req.name,
        amount=req.amount,
        unit=req.unit,
        notes=req.notes,
    )


@router.delete("/doses/{dose_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dose(
    family_id: uuid.UUID,
    dose_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored dose is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    dose = await session.get(DoseLog, dose_id)
    if dose is None or dose.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "dose not found")
    await session.delete(dose)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.dose_delete,
        family_id=family_id,
        resource=str(dose_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "doses")


# --- chart annotations (dated notes on a metric's chart) ------------------


@router.get("/measurement-annotations", response_model=list[MeasurementAnnotationOut])
async def list_annotations(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    metric_type: MetricType | None = Query(default=None),
    custom_metric: str | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MeasurementAnnotationOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(MeasurementAnnotation).where(MeasurementAnnotation.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(MeasurementAnnotation.member_id == member_id)
    if metric_type is not None:
        stmt = stmt.where(MeasurementAnnotation.metric_type == metric_type)
    if custom_metric is not None:
        stmt = stmt.where(
            MeasurementAnnotation.custom_metric.in_(
                await custom_metric_lookup_values(session, family_id, custom_metric)
            )
        )
    rows = list((await session.execute(stmt.order_by(MeasurementAnnotation.at))).scalars())
    if not rows:
        return []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read annotations", for_write=False
    ) as c:
        for a in rows:
            hydrate_custom_metric_with_cipher(c, a)
        # One thread hop for the whole decrypt loop (AES-GCM releases the GIL).
        out = await asyncio.to_thread(
            lambda: [
                MeasurementAnnotationOut(
                    id=a.id,
                    member_id=a.member_id,
                    metric_type=a.metric_type,
                    custom_metric=a.custom_metric,
                    at=a.at,
                    note=c.decrypt_str(a.note_ciphertext, context=a.aad_context("note_ciphertext")),
                )
                for a in rows
            ]
        )
    return out


@router.post(
    "/measurement-annotations",
    response_description="Original create result or previously committed acknowledgement",
    response_model=MeasurementAnnotationOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_annotation(
    family_id: uuid.UUID,
    request: Request,
    req: MeasurementAnnotationCreate,
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MeasurementAnnotationOut:
    await get_member(session, family_id, req.member_id)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("annotation", family_id),
        resource=MeasurementAnnotation,
        subject={MeasurementAnnotation.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        row = await session.get(
            MeasurementAnnotation, reservation.resource_id, populate_existing=True
        )
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "annotation not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        async with open_family_cipher(
            session, family_id, principal, reason="read annotations"
        ) as cipher:
            hydrate_custom_metric_with_cipher(cipher, row)
            result = MeasurementAnnotationOut(
                id=row.id,
                member_id=row.member_id,
                metric_type=row.metric_type,
                custom_metric=row.custom_metric,
                at=row.at.replace(tzinfo=datetime.UTC) if row.at.tzinfo is None else row.at,
                note=cipher.decrypt_str(
                    row.note_ciphertext, context=row.aad_context("note_ciphertext")
                ),
            )
        await session.commit()
        return result
    ann = await create_annotation(
        session,
        family_id=family_id,
        member_id=req.member_id,
        metric_type=req.metric_type,
        custom_metric=req.custom_metric,
        at=req.at,
        note=req.note,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = ann.id
    await session.commit()
    await publish_change(redis, family_id, "measurement-annotations")
    return MeasurementAnnotationOut(
        id=ann.id,
        member_id=ann.member_id,
        metric_type=ann.metric_type,
        custom_metric=ann.custom_metric,
        at=ann.at,
        note=req.note,
    )


@router.delete("/measurement-annotations/{annotation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_annotation(
    family_id: uuid.UUID,
    annotation_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored chart note is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    ann = await session.get(MeasurementAnnotation, annotation_id)
    if ann is None or ann.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "annotation not found")
    await session.delete(ann)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.annotation_delete,
        family_id=family_id,
        resource=str(annotation_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "measurement-annotations")


@router.post("/health-sources", response_model=HealthSourceOut, status_code=status.HTTP_201_CREATED)
async def register_health_source(
    family_id: uuid.UUID,
    req: HealthSourceCreate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> HealthDataSource:
    await _require_member(session, family_id, req.member_id)
    src = HealthDataSource(
        family_id=family_id,
        member_id=req.member_id,
        kind=req.kind,
        label=req.label,
        external_id=req.external_id,
    )
    session.add(src)
    await session.commit()
    return src


@router.get("/health-sources", response_model=list[HealthSourceOut])
async def list_health_sources(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[HealthDataSource]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(HealthDataSource).where(HealthDataSource.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(HealthDataSource.member_id == member_id)
    stmt = stmt.order_by(HealthDataSource.created_at.desc())
    return list((await session.execute(stmt)).scalars())


@router.delete("/health-sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_health_source(
    family_id: uuid.UUID,
    source_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> None:
    src = await session.get(HealthDataSource, source_id)
    if src is None or src.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    await session.delete(src)  # readings already logged stay; only the registry row goes
    await session.commit()


async def _health_write_families(
    session: AsyncSession, family_id: uuid.UUID, member: FamilyMember, acting_user_id: uuid.UUID
) -> set[uuid.UUID]:
    families = {family_id}
    if member.user_id == acting_user_id:
        families.update(
            (
                await session.scalars(
                    select(FamilyMember.family_id)
                    .join(Membership, Membership.family_id == FamilyMember.family_id)
                    .where(
                        FamilyMember.user_id == acting_user_id, Membership.user_id == acting_user_id
                    )
                )
            ).all()
        )
    return families


async def _health_source(
    session: AsyncSession, family_id: uuid.UUID, source_id: uuid.UUID | None
) -> HealthDataSource | None:
    if source_id is None:
        return None
    src = await session.get(HealthDataSource, source_id, populate_existing=True)
    if src is None or src.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return src


async def _read_health_import(
    session: AsyncSession,
    request: Request,
    file: UploadFile,
    scanner: MalwareScanner,
    authority: UploadAuthority,
    format: str | None,
) -> HealthResult:
    async with health_reservation(authority.family_id, format) as reservation:
        max_bytes = reservation.header.limits.input_file_bytes
        try:
            reject_oversized_body(request, max_bytes)
            data = await read_capped(file, max_bytes)
        except HTTPException as exc:
            if exc.status_code == 413:
                raise ParserFailure(ParserCode.input_limit_exceeded) from None
            raise
        if not data:
            raise ParserFailure(ParserCode.invalid_request)
        await scan_uploads_if_warm(
            scanner,
            [(file.filename or "import", data)],
            session,
            authority.family_id,
            authority.user_id,
        )
        return await parse_health_isolated(
            data, family_id=authority.family_id, format=format, reservation=reservation
        )


@router.post(
    "/measurements/import",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_model=MeasurementImportResult,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"model": ParserErrorOut, "description": "Health import request refused."},
        409: {
            "model": ParserErrorOut,
            "description": "Import destinations changed during processing.",
        },
        413: {"model": ParserErrorOut, "description": "Health import limit exceeded."},
        503: {"model": ParserErrorOut, "description": "Retryable health import refusal."},
        422: {
            "model": MeasurementSchemaValidationResponse
            | ParserErrorOut
            | ImportDedupWindowTooLargeOut,
            "description": (
                "Invalid fields, unsupported format, protected file, "
                "supplied server-derived fields, or a span covering more than 100,000 "
                "existing readings (import_dedup_window_too_large)."
            ),
        },
    },
)
async def import_measurements(
    family_id: uuid.UUID,
    request: Request,
    member_id: uuid.UUID = Form(...),
    fmt: str = Form("csv"),
    source_id: uuid.UUID | None = Form(default=None),
    file: UploadFile = File(...),
    current: CurrentUser = Depends(_require_profile_import),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_scanner),
    redis=Depends(get_redis),
) -> MeasurementImportResult:
    """Import readings from an uploaded file into one person's series, in one shot.

    Seven parsers ship (see ``IMPORTERS``): generic CSV, Apple Health, Google Fit, LibreView,
    Dexcom Clarity, Fitbit and Garmin Connect.

    It stays a published route in ``openapi.json`` for older installed app versions
    rather than removed out from under them — no first-party client calls it any
    more. New callers should prefer
    ``POST .../measurements/import/preview`` followed by ``.../import/{run_id}/commit``,
    which shows what committing would do before anything is written. Each row becomes an
    ordinary encrypted measurement; re-importing the same export is safe — rows are
    deduped by (metric, custom metric, minute) across both raw readings and packed
    history chunks.
    """
    # 404, not 403 — same feature-flag convention as the two-phase endpoints and
    # as app/api/integrations.py:90,147,175: a disabled integration looks absent.
    if not await integration_enabled_for(session, "file_import", current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, _FILE_IMPORT_DISABLED)
    await _require_member(session, family_id, member_id)
    if fmt not in HEALTH_FORMATS:
        raise HTTPException(
            422, "unsupported format (supported: " + ", ".join(HEALTH_FORMATS) + ")"
        )
    await _health_source(session, family_id, source_id)
    authority = await release_upload_authority(
        session, request, current, family_id=family_id, member_id=member_id
    )
    result = await _read_health_import(session, request, file, scanner, authority, fmt)
    samples, errors = list(result.samples), list(result.errors)
    crypto_families = set(
        await lock_profile_families(
            session, source_family_ids={family_id}, acting_user_id=authority.user_id
        )
    )
    current = await recheck_session_upload_authority(session, authority)
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    if not await integration_enabled_for(session, "file_import", current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, _FILE_IMPORT_DISABLED)
    member = await _require_member(session, family_id, member_id)
    if (
        not await _health_write_families(session, family_id, member, current.user_id)
        <= crypto_families
    ):
        raise HTTPException(409, "import destinations changed; try the import again")
    await lock_measurement_families(
        session,
        family_id=family_id,
        user_id=member.user_id if member.user_id == current.user_id else None,
    )
    # Whole-file summary lines LEAD the message list. `errors` is truncated to 25 for the
    # client, and appending these meant a file with 25+ unreadable rows silently dropped
    # the very notice that explained the run ("only the first N...", "skipped N already
    # imported"). `count_failed_rows` is order-independent, so leading them costs nothing.
    messages = safe_import_messages(errors, list(result.issues))
    summary = messages.warnings
    if result.parse_limit_reached:
        summary = [
            STOP_WARNING,
            TAIL_WARNING,
            *[w for w in summary if w not in (STOP_WARNING, TAIL_WARNING)],
        ]
    errors = [e for e in errors if e not in summary]
    # NOTE: MAX_IMPORT_ROWS is NOT applied here. Capping `samples` before the dedup set is
    # built meant the second import of an over-cap file re-read the same capped prefix,
    # found it all already present, and landed nothing — "import again to continue" never
    # advanced. The cap bites inside the loop below, on readings that are actually NEW.

    # Stamp readings with the source's observation kind (default: a health app). A
    # source_id that isn't THIS family's is a 404, not a silent fallback: the id was
    # being written onto every draft below with no ownership check, so a caller could
    # stamp their readings with another family's HealthDataSource (invariant #2).
    obs = ObservationSource.health_app
    src = await _health_source(session, family_id, source_id)
    if src is not None:
        obs = ObservationSource(SOURCE_KIND_OBSERVATION.get(src.kind, "health_app"))

    # Dedup against existing readings so re-uploading the same export doesn't DOUBLE the
    # data (the /batch path already dedups; the file path historically didn't). Keyed by
    # (metric, custom, minute) over the samples' own time span.
    #
    # The ordering — dedup, refuse the implausible, fold units, THEN cap — lives in exactly
    # ONE place: `plan_import` (app/services/measurement_import.py). This one-shot endpoint
    # and the two-phase preview/commit pair call the same helper, so they cannot answer
    # differently about the same file. They used to: an inline loop that caps with
    # `truncated += 1; continue` never adds the truncated key to `existing`, so a reading
    # repeated ACROSS the cap boundary counted as a second truncation here and as a
    # duplicate there. Do not re-introduce a second loop.
    #
    # ONE boundary open covers the dedup read AND the write: `existing_reading_keys` has to
    # decrypt (per-reading timestamps live inside the chunk ciphertext, so a rows-only
    # query misses compacted history entirely), and `create_measurements_bulk` reuses the
    # same cipher — so an import still costs a single `key_unwrap` audit row.
    drafts: list[MeasurementDraft] = []
    rejected: list[ImportRejection] = []
    normalised: dict[str, str] = {}
    duplicates = 0
    in_doubt = 0
    truncated = 0  # recognised NEW readings the MAX_IMPORT_ROWS cap dropped
    rows: list[Measurement] = []
    if samples:
        await lock_measurement_families(
            session,
            family_id=family_id,
            user_id=member.user_id if member.user_id == current.user.id else None,
        )
        await require_locked_family_access(family_id, current, session)
        await require_family_member(family_id, current, session)
        member = await _require_member(session, family_id, member_id)
        try:
            async with open_family_cipher(
                session, family_id, current.principal, reason="import measurements"
            ) as cipher:
                existing, unreadable = await existing_reading_keys(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    cipher=cipher,
                    start=min(s.measured_at for s in samples),
                    end=max(s.measured_at for s in samples),
                )
                # MAX_IMPORT_ROWS is read here, at call time, so the tests that monkeypatch
                # `app.api.measurement.MAX_IMPORT_ROWS` still drive the cap.
                plan = plan_import(
                    samples, existing=existing, max_rows=MAX_IMPORT_ROWS, unreadable=unreadable
                )
                duplicates = plan.duplicates
                in_doubt = plan.unreadable
                truncated = plan.truncated
                rejected = plan.rejected
                normalised = plan.normalised_units
                drafts = [
                    MeasurementDraft(
                        member_id=member_id,
                        metric_type=s.metric_type,
                        # plan_import validated a lookup spelling and retained the original unit.
                        unit=s.unit,
                        measured_at=s.measured_at,
                        reading=MeasurementValue(value=s.value, value2=s.value2, notes=s.notes),
                        source=obs,
                        source_id=source_id,
                        custom_metric=s.custom_metric,
                    )
                    for s in plan.staged
                ]
                rows = await create_measurements_bulk(
                    session,
                    family_id=family_id,
                    drafts=drafts,
                    write_mode="ingest",
                    principal=current.principal,
                    cipher=cipher,
                )
        except ImportDedupWindowTooLarge:
            await session.rollback()
            raise _import_dedup_refusal() from None
    if truncated:
        summary.append(f"only the first {MAX_IMPORT_ROWS} readings were imported")
    if duplicates:
        summary.append(f"skipped {duplicates} reading(s) already imported")
    if in_doubt:
        summary.append(unreadable_warning(in_doubt))
    if rejected:
        summary.append(f"refused {len(rejected)} implausible reading(s)")
    created = len(rows)
    mirrored = await mirror_measurements_bulk(
        session,
        primaries=[(m, member, d.reading) for m, d in zip(rows, drafts, strict=True)],
        principal=current.principal,
        acting_user_id=current.user.id,
        crypto_locked_families=crypto_families,
        feature="integration_file_import",
    )
    await _bump_source(session, family_id, source_id, created)
    await session.commit()
    if created:
        await publish_change(redis, family_id, "measurements")
        await publish_respelled_reminders(session, redis, family_id)
    if mirrored:
        await publish_member_families(
            session, redis, member.user_id, "measurements", skip=family_id
        )
    return MeasurementImportResult(
        created=created,
        # ROWS the parser could not read — not messages. This was `len(errors)`, and
        # `errors` also carries whole-file notices plus the duplicates/rejected summary
        # lines, so a fully-deduped 12-row file reported skipped=1. `duplicates` and
        # `rejected` own those outcomes; `count_failed_rows` owns this one.
        skipped=count_failed_rows(errors),
        errors=(summary + messages.errors)[:25],
        issues=messages.issues,
        duplicates=duplicates,
        rejected=rejected[:25],
        normalised_units=normalised,
    )


@router.post("/profile-sync")
async def sync_profile(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> dict[str, int]:
    """One-off: mirror the current user's existing readings in this unit to the other
    units they belong to. New readings sync automatically; called once per unit, this
    unifies the history. Idempotent."""
    sources = await profile_source_family_ids(session, current.user_id)
    await lock_profile_families(
        session, source_family_ids=sources | {family_id}, acting_user_id=current.user_id
    )
    await refresh_current_user(session, current)
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    mirrored = await backfill_user_measurements(
        session, family_id, current.user_id, current.principal
    )
    await session.commit()
    if mirrored:
        await publish_change(redis, family_id, "measurements")
        await publish_member_families(
            session, redis, current.user_id, "measurements", skip=family_id
        )
    return {"mirrored": mirrored}


# --- two-phase file import: preview (dry run) -> commit -------------------------
#
# Additive, not untouched: POST /measurements/import above got a feature-flag 404, an
# owned source_id 404, a skipped=count_failed_rows(errors) fix and a post-dedup row cap
# in this same branch (see its docstring/comments). What held is the request/response
# SHAPE — it stays a published route in openapi.json for older installed app versions
# rather than removed out from under them. What is new here is the promise: nothing is
# written until the user has SEEN what committing would do.

_FILE_IMPORT_DISABLED = "feature not available"


@router.post(
    "/measurements/import/preview",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_model=ImportPreviewOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"model": ParserErrorOut, "description": "Health import request refused."},
        413: {"model": ParserErrorOut, "description": "Health import limit exceeded."},
        503: {"model": ParserErrorOut, "description": "Retryable health import refusal."},
        422: {
            "model": MeasurementSchemaValidationResponse
            | ParserErrorOut
            | ImportDedupWindowTooLargeOut,
            "description": (
                "Invalid fields, unsupported format, protected file, "
                "supplied server-derived fields, or a span covering more than 100,000 "
                "existing readings (import_dedup_window_too_large)."
            ),
        },
    },
)
async def preview_measurement_import(
    family_id: uuid.UUID,
    request: Request,
    member_id: uuid.UUID = Form(...),
    format: str | None = Form(default=None),
    file: UploadFile = File(...),
    current: CurrentUser = Depends(_require_profile_import),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_scanner),
) -> ImportPreviewOut:
    """Dry-run an import: parse, dedup, stage — and write NO readings.

    Returns what committing WOULD do: the four figures the page shows (New / Already there
    / Unreadable / In file), the date span, per-metric ranges WITH their canonical units so
    a lb/kg mis-parse is visible before commit, and the whole-file warnings separated from
    the row-level errors.

    No `source_id` field, deliberately: provenance is derived at commit from the format,
    so the "a caller-supplied source_id is written unguarded" class of bug is
    not reachable on this path by construction.

    Write-tier auth is essential, not incidental: a preview PERSISTS an ImportRun row, so
    it counts as a WRITE. The viewer walker and the demo write-deny sweep both pick it up
    from the live spec and must pass with no skip entry.
    """
    # 404, not 403: the feature-flag convention in this codebase is "a disabled
    # integration looks absent" — app/api/integrations.py:90,147,175. Clients branch on
    # 404-means-hidden and would show an error toast on a 403.
    if not await integration_enabled_for(session, "file_import", current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, _FILE_IMPORT_DISABLED)
    await _require_member(session, family_id, member_id)

    if format is not None and format not in HEALTH_FORMATS:
        raise HTTPException(
            422, "unsupported format (supported: " + ", ".join(HEALTH_FORMATS) + ")"
        )
    settings = get_settings()
    filename = (file.filename or "import")[:255]
    authority = await release_upload_authority(
        session, request, current, family_id=family_id, member_id=member_id
    )
    result = await _read_health_import(session, request, file, scanner, authority, format)
    samples, parse_errors = list(result.samples), list(result.errors)
    guess = result.guess
    chosen = format or guess.format
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    current = await recheck_session_upload_authority(session, authority)
    if not await integration_enabled_for(session, "file_import", current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, _FILE_IMPORT_DISABLED)

    limits = ImportLimits(
        max_import_rows=MAX_IMPORT_ROWS,
        max_parse_rows=MAX_PARSE_ROWS,
        max_upload_mb=min(settings.max_upload_mb, 25),
    )
    now = datetime.datetime.now(tz=datetime.UTC)
    # ONE boundary for the dedup read AND the staged-payload write.
    try:
        async with open_family_cipher(
            session, family_id, current.principal, reason="stage a file import"
        ) as cipher:
            preview = await stage_import(
                session,
                family_id=family_id,
                member_id=member_id,
                cipher=cipher,
                requested_by=current.user.id,
                format=chosen,
                detection=guess.detection,
                filename=filename,
                samples=samples,
                parse_errors=parse_errors,
                parse_issues=list(result.issues),
                parse_limit_reached=result.parse_limit_reached,
                limits=limits,
                now=now,
            )
    except ImportDedupWindowTooLarge:
        await session.rollback()
        raise _import_dedup_refusal() from None
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.import_run_create,
        family_id=family_id,
        resource=str(preview.run_id),
        reason=f"staged {preview.staged} reading(s) from {chosen}",
    )
    await session.commit()
    return preview


@router.post(
    "/measurements/import/{run_id}/commit",
    dependencies=[Depends(_reject_measurement_import_commit_fields)],
    response_model=ImportRunOut,
    responses={
        422: {
            "model": MeasurementSchemaValidationResponse | ImportDedupWindowTooLargeOut,
            "description": (
                "Invalid fields or supplied server-derived fields, or history grew past "
                "100,000 existing readings in the file's span (import_dedup_window_too_large); "
                "the run stays pending."
            ),
        }
    },
)
async def commit_measurement_import(
    family_id: uuid.UUID,
    run_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> ImportRunOut:
    """Write a staged import. Takes NO body — the run already carries everything.

    200, not 201: the resource this returns has existed since the preview.

    The run's ``member_id`` is IMMUTABLE. Changing the person re-runs the PREVIEW on the
    client, because every figure on the preview card (`duplicates`, `staged`, `truncated`,
    the per-metric ranges) was computed by deduping against that member's history — writing
    the same payload elsewhere would leave all of them false.

    Dedup is re-run here: history may have moved since the preview (another device synced,
    a second tab committed), and anything found is folded into the run's `duplicates` so the
    completed row still satisfies rows == created + duplicates + rejected_count.
    """
    # 404, not 403 — same feature-flag convention as the preview endpoint above
    # and as app/api/integrations.py:90,147,175.
    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await refresh_current_user(session, current)
    await require_profile_source_write(session, family_id=family_id, acting_user_id=current.user_id)
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    if not await integration_enabled_for(session, "file_import", current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, _FILE_IMPORT_DISABLED)

    now = datetime.datetime.now(tz=datetime.UTC)
    try:
        result = await commit_import(
            session,
            family_id=family_id,
            run_id=run_id,
            principal=current.principal,
            acting_user_id=current.user_id,
            now=now,
        )
        run = result.run
        await _bump_source(session, family_id, result.source_id, result.created)
        await record_audit(
            session,
            actor_type=current.principal.actor_type,
            actor_id=current.principal.actor_id,
            action=AuditAction.import_run_commit,
            family_id=family_id,
            resource=str(run.id),
            reason=f"imported {result.created} reading(s) from {run.format}",
        )
        out = ImportRunOut.model_validate(run)
        await session.commit()
    except HTTPException:
        raise
    except ImportDedupWindowTooLarge:
        # Before the generic handler: the run stays pending with its counts and staged
        # bytes (the rollback undoes nothing but this attempt), never a failed save.
        await session.rollback()
        raise _import_dedup_refusal() from None
    except Exception:
        # A run left `pending` after a write error would keep offering a Commit button that
        # can never succeed. Flip it to `failed` in its own transaction, then re-raise.
        await session.rollback()
        await mark_import_run_failed(session, run_id, family_id=family_id)
        raise

    if result.created:
        await publish_change(redis, family_id, "measurements")
    await publish_respelled_reminders(session, redis, family_id)
    if result.mirrored:
        await publish_member_families(
            session, redis, current.user_id, "measurements", skip=family_id
        )
    # Always — history gained a row whatever the counts were. The hyphen matches the GET
    # path and is the exact string web's RealtimeBridge, Android's AppRoot when(resource)
    # and the iOS equivalent all subscribe to.
    await publish_change(redis, family_id, "import-runs")
    return out


@router.get("/import-runs", response_model=ImportRunListOut)
async def list_import_runs(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> ImportRunListOut:
    """This unit's file-import history, newest first.

    READ tier on purpose: a viewer may read what has been imported; only the two write
    endpoints are member-tier. Deliberately NOT flag-gated either — history of imports that
    already happened stays readable when an operator switches new imports off.

    `pending` rows are ALWAYS excluded: they are transient staging, never history.

    Tier-0 only. This selects COLUMNS, not ORM entities, and never touches
    `staged_ciphertext` (deferred(), so touching it under async
    raises MissingGreenlet) — which is why the whole list costs zero boundary opens.
    """
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = (
        select(
            ImportRun.id,
            ImportRun.member_id,
            ImportRun.format,
            ImportRun.filename,
            ImportRun.status,
            ImportRun.rows,
            ImportRun.created,
            ImportRun.duplicates,
            ImportRun.skipped,
            ImportRun.truncated,
            ImportRun.rejected_count,
            ImportRun.source_id,
            ImportRun.created_at,
            ImportRun.completed_at,
        )
        .where(ImportRun.family_id == family_id, ImportRun.status != "pending")
        # `id` is a real tiebreak, not decoration. `created_at` is
        # server_default=func.now(), which renders CURRENT_TIMESTAMP on SQLite — one-second
        # resolution — so two imports in the same second would otherwise come back in
        # whatever order the planner felt like, and the same request could reshuffle the
        # list between two page loads.
        .order_by(ImportRun.created_at.desc(), ImportRun.id.desc())
        .limit(limit)
    )
    if member_id is not None:
        stmt = stmt.where(ImportRun.member_id == member_id)
    rows = (await session.execute(stmt)).mappings().all()
    return ImportRunListOut(
        runs=[ImportRunOut.model_validate(dict(r)) for r in rows],
        # Populated on EVERY response, including an empty one: the Import data page reads
        # its "up to N MB" / "up to N readings" hero copy from here before any file exists.
        limits=ImportLimits(
            max_import_rows=MAX_IMPORT_ROWS,
            max_parse_rows=MAX_PARSE_ROWS,
            max_upload_mb=min(get_settings().max_upload_mb, 25),
        ),
    )
