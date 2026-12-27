"""Clinical assessments — completed standardized questionnaires (PHQ-9, GAD-7, …).

The questionnaire definitions are Tier-0 reference data served for the clients to
render (``GET .../questionnaire-catalog``). A completed assessment's answers + score
are Tier-1, encrypted through the audited boundary; scoring is authoritative
server-side (one definition — see ``app/services/questionnaire_catalog.py``).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_redis, require_family_access, require_family_member
from app.models.assessment import Assessment
from app.models.audit import ActorType, AuditAction
from app.models.schedule import EventType
from app.realtime import publish_change
from app.schemas import (
    AssessmentCreate,
    AssessmentOut,
    AssessmentUpdate,
    QuestionnaireCatalogOut,
)
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.tno_metadata import (
    candidate_index_tokens,
    is_tno_v3_family,
    open_tno_grant_cipher,
)
from app.services import assessment as assessment_service
from app.services import questionnaire_catalog as qcatalog
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.schedule import has_self_log_reminder_notifications

router = APIRouter(prefix="/families/{family_id}", tags=["assessments"])

# An unfiltered list must not return — and decrypt — every assessment ever recorded. Rows
# already come back newest-first, so a default cap is the whole fix; an explicit `limit`
# still opts into more.
DEFAULT_LIST_LIMIT = 500


def _assessment_out(a: Assessment, data: dict, *, hydrate_orm: bool = True) -> AssessmentOut:
    answers = {k: int(v) for k, v in (data.get("answers") or {}).items()}
    q_key = assessment_service.stored_questionnaire_key(a, data)
    if hydrate_orm and q_key != a.questionnaire_key:
        set_committed_value(a, "questionnaire_key", q_key)
    # ONE resolver for a stored payload's risk fields, shared with the physician report so
    # the two can never disagree about a pre-flag row (see assessment.resolve_stored).
    severity, band_severity, flags = assessment_service.resolve_stored(q_key, data)
    return AssessmentOut(
        id=a.id,
        member_id=a.member_id,
        questionnaire_key=q_key,
        taken_on=a.taken_on,
        score=int(data.get("score", 0)),
        max_score=int(data.get("max_score", 0)),
        interpretation=data.get("interpretation"),
        severity=severity,
        band_severity=band_severity,
        flags=flags,
        answers=answers,
        notes=data.get("notes"),
        created_at=a.created_at,
    )


@router.get("/questionnaire-catalog", response_model=QuestionnaireCatalogOut)
async def get_questionnaire_catalog(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
) -> dict:
    """The standardized questionnaires the clients render (questions + scoring bands +
    item flags), plus the crisis resources for this account's country — Tier-0 reference
    data, served rather than baked into clients so it stays correctable."""
    return qcatalog.catalog_payload(current.user.country)


@router.get("/assessments", response_model=list[AssessmentOut])
async def list_assessments(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None = Query(default=None),
    questionnaire_key: str | None = Query(default=None),
    start: datetime.date | None = Query(
        default=None, description="Only assessments taken on/after this date."
    ),
    end: datetime.date | None = Query(
        default=None, description="Only assessments taken on/before this date."
    ),
    limit: int | None = Query(
        default=None, ge=1, le=100000, description="Cap DB rows (most-recent N)."
    ),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[AssessmentOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    stmt = select(Assessment).where(Assessment.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(Assessment.member_id == member_id)
    if questionnaire_key is not None:
        if await is_tno_v3_family(session, family_id):
            tc = await open_tno_grant_cipher(session, family_id)
            try:
                q_tokens = candidate_index_tokens(tc, "questionnaire_key", questionnaire_key)
            finally:
                tc.close()
            stmt = stmt.where(Assessment.questionnaire_key.in_(q_tokens))
        else:
            stmt = stmt.where(Assessment.questionnaire_key == questionnaire_key)
    if start is not None:
        stmt = stmt.where(Assessment.taken_on >= start)
    if end is not None:
        stmt = stmt.where(Assessment.taken_on <= end)
    stmt = stmt.order_by(Assessment.taken_on.desc())
    stmt = stmt.limit(limit if limit is not None else DEFAULT_LIST_LIMIT)
    rows = list((await session.execute(stmt)).scalars())
    if not rows:
        return []
    out: list[AssessmentOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read assessments", for_write=False
    ) as c:

        def _decrypt_all() -> list[AssessmentOut]:
            # One thread hop for the whole decrypt loop (AES-GCM releases the GIL)
            # so a large assessment history doesn't stall the event loop.
            decoded: list[AssessmentOut] = []
            for a in rows:
                data = json.loads(
                    c.decrypt_str(a.payload_ciphertext, context=a.aad_context("payload_ciphertext"))
                )
                decoded.append(_assessment_out(a, data, hydrate_orm=False))
            return decoded

        out = await asyncio.to_thread(_decrypt_all)
        for a, item in zip(rows, out, strict=True):
            if item.questionnaire_key != a.questionnaire_key:
                set_committed_value(a, "questionnaire_key", item.questionnaire_key)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.assessment_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/assessments",
    response_description="Original create result or previously committed acknowledgement",
    response_model=AssessmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_assessment(
    family_id: uuid.UUID,
    req: AssessmentCreate,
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
) -> AssessmentOut:
    await get_member(session, family_id, req.member_id)
    caller_id = current.user.id  # before reserve(): its race path expires loaded objects
    reservation = await reserve(
        session,
        request,
        caller_id,
        form_endpoint("assessment", family_id),
        resource=Assessment,
        subject={Assessment.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        replayed = (
            await session.execute(
                select(Assessment).where(
                    Assessment.id == reservation.resource_id, Assessment.family_id == family_id
                )
            )
        ).scalar_one_or_none()
        if replayed is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "assessment not found")
        async with open_family_cipher(
            session, family_id, current.principal, reason="read assessments"
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    replayed.payload_ciphertext, context=replayed.aad_context("payload_ciphertext")
                )
            )
        result = _assessment_out(replayed, payload)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(caller_id),
            action=AuditAction.assessment_read,
            family_id=family_id,
            resource=str(replayed.id),
        )
        await session.commit()
        return result
    notifications_changed = await has_self_log_reminder_notifications(
        session,
        family_id,
        req.member_id,
        EventType.assessment,
        {req.taken_on},
        questionnaire_key=req.questionnaire_key,
    ) and not await assessment_service.satisfied_assessment_days(
        session, {(req.member_id, req.questionnaire_key, req.taken_on)}, family_id=family_id
    )
    try:
        assessment, payload = await assessment_service.create_assessment(
            session,
            family_id=family_id,
            member_id=req.member_id,
            questionnaire_key=req.questionnaire_key,
            taken_on=req.taken_on,
            answers=req.answers,
            notes=req.notes,
            principal=current.principal,
        )
    except ValueError as exc:
        # Unknown questionnaire or invalid answers (validated against the catalog).
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if reservation is not None:
        reservation.resource_id = assessment.id
    await session.commit()
    await publish_change(redis, family_id, "assessments")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _assessment_out(assessment, payload)


@router.patch("/assessments/{assessment_id}", response_model=AssessmentOut)
async def update_assessment(
    family_id: uuid.UUID,
    assessment_id: uuid.UUID,
    req: AssessmentUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> AssessmentOut:
    """Correct a recorded take's date and/or note.

    Without this the only way to fix a mistyped date was delete-and-redo, which destroys
    Tier-1 answers that exist nowhere else. Answers,
    score, band and flags are immutable here by design — see ``AssessmentUpdate``.
    """
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    a = await session.get(Assessment, assessment_id, populate_existing=True)
    if a is None or a.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "assessment not found")

    fields = req.model_dump(exclude_unset=True)
    # A PATCH carrying no fields is a READ, not an edit — but it still decrypts this take's
    # Tier-1 answers to build the response, so it is audited as one. Deliberately ONE path
    # through the boundary: an early return for the no-op case left a decrypt of medical
    # data with no action-level audit row beside a mutating path that had one, and the two
    # would drift again the next time either side is touched.
    changed = bool(fields)
    taken_on = fields.get("taken_on") or a.taken_on
    notifications_changed = taken_on != a.taken_on and await has_self_log_reminder_notifications(
        session,
        family_id,
        a.member_id,
        EventType.assessment,
        {a.taken_on, taken_on},
        questionnaire_key=a.questionnaire_key,
    )

    async with open_family_cipher(
        session,
        family_id,
        current.principal,
        reason="edit assessment" if changed else "read assessment",
    ) as c:
        data = json.loads(
            c.decrypt_str(a.payload_ciphertext, context=a.aad_context("payload_ciphertext"))
        )
        if "notes" in fields:
            data["notes"] = fields["notes"]
            # Re-seal under the SAME AAD context — the row id is unchanged, so the
            # ciphertext stays bound to it.
            a.payload_ciphertext = c.encrypt_str(
                json.dumps(data), context=a.aad_context("payload_ciphertext")
            )
    if fields.get("taken_on") is not None:
        a.taken_on = fields["taken_on"]

    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.assessment_update if changed else AuditAction.assessment_read,
        family_id=family_id,
        resource=str(assessment_id),
    )
    await session.commit()
    # A no-op must not fan a realtime invalidation out to every connected client.
    if changed:
        await publish_change(redis, family_id, "assessments")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _assessment_out(a, data)


@router.delete("/assessments/{assessment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_assessment(
    family_id: uuid.UUID,
    assessment_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    a = await session.get(Assessment, assessment_id)
    if a is None or a.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "assessment not found")
    notifications_changed = await has_self_log_reminder_notifications(
        session,
        family_id,
        a.member_id,
        EventType.assessment,
        {a.taken_on},
        questionnaire_key=a.questionnaire_key,
    )
    await session.delete(a)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.assessment_delete,
        family_id=family_id,
        resource=str(assessment_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "assessments")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
