"""Lab / test-result endpoints: catalog, panels, and per-analyte trends.

Panels and analytes are decrypted through the audited boundary on read so the
client can render values, reference ranges, and abnormal flags, and chart an
analyte over time.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    resolve_member_selector,
)
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.lab import LabPanel
from app.realtime import publish_change
from app.schemas import (
    LabPanelCreate,
    LabPanelOut,
    LabPanelUpdate,
    LabTrendPoint,
    PhenoAgeContributorOut,
    PhenoAgeOut,
)
from app.schemas.read_budgets import (
    CLINICAL_HISTORY_RESPONSES,
    CLINICAL_HISTORY_TOO_LARGE_MESSAGE,
    HISTORY_RESPONSES,
)
from app.security.envelope import PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    set_next_cursor,
)
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.lab import (
    ClinicalHistoryTooLarge,
    PanelContent,
    ResultInput,
    analyte_series_page,
    create_panel,
    delete_panel,
    list_panels,
    list_panels_page,
    phenoage_for_member,
    resolve_flag,
    stored_ref_source,
    update_panel,
)
from app.services.lab import (
    result_out as _result_out,
)
from app.services.lab_catalog import catalog_payload
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.private_egress import creation_private
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT
from app.services.supplement import account_day

router = APIRouter(prefix="/families/{family_id}", tags=["labs"])


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _panel_out(panel: LabPanel, content: PanelContent, results: list) -> LabPanelOut:
    return LabPanelOut(
        id=panel.id,
        member_id=panel.member_id,
        document_id=panel.document_id,
        panel_type=panel.panel_type,
        panel_name=content.panel_name,
        collected_on=panel.collected_on,
        fasting=panel.fasting,
        source=panel.source,
        lab_name=content.lab_name,
        notes=content.notes,
        exclude_from_processing=panel.exclude_from_processing,
        results=[_result_out(r, d) for r, d in results],
        created_at=panel.created_at,
    )


async def _read_panel(
    session: AsyncSession, family_id: uuid.UUID, panel: LabPanel, current: CurrentUser
) -> LabPanelOut:
    panels = await list_panels(
        session, family_id, panel.member_id, current.principal, panel_id=panel.id
    )
    match = next((t for t in panels if t[0].id == panel.id), None)
    if match is None:  # pragma: no cover - the caller holds the row
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "panel vanished")
    return _panel_out(*match)


@router.get("/lab-catalog")
async def get_lab_catalog(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
) -> dict:
    """Common analytes (units + typical reference ranges) and panel templates."""
    return catalog_payload()


@router.post(
    "/lab-panels",
    response_description="Original create result or previously committed acknowledgement",
    response_model=LabPanelOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_lab_panel(
    family_id: uuid.UUID,
    req: LabPanelCreate,
    request: Request,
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
    redis=Depends(get_redis),
) -> LabPanelOut:
    await get_member(session, family_id, req.member_id)
    if req.document_id is not None:
        doc = await session.get(Document, req.document_id)
        if doc is None or doc.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "linked document not found")

    # A form's retry after a lost response answers with the panel the first attempt
    # created — every analyte decrypted and flagged like any read — instead of a second panel
    # that doubles every point on the analyte's trend chart.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("lab_panel", family_id),
        resource=LabPanel,
        subject={LabPanel.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        replayed = await session.get(LabPanel, reservation.resource_id)
        if replayed is None or replayed.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "panel not found")
        return await _read_panel(session, family_id, replayed, current)

    # A panel that doesn't say starts as the family's "Private by default" says.
    private = await creation_private(
        session, family_id=family_id, explicit=req.exclude_from_processing
    )
    panel = await create_panel(
        session,
        family_id=family_id,
        member_id=req.member_id,
        panel_type=req.panel_type,
        collected_on=req.collected_on,
        fasting=req.fasting,
        source=req.source,
        document_id=req.document_id,
        content=PanelContent(panel_name=req.panel_name, lab_name=req.lab_name, notes=req.notes),
        exclude_from_processing=private,
        results=[
            ResultInput(
                analyte=r.analyte,
                value=r.value,
                value_text=r.value_text,
                unit=r.unit,
                ref_low=r.ref_low,
                ref_high=r.ref_high,
                ref_text=r.ref_text,
                ref_source=r.ref_source,
                flag=r.flag,
                notes=r.notes,
            )
            for r in req.results
        ],
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = panel.id
    await session.commit()
    await publish_change(redis, family_id, "lab-panels")
    if req.document_id is not None:
        await publish_change(redis, family_id, "documents")

    # Re-read decrypted for the response.
    return await _read_panel(session, family_id, panel, current)


@router.get("/lab-panels", response_model=list[LabPanelOut], responses=HISTORY_RESPONSES)
async def list_lab_panels(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[LabPanelOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    page = await list_panels_page(
        session,
        family_id,
        member_id,
        current.principal,
        route="lab-panels",
        limit=limit,
        cursor=cursor,
    )
    set_next_cursor(response, page)
    return [_panel_out(p, c, r) for p, c, r in page.items]


@router.get("/lab-results", response_model=list[LabTrendPoint], responses=HISTORY_RESPONSES)
async def get_analyte_trend(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID = Query(...),
    # Bounded to the shape the Tier-0 column actually stores (String(60), slug-cased): a
    # longer or differently-shaped value can never match a row, so accepting it only spends
    # an index lookup on input that is definitionally garbage.
    analyte: str = Query(..., min_length=1, max_length=60, pattern=r"^[a-z0-9_]+$"),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    resolved_member: FamilyMember | None = Depends(resolve_member_selector),
) -> list[LabTrendPoint]:
    """An analyte's values over time (across panels) for charting: one page, ascending within
    the page; ``X-Next-Cursor`` continues to OLDER results. ``id`` is the result's own id."""
    page = await analyte_series_page(
        session, family_id, member_id, analyte, current.principal, limit=limit, cursor=cursor
    )
    set_next_cursor(response, page)
    return [
        LabTrendPoint(
            id=r.id,
            panel_id=r.panel_id,
            collected_on=r.collected_on,
            value=d.get("value"),
            unit=d.get("unit"),
            ref_low=d.get("ref_low"),
            ref_high=d.get("ref_high"),
            ref_source=stored_ref_source(d),
            flag=resolve_flag(d, r.analyte),
        )
        for r, d in page.items
    ]


