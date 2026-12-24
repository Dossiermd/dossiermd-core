"""Device-sealed outward sharing (ADR-0061).

In a ``tno_v3`` family the server holds no standing family key, so an outward copy (doctor
link, document link, scheduled run, emergency snapshot) is assembled during an authenticated
request that carries the member's grant, returned to the member's device, sealed there under
a key the server never sees, and uploaded as ciphertext. This module owns the server half:

* reserving a blob and recording its Tier-0 source manifest (``outward_sources``);
* checking and storing an upload (owner, lease, header, flags, size, family budget);
* the view-time manifest check (one ``sources_eligible`` call, batched by kind, fail closed);
* retiring copies when a source turns private or is deleted, a link is revoked, a schedule
  or grant changes, or the copy expires; and the sweep that deletes their bytes.

Nothing here decrypts a sealed copy, and no key, salt-derived secret, verifier or token is
ever logged or written to an audit row.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from collections.abc import Iterable
from typing import Any, NoReturn

from fastapi import HTTPException, status
from sqlalchemy import delete, func, insert, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.models.audit import ActorType, AuditAction
from app.models.breakglass import BreakGlassGrant
from app.models.document import DocumentShareLink
from app.models.outward import (
    BLOB_DELETED,
    BLOB_READY,
    BLOB_RELEASED,
    BLOB_RESERVED,
    EmergencySnapshot,
    OutwardBlob,
    OutwardSource,
    ReportScheduleRun,
)
from app.models.report import ProfileShareLink, ReportSchedule
from app.security import outward_seal as seal
from app.services.blobstore import BACKEND_DB, blob_store_for, get_blob_store
from app.services.output_encoding import content_disposition
from app.services.outward_manifest import EMPTY_KIND, SERIES_KIND, Manifest
from app.services.private_egress import EgressPurpose, SourceRef, sources_eligible

logger = logging.getLogger(__name__)

SEALING_V1 = "v1"
LEASE = datetime.timedelta(minutes=10)
#: A prepared copy older than this is rebuilt on the next trigger.
FRESH = datetime.timedelta(hours=24)
MANIFEST_CAP = 20_000
MAX_SEALED_REPORT_BYTES = 8 * 1024 * 1024
DOCUMENT_ENVELOPE_SLACK = 64 * 1024
FAMILY_SEALED_CAP = 1024 * 1024 * 1024
#: Bytes a family's live sealed copies may take at once.

PURPOSE_REPORT = "report"
PURPOSE_DOCUMENT = "document"
PURPOSE_SCHEDULE = "schedule"
PURPOSE_EMERGENCY = "emergency"
#: Copies built by the report assembler, whose manifest must be non-empty or marked empty.
REPORT_BUILT = frozenset({PURPOSE_REPORT, PURPOSE_SCHEDULE, PURPOSE_EMERGENCY})


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _aware(value: datetime.datetime) -> datetime.datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=datetime.UTC)


def outward_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code, {"code": code, "message": message})


# --- who may prepare ------------------------------------------------------------------------


async def require_sealing_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Sealed copies exist for device-held (``tno_v3``) families only; a server-custody
    family keeps its live links unchanged."""
    from app.security.tno_metadata import is_tno_v3_family

    if not await is_tno_v3_family(session, family_id):
        raise outward_error(
            status.HTTP_409_CONFLICT,
            "sealing_not_available",
            "This family's reports are shared as live links.",
        )


def refuse_hub_copy() -> NoReturn:
    """A hub's tiles resolve sources the copy's manifest does not yet record, so a sealed hub copy
    could never go stale. Refused until the manifest covers them (tracked as an issue)."""
    raise HTTPException(status.HTTP_409_CONFLICT, {"code": "sealed_hub_unavailable"})


def require_grant_scope(family_id: uuid.UUID, *, private: bool) -> None:
    """A prepare request carries a grant with the standard slot only,
    unless it is a private emergency snapshot, which needs the private slot (428
    ``vault_private_key_required`` without it). 428 ``vault_locked`` when the request carries
    no grant at all."""
    from app.security.grant_context import (
        resolve_vault_bundle_for_family,
        vault_private_key_required_exception,
    )

    bundle = resolve_vault_bundle_for_family(family_id)
    try:
        has_private = bundle.dk_private is not None
    finally:
        bundle.zeroize()
    if private and not has_private:
        # The same typed 428 every other private-slot refusal answers, so a device's grant
        # interceptor re-sends once with DK_Private (a device without it stops there).
        raise vault_private_key_required_exception(
            family_id=family_id,
            message="This copy includes private records; prepare it from a device that holds them.",
        )
    if not private and has_private:
        raise outward_error(
            status.HTTP_400_BAD_REQUEST,
            "grant_scope_too_wide",
            "Send only the standard key with this request.",
        )


