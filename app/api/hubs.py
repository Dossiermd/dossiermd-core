"""DIY condition hubs — user-built dashboards over one person's data.

``hub_id`` is a string because a
template hub nobody has customised is VIRTUAL (``r:<record_uuid>:<n>``) — its id must never
carry a condition key (it would land in access logs).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_flag,
)
from app.localization import is_valid_timezone
from app.models.audit import AuditAction
from app.models.hub import Hub
from app.realtime import publish_change
from app.schemas.hubs import (
    HubCreate,
    HubDataOut,
    HubDataRequest,
    HubOut,
    HubPayload,
    HubSeriesOut,
    HubSharePreviewOut,
    HubSummaryOut,
    HubTemplateOut,
    HubUpdate,
    HubVersionConflict,
    HubVersionConflictResponse,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.hubs.catalog import list_series
from app.services.hubs.context import DecryptBudget
from app.services.hubs.display import DisplayPrefs, series_unit_for_display
from app.services.hubs.egress import hub_blocked, share_plan
from app.services.hubs.resolve import journal_readable_for, resolve_request
from app.services.hubs.store import (
    encrypt_payload,
    get_view,
    inherited_for_record,
    list_views,
    member_in_family,
    repoint_shadow_share_links,
    repoint_share_links,
)
from app.services.hubs.templates import (
    CONDITION_HUBS,
    TEMPLATES_BY_KEY,
    default_tiles,
    hub_seed_title,
    template_out,
)
from app.services.hubs.validate import check_hub_quota, next_position, validate_for_write
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.private_egress import lock_source_egress_families
from app.services.ratelimit import rate_limit

router = APIRouter(
    prefix="/families/{family_id}",
    tags=["hubs"],
    dependencies=[Depends(require_flag("condition_hubs"))],
)

HubId = Path(min_length=1, max_length=80)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def _require_hub_builder(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID
) -> None:
    await require_target_policy(
        session,
        PolicyActor(current.user.id),
        family_id,
        "hub_builder",
        PolicyAction("write", "hub"),
    )


async def _audit(
    session: AsyncSession,
    current: CurrentUser,
    action: AuditAction,
    family_id: uuid.UUID,
    hub_id: str,
    reason: str | None = None,
) -> None:
    # resource = the hub id only — never its title (titles can name a condition).
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=action,
        family_id=family_id,
        resource=hub_id,
        reason=reason,
    )


@router.get("/hub-templates", response_model=list[HubTemplateOut])
async def list_hub_templates(
    family_id: uuid.UUID, current: CurrentUser = Depends(require_family_access)
) -> list[HubTemplateOut]:
    return [template_out(t) for t in CONDITION_HUBS]


@router.get("/members/{member_id}/hubs", response_model=list[HubSummaryOut])
async def list_member_hubs(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[HubSummaryOut]:
    await member_in_family(session, family_id, member_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="list hubs", for_write=False
    ) as cipher:
        views = await list_views(session, cipher, family_id, member_id)
    return [v.summary() for v in views]


@router.get("/hubs/{hub_id}", response_model=HubOut)
async def get_hub(
    family_id: uuid.UUID,
    hub_id: str = HubId,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> HubOut:
    async with open_family_cipher(
        session, family_id, current.principal, reason="open hub", for_write=False
    ) as cipher:
        view = await get_view(session, cipher, family_id, hub_id)
    return view.out()


async def _lock_hub_sources(
    session: AsyncSession,
    family_id: uuid.UUID,
    hub_id: str | None,
    *,
    record_id: uuid.UUID | None = None,
    member_id: uuid.UUID | None = None,
) -> None:
    """Hold source rows before opening or modifying a derived layout (including rebinds)."""
    from app.services.hubs.store import _not_found, hub_source_metadata
    from app.services.private_egress import EgressPurpose, SourceRef, sources_eligible

    refs = (
        await hub_source_metadata(session, family_id=family_id, hub_id=hub_id, member_id=member_id)
        if hub_id
        else ()
    )
    if record_id is not None:
        if member_id is None and refs:
            member_id = refs[0].member_id
        refs += (SourceRef("medical_records", record_id, member_id),)
    if refs and not await sources_eligible(
        session,
        family_id=family_id,
        sources=refs,
        member_ids=frozenset(ref.member_id for ref in refs if ref.member_id is not None),
        purpose=EgressPurpose.COPY_OF_RECORD,
    ):
        raise _not_found()


@router.post(
    "/members/{member_id}/hubs",
    response_description="Original create result or previously committed acknowledgement",
    response_model=HubOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_hub(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    body: HubCreate,
    request: Request,
    response: Response,
    _flag: CurrentUser = Depends(require_flag("condition_hubs", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> HubOut:
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _require_hub_builder(session, current, family_id)
    await member_in_family(session, family_id, member_id)
    caller_id = current.user.id  # reserve's concurrent replay path can expire ORM objects
    reservation = await reserve(session, request, caller_id, form_endpoint("hub", family_id))
    if isinstance(reservation, Replayed):
        async with open_family_cipher(
            session, family_id, current.principal, reason="open hub"
        ) as cipher:
            view = await get_view(session, cipher, family_id, str(reservation.resource_id))
        if view.member_id != member_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "hub not found")
        response.status_code = reservation.status_code
        return view.out()
    await _lock_hub_sources(
        session, family_id, body.from_hub_id, record_id=body.record_id, member_id=member_id
    )
    await check_hub_quota(session, family_id, member_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="create hub"
    ) as cipher:
        record_id = body.record_id
        inherited_private = False
        if body.mode == "blank":
            payload = HubPayload(title=body.title or "", tiles=[])
            customized = True
        elif body.mode == "template":
            template = TEMPLATES_BY_KEY.get(body.template_key or "")
            if template is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={"code": "hub_unknown_template", "message": "Unknown template."},
                )
            payload = HubPayload(
                title=body.title or hub_seed_title(template),  # == HubTemplateOut.title
                template_key=template.key,
                tiles=default_tiles(template),
            )
            customized = body.title is not None
        else:  # fork
            source = await get_view(session, cipher, family_id, body.from_hub_id or "")
            if source.member_id != member_id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "hub not found")
            payload = source.payload.model_copy(
                update={
                    "title": (body.title or f"{source.payload.title} (copy)")[:120],
                    "template_key": None,
                }
            )
            record_id = body.record_id or source.record_id
            inherited_private = source.inherited_private
            customized = True
        await validate_for_write(session, family_id, member_id, payload, record_id)
        now = _now()
        row = Hub(
            id=uuid.uuid4(),
            family_id=family_id,
            member_id=member_id,
            record_id=record_id,
            inherited_private=inherited_private
            or await inherited_for_record(session, family_id, member_id, record_id),
            position=await next_position(session, family_id, member_id),
            hidden=False,
            customized=customized,
            version=1,
            created_by_user_id=caller_id,
            created_at=now,
            updated_at=now,
            payload_ciphertext=b"",
        )
        encrypt_payload(cipher, row, payload)
        session.add(row)
        await session.flush()
        view = await get_view(session, cipher, family_id, str(row.id))
        await repoint_shadow_share_links(session, family_id, view)
    if reservation is not None:
        reservation.resource_id = row.id
    await _audit(session, current, AuditAction.hub_create, family_id, str(row.id), body.mode)
    await session.commit()
    await publish_change(redis, family_id, "hubs")
    return view.out()


@router.put(
    "/hubs/{hub_id}",
    response_model=HubOut,
    responses={409: {"model": HubVersionConflictResponse, "description": "Hub version conflict"}},
)
async def update_hub(
    family_id: uuid.UUID,
    body: HubUpdate,
    hub_id: str = HubId,
    _flag: CurrentUser = Depends(require_flag("condition_hubs", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> HubOut:
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _require_hub_builder(session, current, family_id)
    await _lock_hub_sources(session, family_id, hub_id, record_id=body.record_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="update hub"
    ) as cipher:
        view = await get_view(session, cipher, family_id, hub_id)
        if body.version != view.version:
            # Frozen 409 body: {"detail": HubVersionConflict}.
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=HubVersionConflict(current=view.out()).model_dump(mode="json"),
            )
        payload = HubPayload(
            title=body.title,
            template_key=view.payload.template_key,
            default_window=body.default_window,
            tiles=body.tiles,
        )
        record_id = body.record_id if "record_id" in body.model_fields_set else view.record_id
        await validate_for_write(session, family_id, view.member_id, payload, record_id)
        now = _now()
        position = body.position
        if position is not None:
            collision = select(Hub.id).where(
                Hub.family_id == family_id,
                Hub.member_id == view.member_id,
                Hub.position == position,
            )
            if view.row is not None:
                collision = collision.where(Hub.id != view.row.id)
            if (await session.execute(collision.limit(1))).first() is not None:
                position = await next_position(session, family_id, view.member_id)
        if view.row is None:  # saving a virtual template hub creates its row
            await check_hub_quota(session, family_id, view.member_id)
            row = Hub(
                id=uuid.uuid4(),
                family_id=family_id,
                member_id=view.member_id,
                record_id=record_id,
                position=(
                    position
                    if position is not None
                    else await next_position(session, family_id, view.member_id)
                ),
                hidden=False,
                customized=True,
                version=1,
                created_by_user_id=current.user.id,
                created_at=now,
                updated_at=now,
                payload_ciphertext=b"",
            )
            session.add(row)
        else:
            row = view.row
            row.record_id = record_id
            if position is not None:
                row.position = position
            row.customized = True
            row.version = row.version + 1
            row.updated_at = now
        row.inherited_private = view.inherited_private or await inherited_for_record(
            session, family_id, view.member_id, record_id
        )
        encrypt_payload(cipher, row, payload)
        await session.flush()
        saved = await get_view(session, cipher, family_id, str(row.id))
        if view.is_virtual:
            # The hub was saved: its own aliases follow it even when the PUT moved it to
            # another condition, or a later shadow of the old one would inherit its links.
            await repoint_share_links(
                session, family_id, [view.id, str(view.record_id)], str(row.id)
            )
        await repoint_shadow_share_links(session, family_id, saved)
        out = saved.out()
    await _audit(session, current, AuditAction.hub_update, family_id, str(row.id))
    await session.commit()
    await publish_change(redis, family_id, "hubs")
    return out


@router.delete("/hubs/{hub_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_hub(
    family_id: uuid.UUID,
    hub_id: str = HubId,
    revert: bool = False,
    _flag: CurrentUser = Depends(require_flag("condition_hubs", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _lock_hub_sources(session, family_id, hub_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="delete hub"
    ) as cipher:
        view = await get_view(session, cipher, family_id, hub_id)
        if view.condition_locked:
            raise PrivateSlotUnavailableError("the hub's condition can't be opened")
    if revert and view.restorable_id is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "code": "hub_not_restorable",
                "message": (
                    "This hub can no longer go back to its template. You can delete it instead."
                ),
            },
        )
    if view.row is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "code": "hub_is_virtual",
                "message": "A template hub can be hidden, not deleted.",
            },
        )
    if view.restorable_id is not None:
        await repoint_share_links(session, family_id, [view.id], view.restorable_id)
    if revert and view.inherited_private:
        # Preserve the ancestry row while restoring the template's visible layout.
        from app.services.hubs.store import condition_records, template_payload, templates_for

        async with open_family_cipher(
            session, family_id, current.principal, reason="update hub"
        ) as cipher:
            records = await condition_records(session, cipher, family_id, view.member_id)
            rec = next(r for r in records if r.id == view.record_id)
            template = next(t for t in templates_for(rec) if t.key == view.payload.template_key)
            view.row.inherited_private = True
            encrypt_payload(cipher, view.row, template_payload(template, rec))
            view.row.customized = False
            view.row.hidden = False
            view.row.version += 1
    else:
        await session.delete(view.row)
    await _audit(session, current, AuditAction.hub_delete, family_id, view.id)
    await session.commit()
    await publish_change(redis, family_id, "hubs")


@router.post("/hubs/{hub_id}/hide", response_model=HubSummaryOut)
async def hide_hub(
    family_id: uuid.UUID,
    hub_id: str = HubId,
    _flag: CurrentUser = Depends(require_flag("condition_hubs", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> HubSummaryOut:
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _lock_hub_sources(session, family_id, hub_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="hide hub"
    ) as cipher:
        view = await get_view(session, cipher, family_id, hub_id)
        now = _now()
        if view.row is None:  # remember the dismissal with a (non-customised) row
            await check_hub_quota(session, family_id, view.member_id)
            row = Hub(
                id=uuid.uuid4(),
                family_id=family_id,
                member_id=view.member_id,
                record_id=view.record_id,
                inherited_private=view.inherited_private,
                position=await next_position(session, family_id, view.member_id),
                hidden=True,
                customized=False,
                version=1,
                created_by_user_id=current.user.id,
                created_at=now,
                updated_at=now,
                payload_ciphertext=b"",
            )
            encrypt_payload(cipher, row, view.payload)
            session.add(row)
        else:
            row = view.row
            row.hidden = True
            row.version = row.version + 1
            row.updated_at = now
        await session.flush()
        saved = await get_view(session, cipher, family_id, str(row.id))
        if view.is_virtual:
            await repoint_share_links(
                session, family_id, [view.id, str(view.record_id)], str(row.id)
            )
        await repoint_shadow_share_links(session, family_id, saved)
        out = saved.summary()
    await _audit(session, current, AuditAction.hub_hide, family_id, str(row.id), "hide")
    await session.commit()
    await publish_change(redis, family_id, "hubs")
    return out


@router.post("/hubs/{hub_id}/unhide", response_model=HubSummaryOut)
async def unhide_hub(
    family_id: uuid.UUID,
    hub_id: str = HubId,
    _flag: CurrentUser = Depends(require_flag("condition_hubs", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> HubSummaryOut:
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _lock_hub_sources(session, family_id, hub_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="unhide hub"
    ) as cipher:
        view = await get_view(session, cipher, family_id, hub_id)
        if view.row is None or not view.row.hidden:
            return view.summary()
        row = view.row
        if not row.customized and not view.inherited_private and view.restorable_id is not None:
            # Drop a dismissal only while its virtual template can still be restored.
            await repoint_share_links(session, family_id, [view.id], view.restorable_id)
            await session.delete(row)
            await session.flush()
            out = (await get_view(session, cipher, family_id, view.restorable_id)).summary()
        else:
            row.hidden = False
            row.version = row.version + 1
            row.updated_at = _now()
            await session.flush()
            saved = await get_view(session, cipher, family_id, str(row.id))
            await repoint_shadow_share_links(session, family_id, saved)
            out = saved.summary()
    await _audit(session, current, AuditAction.hub_hide, family_id, view.id, "unhide")
    await session.commit()
    await publish_change(redis, family_id, "hubs")
    return out


@router.get("/members/{member_id}/hub-series", response_model=list[HubSeriesOut])
async def list_hub_series(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[HubSeriesOut]:
    await member_in_family(session, family_id, member_id)
    journal = await journal_readable_for(
        session,
        family_id,
        member_id,
        mode="app",
        reader_user_id=current.user.id,
        principal=current.principal,
    )
    async with open_family_cipher(
        session, family_id, current.principal, reason="list hub series", for_write=False
    ) as cipher:
        out = await list_series(
            session,
            cipher,
            family_id,
            member_id,
            journal_readable=journal,
            budget=DecryptBudget(get_settings().hub_decrypt_budget),
        )
    await session.commit()
    prefs = DisplayPrefs(
        current.user.unit_system, current.user.country, current.user.temperature_unit
    )
    return [
        s.model_copy(update={"unit": series_unit_for_display(s.ref, s.unit, prefs)}) for s in out
    ]


@router.post("/members/{member_id}/hub-data", response_model=HubDataOut)
async def resolve_hub_data(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    body: HubDataRequest,
    _flag: CurrentUser = Depends(require_flag("condition_hubs", action=PolicyAction("read"))),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> HubDataOut:
    """A READ that uses POST only because an unsaved tile list is too long for a query
    string. Viewer + demo sessions may call it (reasoned allowlist entries in the
    viewer-permissions walker and the demo write-deny sweep)."""
    await rate_limit(redis, f"hubdata:{current.user.id}", limit=120, window_seconds=60)
    await member_in_family(session, family_id, member_id)
    out = await resolve_request(
        session,
        family_id=family_id,
        member_id=member_id,
        principal=current.principal,
        reader_user_id=current.user.id,
        hub_id=body.hub_id,
        tiles=body.tiles,
        window=body.window,
        tz=_zone(body.tz, current.user.timezone),
        # Web print asks for exactly what a share link would carry. Asking for
        # LESS data needs no extra role. Until an egress planner exists inside
        # resolve_request, egress mode is the resolvers' own egress filtering.
        mode="egress" if body.egress else "app",
        # In-app tiles show measurements in the reader's Measurements-page units; egress
        # (print) stays canonical like a share link (hubs/display.py).
        display=DisplayPrefs(
            current.user.unit_system, current.user.country, current.user.temperature_unit
        ),
    )
    await session.commit()  # the boundary's audit rows
    return out


@router.get("/hubs/{hub_id}/share-preview", response_model=HubSharePreviewOut)
async def hub_share_preview(
    family_id: uuid.UUID,
    hub_id: str = HubId,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> HubSharePreviewOut:
    if await hub_blocked(session, family_id=family_id, hub_id=hub_id):
        return HubSharePreviewOut(blocked=True, included=[], tiles=[], dropped=[])
    # The OWNER's list: names of dropped items appear here and nowhere else.
    async with open_family_cipher(
        session, family_id, current.principal, reason="hub share preview", for_write=False
    ) as cipher:
        view = await get_view(session, cipher, family_id, hub_id, exclude_private=True)
        plan = await share_plan(
            session,
            cipher,
            family_id,
            view.member_id,
            view.record_id,
            view.payload.tiles,
            include_drop_names=True,
            today=_now().astimezone(_zone(None, current.user.timezone)).date(),
        )
    await _audit(session, current, AuditAction.hub_share_preview, family_id, view.id)
    await session.commit()
    return HubSharePreviewOut(
        blocked=plan.blocked, included=plan.included, tiles=plan.tiles, dropped=plan.dropped
    )


def _zone(requested: str | None, account: str | None) -> ZoneInfo:
    """Request tz → account tz → UTC. Validated against the PINNED tzdata (never
    zoneinfo.available_timezones(), which is host-dependent)."""
    if requested:
        if requested != "UTC" and not is_valid_timezone(requested):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "unknown timezone")
        return ZoneInfo(requested)
    if account and is_valid_timezone(account):
        return ZoneInfo(account)
    return ZoneInfo("UTC")