@router.get(
    "/members/{member_id}/biological-age",
    response_model=PhenoAgeOut,
    responses=CLINICAL_HISTORY_RESPONSES,
)
async def get_biological_age(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> PhenoAgeOut:
    """Levine 2018 PhenoAge from the member's recent bloodwork.

    **404 when it cannot be computed** rather than a partial or imputed number — the nine
    markers must all be present and fresh, and the person must have a birth date. A read,
    so `require_family_access` (viewers included); the decrypt is audited in the service.
    """
    await get_member(session, family_id, member_id)
    try:
        result = await phenoage_for_member(
            session,
            family_id,
            member_id,
            current.principal,
            today=account_day(current.user.timezone, _now()),
        )
    except ClinicalHistoryTooLarge:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "clinical_history_too_large",
                "message": CLINICAL_HISTORY_TOO_LARGE_MESSAGE,
            },
        ) from None
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="not enough recent bloodwork to estimate biological age",
        )
    return PhenoAgeOut(
        phenotypic_age=result.phenotypic_age,
        chronological_age=result.chronological_age,
        age_delta=result.age_delta,
        headline=result.headline,
        contributors=[
            PhenoAgeContributorOut(
                key=c.key,
                label=c.label,
                value=c.value,
                unit=c.unit,
                direction=c.direction,
                effect_years=c.effect_years,
                detail=c.detail,
            )
            for c in result.contributors
        ],
    )


@router.patch("/lab-panels/{panel_id}", response_model=LabPanelOut)
async def update_lab_panel(
    family_id: uuid.UUID,
    panel_id: uuid.UUID,
    req: LabPanelUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> LabPanelOut:
    """Edit a recorded panel. Without this the only way to fix a mistyped value or a wrong
    reference range was to delete the whole panel and retype every analyte."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    panel = await session.get(LabPanel, panel_id)
    if panel is None or panel.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "panel not found")
    if req.document_id is not None:
        doc = await session.get(Document, req.document_id)
        if doc is None or doc.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "linked document not found")

    # Panel content is one encrypted unit, so a partial edit still re-encrypts the whole of
    # it — read the current values through the boundary and overlay only what was sent.
    content: PanelContent | None = None
    if {"panel_name", "lab_name", "notes"} & req.model_fields_set:
        existing = next(
            (
                c
                for p, c, _ in await list_panels(
                    session, family_id, panel.member_id, current.principal, panel_id=panel.id
                )
                if p.id == panel.id
            ),
            None,
        )
        if existing is None:  # sealed private, and these keys can't open it
            raise PrivateSlotUnavailableError("this private panel can't be opened")
        base = existing
        content = PanelContent(
            panel_name=req.panel_name if req.panel_name is not None else base.panel_name,
            lab_name=req.lab_name if "lab_name" in req.model_fields_set else base.lab_name,
            notes=req.notes if "notes" in req.model_fields_set else base.notes,
        )

    await update_panel(
        session,
        panel,
        principal=current.principal,
        content=content,
        results=(
            [
                ResultInput(
                    analyte=r.analyte,
                    value=r.value,
                    value_text=r.value_text,
                    unit=r.unit,
                    ref_low=r.ref_low,
                    ref_high=r.ref_high,
                    ref_text=r.ref_text,
                    ref_source=r.ref_source,
                    flag=r.flag,
                    notes=r.notes,
                )
                for r in req.results
            ]
            if req.results is not None
            else None
        ),
        panel_type=req.panel_type,
        collected_on=req.collected_on,
        fasting=req.fasting,
        source=req.source,
        exclude_from_processing=req.exclude_from_processing,
        **({"document_id": req.document_id} if "document_id" in req.model_fields_set else {}),
    )
    await session.commit()
    await publish_change(redis, family_id, "lab-panels")

    panels = await list_panels(
        session, family_id, panel.member_id, current.principal, panel_id=panel.id
    )
    match = next((t for t in panels if t[0].id == panel.id), None)
    if match is None:  # pragma: no cover - just updated
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "panel vanished")
    return _panel_out(*match)


@router.delete("/lab-panels/{panel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_lab_panel(
    family_id: uuid.UUID,
    panel_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    panel = await session.get(LabPanel, panel_id)
    if panel is None or panel.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "panel not found")
    await delete_panel(session, panel, current.principal)
    await session.commit()
    await publish_change(redis, family_id, "lab-panels")