# --- reserve --------------------------------------------------------------------------------


def flags_for(purpose: str, *, password: bool) -> int:
    if purpose in (PURPOSE_REPORT, PURPOSE_DOCUMENT):
        return seal.FLAG_LINK_KEY | (seal.FLAG_PASSWORD if password else 0)
    if purpose == PURPOSE_SCHEDULE:
        return seal.FLAG_PASSWORD
    return seal.FLAG_LINK_KEY


async def reserve_blob(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    purpose: str,
    subject_member_id: uuid.UUID | None,
    flags: int,
    as_of: datetime.datetime,
    expires_at: datetime.datetime,
    built_by_user_id: uuid.UUID,
    owner_id: uuid.UUID | None,
    manifest: Manifest,
    include_private: bool = False,
    position: int | None = None,
) -> OutwardBlob:
    """A reserved, leased blob with its manifest. 413 ``report_too_large`` past the cap."""
    if len(manifest) > MANIFEST_CAP:
        raise outward_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "report_too_large",
            "This report is too large to share. Choose a shorter window.",
        )
    if flags not in seal.ALLOWED_FLAGS[purpose]:
        raise ValueError("flags not allowed for purpose")
    blob = OutwardBlob(
        id=uuid.uuid4(),
        family_id=family_id,
        purpose=purpose,
        subject_member_id=subject_member_id,
        state=BLOB_RESERVED,
        flags=flags,
        include_private=include_private,
        as_of=as_of,
        built_by_user_id=built_by_user_id,
        lease_expires_at=_now() + LEASE,
        expires_at=expires_at,
        owner_id=owner_id,
        position=position,
    )
    session.add(blob)
    await session.flush()
    rows: list[dict[str, Any]] = [
        {
            "id": uuid.uuid4(),
            "blob_id": blob.id,
            "family_id": family_id,
            "kind": ref.kind,
            "source_id": ref.source_id,
            "member_id": ref.member_id,
        }
        for ref in manifest.refs
    ]
    rows += [
        {
            "id": uuid.uuid4(),
            "blob_id": blob.id,
            "family_id": family_id,
            "kind": SERIES_KIND,
            "member_id": member_id,
            "metric_type": metric_type,
            "custom_metric": custom_metric,
        }
        for member_id, metric_type, custom_metric in manifest.series
    ]
    if purpose in REPORT_BUILT and not rows and manifest.assembled:
        # The assembly ran under the collector and rendered nothing: say so, so the view-time
        # check can tell this copy from one whose build never noted its sources.
        rows.append(
            {"id": uuid.uuid4(), "blob_id": blob.id, "family_id": family_id, "kind": EMPTY_KIND}
        )
    if subject_member_id is not None:
        # The subject itself rides the manifest, so a person erasure finds every copy.
        rows.append(
            {
                "id": uuid.uuid4(),
                "blob_id": blob.id,
                "family_id": family_id,
                "kind": "family_members",
                "source_id": subject_member_id,
                "member_id": subject_member_id,
            }
        )
    # One executemany needs one key set per row.
    full = [
        {"source_id": None, "member_id": None, "metric_type": None, "custom_metric": None, **row}
        for row in rows
    ]
    for start in range(0, len(full), 1000):
        await session.execute(insert(OutwardSource), full[start : start + 1000])
    return blob


# --- upload ---------------------------------------------------------------------------------


def max_envelope_bytes(purpose: str) -> int:
    if purpose == PURPOSE_DOCUMENT:
        from app.config import get_settings

        return get_settings().max_upload_mb * 1024 * 1024 + DOCUMENT_ENVELOPE_SLACK
    return MAX_SEALED_REPORT_BYTES


def storage_ref(family_id: uuid.UUID, blob_id: uuid.UUID) -> str:
    return f"outward/{family_id}/{blob_id.hex}.dmos"


async def lock_reserved_blob(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    blob_id: uuid.UUID,
    user_id: uuid.UUID,
    lock: bool = True,
) -> OutwardBlob:
    """The reserved copy an upload names: this caller's, still reserved, and within its
    lease. The upload checks it unlocked before reading a byte of the body, then again
    locked (after the family lock) before storing."""
    query = select(OutwardBlob).where(OutwardBlob.id == blob_id, OutwardBlob.family_id == family_id)
    if lock:
        query = query.with_for_update()
    blob = await session.scalar(query.execution_options(populate_existing=True))
    if blob is None or blob.built_by_user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sealed copy not found")
    if blob.state != BLOB_RESERVED:
        raise outward_error(
            status.HTTP_409_CONFLICT, "blob_not_reserved", "This copy was already uploaded."
        )
    if blob.lease_expires_at is None or _aware(blob.lease_expires_at) <= _now():
        raise outward_error(
            status.HTTP_409_CONFLICT, "lease_expired", "This copy expired. Prepare it again."
        )
    return blob


def envelope_too_large() -> HTTPException:
    return outward_error(
        status.HTTP_413_CONTENT_TOO_LARGE, "envelope_too_large", "This copy is too large."
    )


async def store_upload(session: AsyncSession, *, blob: OutwardBlob, body: bytes) -> OutwardBlob:
    """Check and store one envelope for a blob ``lock_reserved_blob`` returned under the
    family lock. The caller commits; an offloaded object sits at the
    blob's own deterministic ref, so the sweep finds it even when that commit never happens."""
    family_id = blob.family_id
    if len(body) > max_envelope_bytes(blob.purpose):
        raise envelope_too_large()
    try:
        head = seal.parse_header(body)
    except seal.EnvelopeError:
        raise outward_error(
            status.HTTP_400_BAD_REQUEST, "envelope_invalid", "This copy could not be read."
        ) from None
    if head.blob_id != blob.id or head.purpose != blob.purpose or head.flags != blob.flags:
        raise outward_error(
            status.HTTP_400_BAD_REQUEST,
            "envelope_mismatch",
            "This copy does not match its reservation.",
        )
    # The family's sealed-storage budget: the caller holds the family lock (quota.lock_family),
    # so the sum and this write are one step and two uploads cannot both fit under the cap.
    in_use = await session.scalar(
        select(func.coalesce(func.sum(OutwardBlob.size_bytes), 0)).where(
            OutwardBlob.family_id == family_id,
            OutwardBlob.state.in_((BLOB_READY, BLOB_RELEASED)),
        )
    )
    if int(in_use or 0) + len(body) > FAMILY_SEALED_CAP:
        raise outward_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "sealed_storage_full",
            "This family has too many shared copies open. Revoke some and try again.",
        )
    store = get_blob_store()
    if store.backend == BACKEND_DB:
        blob.ciphertext = body
        blob.storage_ref = None
    else:
        ref = storage_ref(family_id, blob.id)
        await store.put(ref, body)
        blob.storage_ref = ref
    blob.storage_backend = store.backend
    blob.size_bytes = len(body)
    blob.state = BLOB_READY
    return blob


async def read_blob_bytes(session: AsyncSession, blob: OutwardBlob) -> bytes:
    if blob.storage_backend in (None, BACKEND_DB):
        data = await session.scalar(select(OutwardBlob.ciphertext).where(OutwardBlob.id == blob.id))
        if data is None:
            raise LookupError("sealed copy has no bytes")
        return bytes(data)
    if blob.storage_ref is None:
        raise LookupError("sealed copy has no bytes")
    return await blob_store_for(blob.storage_backend).get(blob.storage_ref)


async def claim_blob(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    blob_id: uuid.UUID,
    user_id: uuid.UUID,
    purpose: str,
) -> OutwardBlob:
    """The uploaded blob an activate call names: this caller's, this purpose, uploaded, and
    within its lease. Clears the lease (the copy now belongs to its owner row)."""
    blob = await session.scalar(
        select(OutwardBlob)
        .where(OutwardBlob.id == blob_id, OutwardBlob.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if blob is None or blob.built_by_user_id != user_id or blob.purpose != purpose:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sealed copy not found")
    if blob.state != BLOB_READY:
        raise outward_error(
            status.HTTP_409_CONFLICT, "blob_not_uploaded", "Upload the copy before activating it."
        )
    if blob.lease_expires_at is None or _aware(blob.lease_expires_at) <= _now():
        raise outward_error(
            status.HTTP_409_CONFLICT, "lease_expired", "This copy expired. Prepare it again."
        )
    blob.lease_expires_at = None
    return blob


# --- view-time manifest check ---------------------------------------------------------------


async def manifest_eligible(session: AsyncSession, blob: OutwardBlob) -> bool:
    """Every manifest entry is still eligible, checked with one batched
    ``sources_eligible`` call (one query per kind). Any error fails closed."""
    try:
        rows = (
            await session.execute(
                select(
                    OutwardSource.kind,
                    OutwardSource.source_id,
                    OutwardSource.member_id,
                ).where(OutwardSource.blob_id == blob.id, OutwardSource.family_id == blob.family_id)
            )
        ).all()
        refs: set[SourceRef] = set()
        members: set[uuid.UUID] = set()
        recorded = False  # a source, a series or the empty marker
        for kind, source_id, member_id in rows:
            if member_id is not None:
                members.add(member_id)
            if kind in (SERIES_KIND, EMPTY_KIND):
                recorded = True
            if kind in (SERIES_KIND, EMPTY_KIND, "family_members") or source_id is None:
                continue
            recorded = True
            refs.add(SourceRef(kind, source_id, member_id))
        if blob.purpose in REPORT_BUILT and not recorded:
            # A report copy that names nothing it was built from cannot be shown fresh.
            return False
        if blob.subject_member_id is not None:
            members.add(blob.subject_member_id)
        purpose = (
            EgressPurpose.COPY_OF_RECORD if blob.include_private else EgressPurpose.PUBLIC_SHARE
        )
        return await sources_eligible(
            session,
            family_id=blob.family_id,
            sources=tuple(refs),
            member_ids=frozenset(members),
            purpose=purpose,
            check_scan=blob.purpose == PURPOSE_DOCUMENT,
        )
    except Exception:  # noqa: BLE001 — fail closed, never serve on an unexpected error
        logger.warning("outward manifest check failed closed", exc_info=False)
        return False


def blob_servable(blob: OutwardBlob | None, family_id: uuid.UUID) -> bool:
    return (
        blob is not None
        and blob.family_id == family_id
        and blob.state in (BLOB_READY, BLOB_RELEASED)
        and blob.lease_expires_at is None
        and _aware(blob.expires_at) > _now()
    )


# --- retire ---------------------------------------------------------------------------------


async def retire_blobs(
    session: AsyncSession,
    blob_ids: Iterable[uuid.UUID],
    *,
    reason: str,
    family_id: uuid.UUID,
) -> int:
    """Tombstone sealed copies in the caller's transaction: bytes in the database go at once,
    offloaded bytes go in the sweep (retried). Owners lose their pointer: a prepared run or a
    snapshot reappears as pending work, a link reads as unavailable."""
    ids = [bid for bid in set(blob_ids) if bid is not None]
    if not ids:
        return 0
    live = list(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.id.in_(ids),
                OutwardBlob.family_id == family_id,
                OutwardBlob.state != BLOB_DELETED,
            )
        )
    )
    if not live:
        return 0
    await session.execute(
        update(OutwardBlob)
        .where(OutwardBlob.id.in_(live))
        .values(state=BLOB_DELETED, ciphertext=None, lease_expires_at=None)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(OutwardSource)
        .where(OutwardSource.blob_id.in_(live))
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(EmergencySnapshot)
        .where(EmergencySnapshot.blob_id.in_(live))
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        update(ReportScheduleRun)
        .where(
            ReportScheduleRun.blob_id.in_(live),
            ReportScheduleRun.state.in_(("reserved", "prepared")),
        )
        .values(state="cleared", blob_id=None)
        .execution_options(synchronize_session=False)
    )
    now = _now()
    for model in (ProfileShareLink, DocumentShareLink):
        await session.execute(
            update(model)
            .where(model.blob_id.in_(live), model.revoked_at.is_(None))
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
    await session.execute(
        update(DocumentShareLink)
        .where(
            DocumentShareLink.id.in_(
                select(OutwardBlob.owner_id).where(
                    OutwardBlob.id.in_(live), OutwardBlob.purpose == PURPOSE_DOCUMENT
                )
            ),
            DocumentShareLink.revoked_at.is_(None),
        )
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    await record_audit(
        session,
        actor_type=ActorType.worker,
        actor_id="outward",
        action=AuditAction.outward_blob_delete,
        family_id=family_id,
        reason=reason,
        details=AuditDetails(count=len(live)),
    )
    return len(live)


async def retire_link_blobs(
    session: AsyncSession, link: ProfileShareLink | DocumentShareLink, *, reason: str
) -> int:
    """A revoked link's sealed copies (one, or one per collection file)."""
    ids = set(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.family_id == link.family_id,
                OutwardBlob.owner_id == link.id,
            )
        )
    )
    if link.blob_id is not None:
        ids.add(link.blob_id)
    return await retire_blobs(session, ids, reason=reason, family_id=link.family_id)


async def retire_sealed_for_sources(
    session: AsyncSession, *, family_id: uuid.UUID, refs: Iterable[SourceRef]
) -> int:
    """every sealed copy whose manifest names one of ``refs`` is retired, plus any
    copy whose link a privacy transition has just revoked. Called by ``retire_source_egress``
    and the delete paths; the caller owns the commit."""
    refs = list(refs)
    ids: set[uuid.UUID] = set()
    pairs = [(ref.kind, ref.source_id) for ref in refs if ref.source_id is not None]
    for start in range(0, len(pairs), 500):
        ids.update(
            await session.scalars(
                select(OutwardSource.blob_id).where(
                    OutwardSource.family_id == family_id,
                    tuple_(OutwardSource.kind, OutwardSource.source_id).in_(
                        pairs[start : start + 500]
                    ),
                )
            )
        )
    series = [ref for ref in refs if ref.kind == SERIES_KIND and ref.member_id is not None]
    for ref in series:
        ids.update(
            await session.scalars(
                select(OutwardSource.blob_id).where(
                    OutwardSource.family_id == family_id,
                    OutwardSource.kind == SERIES_KIND,
                    OutwardSource.member_id == ref.member_id,
                )
            )
        )
    for model in (ProfileShareLink, DocumentShareLink):
        ids.update(
            await session.scalars(
                select(model.blob_id).where(
                    model.family_id == family_id,
                    model.sealing.is_not(None),
                    model.revoked_at.is_not(None),
                    model.blob_id.is_not(None),
                )
            )
        )
    ids.update(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.family_id == family_id,
                OutwardBlob.purpose == PURPOSE_DOCUMENT,
                OutwardBlob.state != BLOB_DELETED,
                OutwardBlob.owner_id.in_(
                    select(DocumentShareLink.id).where(
                        DocumentShareLink.family_id == family_id,
                        DocumentShareLink.revoked_at.is_not(None),
                    )
                ),
            )
        )
    )
    return await retire_blobs(session, ids, reason="source retired", family_id=family_id)


#: One changed measurement series: (member, metric, earliest changed reading). ``metric``
#: None matches every series of the person (a bulk delete by source).
SeriesChange = tuple[uuid.UUID, Any, datetime.datetime | None]


async def retire_sealed_for_series(
    session: AsyncSession, *, family_id: uuid.UUID, changes: Iterable[SeriesChange]
) -> int:
    """An edit or delete of a reading retires every sealed copy
    that charted that series and was built at or after the reading's time (an older copy
    never showed it). Matched on the series, not the person alone. The caller commits."""
    ids: set[uuid.UUID] = set()
    for member_id, metric, at in changes:
        query = (
            select(OutwardSource.blob_id)
            .join(OutwardBlob, OutwardBlob.id == OutwardSource.blob_id)
            .where(
                OutwardSource.family_id == family_id,
                OutwardSource.kind == SERIES_KIND,
                OutwardSource.member_id == member_id,
                OutwardBlob.family_id == family_id,
                OutwardBlob.state != BLOB_DELETED,
            )
        )
        if metric is not None:
            # Matched on the metric only: a custom series' stored name may be a blind index in
            # one place and plain text in another, so every custom series of the person
            # counts as the same one here (a little wider, never narrower).
            query = query.where(OutwardSource.metric_type == str(getattr(metric, "value", metric)))
        if at is not None:
            query = query.where(OutwardBlob.as_of >= at)
        ids.update(await session.scalars(query))
    return await retire_blobs(session, ids, reason="series changed", family_id=family_id)


async def retire_member_blobs(
    session: AsyncSession, *, family_id: uuid.UUID, member_id: uuid.UUID, reason: str
) -> int:
    """A person's erasure: every copy about them or naming them in its manifest."""
    ids = set(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.family_id == family_id,
                OutwardBlob.subject_member_id == member_id,
            )
        )
    )
    ids.update(
        await session.scalars(
            select(OutwardSource.blob_id).where(
                OutwardSource.family_id == family_id, OutwardSource.member_id == member_id
            )
        )
    )
    return await retire_blobs(session, ids, reason=reason, family_id=family_id)


async def retire_schedule_runs(
    session: AsyncSession, schedule: ReportSchedule, *, reason: str
) -> int:
    """A schedule edited, paused, resealed or deleted: its unsent prepared run goes."""
    ids: set[uuid.UUID] = {
        blob_id
        for blob_id in await session.scalars(
            select(ReportScheduleRun.blob_id).where(
                ReportScheduleRun.schedule_id == schedule.id,
                ReportScheduleRun.state.in_(("reserved", "prepared")),
            )
        )
        if blob_id is not None
    }
    ids.update(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.family_id == schedule.family_id,
                OutwardBlob.purpose == PURPOSE_SCHEDULE,
                OutwardBlob.state.in_((BLOB_RESERVED, BLOB_READY)),
                OutwardBlob.owner_id.in_(
                    select(ReportScheduleRun.id).where(
                        ReportScheduleRun.schedule_id == schedule.id,
                        ReportScheduleRun.state.in_(("reserved", "prepared")),
                    )
                ),
            )
        )
    )
    count = await retire_blobs(session, ids, reason=reason, family_id=schedule.family_id)
    await session.execute(
        delete(ReportScheduleRun)
        .where(
            ReportScheduleRun.schedule_id == schedule.id,
            ReportScheduleRun.state.in_(("reserved", "prepared", "cleared")),
        )
        .execution_options(synchronize_session=False)
    )
    return count


async def retire_grant_blobs(session: AsyncSession, grant: BreakGlassGrant, *, reason: str) -> int:
    """A grant switched off, deleted or severed: its snapshot and any released copy go."""
    ids = set(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.family_id == grant.family_id,
                OutwardBlob.purpose == PURPOSE_EMERGENCY,
                OutwardBlob.owner_id == grant.id,
            )
        )
    )
    return await retire_blobs(session, ids, reason=reason, family_id=grant.family_id)


# --- sweep ----------------------------------------------------------------------------------


async def sweep_outward(session: AsyncSession, *, limit: int = 500) -> dict[str, int]:
    """The cron half: expire leases and copies, retire copies of revoked links,
    then delete tombstoned bytes from storage and drop their rows. Each pass commits."""
    now = _now()
    stale = list(
        (
            await session.execute(
                select(OutwardBlob.id, OutwardBlob.family_id)
                .where(
                    OutwardBlob.state != BLOB_DELETED,
                    or_(
                        OutwardBlob.expires_at <= now,
                        OutwardBlob.lease_expires_at <= now,
                    ),
                )
                .limit(limit)
            )
        ).all()
    )
    retired = 0
    by_family: dict[uuid.UUID, set[uuid.UUID]] = {}
    for blob_id, family_id in stale:
        by_family.setdefault(family_id, set()).add(blob_id)
    for family_id, ids in by_family.items():
        retired += await retire_blobs(session, ids, reason="expiry", family_id=family_id)
    # Unactivated sealed link rows whose lease passed are removed outright.
    for model in (ProfileShareLink, DocumentShareLink):
        await session.execute(
            delete(model)
            .where(
                model.sealing.is_not(None),
                model.activated_at.is_(None),
                model.created_at <= now - LEASE,
            )
            .execution_options(synchronize_session=False)
        )
    # Copies whose link was revoked by a path that did not retire them.
    revoked: dict[uuid.UUID, set[uuid.UUID]] = {}
    for model in (ProfileShareLink, DocumentShareLink):
        rows = await session.execute(
            select(model.family_id, model.blob_id)
            .join(OutwardBlob, OutwardBlob.id == model.blob_id)
            .where(
                OutwardBlob.state != BLOB_DELETED,
                or_(model.revoked_at.is_not(None), model.expires_at <= now),
            )
            .limit(limit)
        )
        for family_id, linked in rows.all():
            if linked is not None:
                revoked.setdefault(family_id, set()).add(linked)
    for family_id, ids in revoked.items():
        retired += await retire_blobs(session, ids, reason="revoked", family_id=family_id)
    await session.commit()
    tombstones = list(
        await session.scalars(
            select(OutwardBlob).where(OutwardBlob.state == BLOB_DELETED).limit(limit)
        )
    )
    deleted = 0
    active = get_blob_store()
    for blob in tombstones:
        if blob.storage_backend not in (None, BACKEND_DB) and blob.storage_ref:
            target: tuple[Any, str] | None = (
                blob_store_for(blob.storage_backend),
                blob.storage_ref,
            )
        elif blob.storage_ref is None and active.backend != BACKEND_DB:
            # Never recorded as stored: an upload whose commit failed after the object was
            # written leaves it at the blob's deterministic ref. Deleting a missing object
            # is a no-op on every off-database store.
            target = (active, storage_ref(blob.family_id, blob.id))
        else:
            target = None
        if target is not None:
            try:
                await target[0].delete(target[1])
            except Exception:  # noqa: BLE001 — retried on the next sweep
                logger.warning("outward blob storage delete deferred")
                continue
        await session.delete(blob)
        deleted += 1
    await session.commit()
    return {"retired": retired, "deleted": deleted}


# --- public reads ---------------------------------------------------------------------------


async def sealed_auth_gate(
    redis: Any, *, link_id: uuid.UUID, verifier: bytes | None, presented: str | None
) -> None:
    """the ``x-share-auth`` proof of a password-protected sealed copy, under the same
    wrong-password budget as an unsealed link (app/api/public.py): only a wrong proof is
    charged, so a missing one costs nothing and a right one can open every slice. The limit
    fails CLOSED: while its counter cannot be read or written the link answers 503, since
    the proof check is fast and would otherwise allow unlimited online guesses."""
    from app.services.ratelimit import FailureLimit

    if verifier is None:
        return
    if not presented:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "password_required")
    guesses = FailureLimit(
        redis,
        f"sharepw:{link_id}",
        limit=12,
        window_seconds=60,
        fail_closed=True,
        unavailable=lambda: HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "password_check_unavailable",
            headers={"Retry-After": "5"},
        ),
    )
    await guesses.check()
    if not seal.verify_auth(presented, verifier):
        await guesses.record_failure()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "password_incorrect")


def sealed_meta_fields(
    *, auth_salt: bytes | None, blob: OutwardBlob | None, family_id: uuid.UUID
) -> dict[str, Any]:
    """The no-PHI fields a recipient page needs before opening a sealed copy."""
    if blob is None or not blob_servable(blob, family_id):
        return {"sealed": True, "as_of": None, "kdf": None, "needs_link_key": False}
    kdf = (
        {"salt": seal.b64u(bytes(auth_salt)), "params": seal.KDF_PARAMS}
        if auth_salt is not None
        else None
    )
    return {
        "sealed": True,
        "as_of": blob.as_of,
        "kdf": kdf,
        "needs_link_key": bool(blob.flags & seal.FLAG_LINK_KEY),
    }


NO_STORE = {"cache-control": "no-store", "pragma": "no-cache"}
SEALED_HEADERS = {
    "cache-control": "no-store",
    "pragma": "no-cache",
    "content-disposition": content_disposition("sealed.dmos"),
    "x-content-type-options": "nosniff",
}


def sealed_mint_required() -> HTTPException:
    """The legacy one-shot mint in a device-held family."""
    return outward_error(
        status.HTTP_409_CONFLICT,
        "sealed_mint_required",
        "Update the app to share from this family.",
    )


def rekey_required() -> HTTPException:
    return outward_error(
        status.HTTP_409_CONFLICT,
        "emergency_rekey_required",
        "Emergency access was used. Set new emergency keys before refreshing the copy.",
    )


async def refuse_released_epoch(
    session: AsyncSession, *, family_id: uuid.UUID, blob_id: uuid.UUID
) -> None:
    """Once an epoch's copy has been released, no snapshot upload is taken
    for the grant until the owner's device sets a new epoch."""
    row = (
        await session.execute(
            select(OutwardBlob.purpose, OutwardBlob.owner_id).where(
                OutwardBlob.id == blob_id, OutwardBlob.family_id == family_id
            )
        )
    ).one_or_none()
    if row is None or row.purpose != PURPOSE_EMERGENCY or row.owner_id is None:
        return
    released = await session.scalar(
        select(BreakGlassGrant.epoch_released).where(
            BreakGlassGrant.id == row.owner_id, BreakGlassGrant.family_id == family_id
        )
    )
    if released is None or released:
        raise rekey_required()


# --- pending work ---------------------------------------------------------------------------


async def pending_work(
    session: AsyncSession, *, family_id: uuid.UUID, user_id: uuid.UUID, private_keys: bool
) -> Any:
    """The sealed schedules and emergency snapshots this caller could
    prepare now. Only a caller who may mint a report link in this family sees any; a private
    emergency snapshot is listed only to the grant's creator, and only when the device says
    it holds the private key; a grant waiting for new keys only to its creator."""
    from app.models.report import ReportTemplate
    from app.schemas import OutwardPendingEmergency, OutwardPendingOut, OutwardPendingSchedule
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    out = OutwardPendingOut()
    if not await seal_ready(session, family_id):
        return out
    allowed = (
        await evaluate_target_policy(
            session, PolicyActor(user_id), family_id, "reports", PolicyAction("mint", "report")
        )
    ).allowed
    if not allowed:
        return out
    now = _now()
    schedules = list(
        await session.scalars(
            select(ReportSchedule)
            .join(ReportTemplate, ReportTemplate.id == ReportSchedule.template_id)
            .where(
                ReportSchedule.family_id == family_id,
                ReportSchedule.active.is_(True),
                ReportSchedule.sealing.is_not(None),
            )
            .order_by(ReportSchedule.next_run_at.asc())
        )
    )
    for schedule in schedules:
        reason = await _schedule_reason(session, schedule, now)
        if reason is not None:
            out.schedules.append(
                OutwardPendingSchedule(
                    schedule_id=schedule.id, run_for=schedule.next_run_at, reason=reason
                )
            )
    from app.deps import user_is_admin

    # Emergency copies are managed by whoever could create the grant: an owner/admin.
    grants = (
        list(
            await session.scalars(
                select(BreakGlassGrant).where(
                    BreakGlassGrant.family_id == family_id,
                    BreakGlassGrant.active.is_(True),
                )
            )
        )
        if await user_is_admin(session, user_id, family_id)
        else []
    )
    for grant in grants:
        if grant.include_private and (not private_keys or grant.created_by_user_id != user_id):
            continue
        reason = await _snapshot_reason(session, grant, now)
        if reason == "rekey_required" and grant.created_by_user_id != user_id:
            continue  # only the creator's device may set new keys
        if reason is not None:
            out.emergency.append(OutwardPendingEmergency(grant_id=grant.id, reason=reason))
    return out


async def seal_ready(session: AsyncSession, family_id: uuid.UUID) -> bool:
    from app.security.tno_metadata import is_tno_v3_family

    return bool(await is_tno_v3_family(session, family_id))


def _leased(blob: OutwardBlob | None, now: datetime.datetime) -> bool:
    return (
        blob is not None
        and blob.state == BLOB_RESERVED
        and blob.lease_expires_at is not None
        and _aware(blob.lease_expires_at) > now
    )


async def _schedule_reason(
    session: AsyncSession, schedule: ReportSchedule, now: datetime.datetime
) -> str | None:
    runs = list(
        await session.scalars(
            select(ReportScheduleRun)
            .where(
                ReportScheduleRun.schedule_id == schedule.id,
                ReportScheduleRun.state.in_(("reserved", "prepared", "cleared")),
            )
            .order_by(ReportScheduleRun.created_at.desc())
        )
    )
    if not runs:
        return "not_prepared"
    run = runs[0]
    blob = await session.get(OutwardBlob, run.blob_id) if run.blob_id else None
    if run.state == "cleared":
        return "cleared"
    if run.state == "reserved":
        return None if _leased(blob, now) else "not_prepared"
    if blob is None or blob.state != BLOB_READY:
        return "cleared"
    if _aware(blob.as_of) <= now - FRESH:
        return "stale"
    return None


async def _snapshot_reason(
    session: AsyncSession, grant: BreakGlassGrant, now: datetime.datetime
) -> str | None:
    if grant.wrapped_emergency_key is None or grant.epoch_released:
        return "rekey_required"
    reserved = await session.scalar(
        select(OutwardBlob)
        .where(
            OutwardBlob.family_id == grant.family_id,
            OutwardBlob.purpose == PURPOSE_EMERGENCY,
            OutwardBlob.owner_id == grant.id,
            OutwardBlob.state == BLOB_RESERVED,
        )
        .order_by(OutwardBlob.created_at.desc())
        .limit(1)
    )
    if _leased(reserved, now):
        return None
    snapshot = await session.get(EmergencySnapshot, grant.id)
    if snapshot is None or snapshot.epoch != grant.key_epoch:
        return "not_prepared"
    blob = await session.get(OutwardBlob, snapshot.blob_id)
    if blob is None or blob.state != BLOB_READY:
        return "cleared"
    if _aware(blob.as_of) <= now - FRESH:
        return "stale"
    return None
