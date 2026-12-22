"""Insurance endpoints (care admin) — policies, claims, and out-of-pocket expenses.

Tier-0 is dates/status/category + the member/policy/claim/document links; every amount, number,
provider and note is Tier-1. A renewal *reminder* is an ordinary client-created yearly calendar
event — no special server machinery. This domain never feeds the assistant/RAG. The
deductible/out-of-pocket tracker is computed CLIENT-SIDE (the server can't sum encrypted amounts).
"""

from __future__ import annotations

import datetime
import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy import Date, func, literal
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_flag,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.realtime import publish_change
from app.schemas import (
    InsuranceClaimCreate,
    InsuranceClaimOut,
    InsuranceClaimUpdate,
    InsurancePolicyCreate,
    InsurancePolicyOut,
    InsurancePolicyUpdate,
    MedicalExpenseCreate,
    MedicalExpenseOut,
    MedicalExpenseUpdate,
)
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.locks import FamilyBusy, acquire_family_crypto_lock, lock_clash_as
from app.services.feature_flags import PolicyAction
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    history_scope,
    read_history_page,
    set_next_cursor,
)
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.insurance import (
    CLAIM_TIER1,
    EXPENSE_TIER1,
    POLICY_TIER1,
    create_claim_from,
    create_expense_from,
    create_policy,
    family_claim,
    family_document,
    family_policy,
    tier1_payload,
    update_claim,
    update_expense,
)
from app.services.insurance import decrypt_payload as _decrypt
from app.services.insurance import merge_tier1 as _merge_tier1
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(
    prefix="/families/{family_id}",
    tags=["insurance"],
    # Held back from launch (see KNOWN_FLAGS). Router-level, so every route in this
    # module is gated — a new endpoint here cannot forget it.
    dependencies=[Depends(require_flag("insurance"))],
)


# --- ownership checks (IDOR: every reference must live in THIS family) --------


async def _check_member(session: AsyncSession, family_id: uuid.UUID, member_id) -> None:
    if member_id is None:
        return
    await get_member(session, family_id, member_id)


async def _check_policy(session: AsyncSession, family_id: uuid.UUID, policy_id) -> None:
    if policy_id is not None and await family_policy(session, family_id, policy_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "insurance policy not found")


async def _check_claim(session: AsyncSession, family_id: uuid.UUID, claim_id) -> None:
    if claim_id is not None and await family_claim(session, family_id, claim_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "insurance claim not found")


async def _check_document(session: AsyncSession, family_id: uuid.UUID, document_id) -> None:
    if document_id is not None and await family_document(session, family_id, document_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")


# --- policies ----------------------------------------------------------------


def _policy_out(p: InsurancePolicy, data: dict) -> InsurancePolicyOut:
    return InsurancePolicyOut(
        id=p.id,
        member_id=p.member_id,
        renewal_date=p.renewal_date,
        insurer=data.get("insurer", ""),
        policy_number=data.get("policy_number"),
        member_number=data.get("member_number"),
        coverage_notes=data.get("coverage_notes"),
        plan_name=data.get("plan_name"),
        group_number=data.get("group_number"),
        coverage_type=data.get("coverage_type"),
        premium=data.get("premium"),
        deductible=data.get("deductible"),
        out_of_pocket_max=data.get("out_of_pocket_max"),
        currency=data.get("currency"),
        created_at=p.created_at,
    )


@router.get(
    "/insurance-policies", response_model=list[InsurancePolicyOut], responses=HISTORY_RESPONSES
)
async def list_policies(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[InsurancePolicyOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [InsurancePolicy.family_id == family_id]
    if member_id is not None:
        where.append(InsurancePolicy.member_id == member_id)
    page = await read_history_page(
        session,
        model=InsurancePolicy,
        where=where,
        date_key=InsurancePolicy.created_at,
        date_kind="datetime",
        scope=history_scope("insurance-policies", family_id, member=member_id),
        limit=limit,
        cursor=cursor,
        ciphertext=[InsurancePolicy.payload_ciphertext],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    out: list[InsurancePolicyOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read insurance policies", for_write=False
    ) as cipher:
        for p in rows:
            out.append(_policy_out(p, _decrypt(cipher, p)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.insurance_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/insurance-policies",
    response_description="Original create result or previously committed acknowledgement",
    response_model=InsurancePolicyOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_insurance_policy(
    family_id: uuid.UUID,
    request: Request,
    req: InsurancePolicyCreate,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("write"))),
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
) -> InsurancePolicyOut:
    await _check_member(session, family_id, req.member_id)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("insurance_policy", family_id),
        resource=InsurancePolicy,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(InsurancePolicy, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "insurance policy not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        async with open_family_cipher(
            session, family_id, principal, reason="read insurance policies"
        ) as cipher:
            result = _policy_out(row, _decrypt(cipher, row))
        await session.commit()
        return result
    fields = req.model_dump()
    policy = await create_policy(
        session,
        family_id=family_id,
        member_id=req.member_id,
        renewal_date=req.renewal_date,
        principal=current.principal,
        **{k: fields.get(k) for k in POLICY_TIER1},
    )
    if reservation is not None:
        reservation.resource_id = policy.id
    await session.commit()
    await publish_change(redis, family_id, "insurance")
    return _policy_out(policy, tier1_payload(fields, POLICY_TIER1))


@router.patch("/insurance-policies/{policy_id}", response_model=InsurancePolicyOut)
async def update_insurance_policy(
    family_id: uuid.UUID,
    policy_id: uuid.UUID,
    req: InsurancePolicyUpdate,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> InsurancePolicyOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    policy = await session.get(InsurancePolicy, policy_id, populate_existing=True)
    if policy is None or policy.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "insurance policy not found")
    changes = req.model_dump(exclude_unset=True)
    if "member_id" in changes:
        await _check_member(session, family_id, changes["member_id"])
        policy.member_id = changes["member_id"]
    if "renewal_date" in changes:
        policy.renewal_date = changes["renewal_date"]
    async with open_family_cipher(
        session, family_id, current.principal, reason="update insurance policy"
    ) as cipher:
        data = _decrypt(cipher, policy)
        _merge_tier1(data, changes, POLICY_TIER1)
        policy.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=policy.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.insurance_update,
        family_id=family_id,
        resource=str(policy.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "insurance")
    return _policy_out(policy, data)


@router.delete("/insurance-policies/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_insurance_policy(
    family_id: uuid.UUID,
    policy_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    async with lock_clash_as(session, FamilyBusy()):
        # Filing an email holds this lock while it locks claims, expenses and the policy or claim
        # they reference. A DELETE locks its own row and then, by ON DELETE SET NULL, the rows
        # that reference it, in the other order: without this lock the two can deadlock.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
        await require_keys_to_replace(session, family_id)
        policy = await session.get(InsurancePolicy, policy_id)
        if policy is None or policy.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "insurance policy not found")
        await session.delete(policy)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.insurance_delete,
            family_id=family_id,
            resource=str(policy_id),
        )
        await session.commit()
    await publish_change(redis, family_id, "insurance")


# --- claims ------------------------------------------------------------------


def _claim_out(c: InsuranceClaim, data: dict) -> InsuranceClaimOut:
    return InsuranceClaimOut(
        id=c.id,
        member_id=c.member_id,
        policy_id=c.policy_id,
        document_id=c.document_id,
        service_date=c.service_date,
        status=c.status,
        provider=data.get("provider"),
        description=data.get("description"),
        claim_number=data.get("claim_number"),
        billed_amount=data.get("billed_amount"),
        allowed_amount=data.get("allowed_amount"),
        insurer_paid=data.get("insurer_paid"),
        patient_owes=data.get("patient_owes"),
        currency=data.get("currency"),
        notes=data.get("notes"),
        created_at=c.created_at,
    )


#: Claims without a service date sort after every dated claim (newest first), through the
#: same expression on every page; the DTO keeps the date null.
_NO_DATE = datetime.date(1, 1, 1)


@router.get(
    "/insurance-claims", response_model=list[InsuranceClaimOut], responses=HISTORY_RESPONSES
)
async def list_claims(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    policy_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[InsuranceClaimOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [InsuranceClaim.family_id == family_id]
    if member_id is not None:
        where.append(InsuranceClaim.member_id == member_id)
    if policy_id is not None:
        where.append(InsuranceClaim.policy_id == policy_id)
    page = await read_history_page(
        session,
        model=InsuranceClaim,
        where=where,
        date_key=func.coalesce(InsuranceClaim.service_date, literal(_NO_DATE, Date())),
        date_kind="date",
        scope=history_scope("insurance-claims", family_id, member=member_id, policy=policy_id),
        limit=limit,
        cursor=cursor,
        ciphertext=[InsuranceClaim.payload_ciphertext],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    out: list[InsuranceClaimOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read insurance claims", for_write=False
    ) as cipher:
        for c in rows:
            out.append(_claim_out(c, _decrypt(cipher, c)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.insurance_claim_read,
        family_id=family_id,
        resource="all",
    )
    await session.commit()
    return out


@router.post(
    "/insurance-claims",
    response_description="Original create result or previously committed acknowledgement",
    response_model=InsuranceClaimOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_insurance_claim(
    family_id: uuid.UUID,
    request: Request,
    req: InsuranceClaimCreate,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("write"))),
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
) -> InsuranceClaimOut:
    await _check_member(session, family_id, req.member_id)
    await _check_policy(session, family_id, req.policy_id)
    await _check_document(session, family_id, req.document_id)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("insurance_claim", family_id),
        resource=InsuranceClaim,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(InsuranceClaim, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "insurance claim not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        async with open_family_cipher(
            session, family_id, principal, reason="read insurance claims"
        ) as cipher:
            result = _claim_out(row, _decrypt(cipher, row))
        await session.commit()
        return result
    claim = await create_claim_from(
        session,
        family_id=family_id,
        req=req,
        member_id=req.member_id,
        document_id=req.document_id,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = claim.id
    await session.commit()
    await publish_change(redis, family_id, "insurance-claims")
    return _claim_out(claim, tier1_payload(req.model_dump(), CLAIM_TIER1))


@router.patch("/insurance-claims/{claim_id}", response_model=InsuranceClaimOut)
async def update_insurance_claim(
    family_id: uuid.UUID,
    claim_id: uuid.UUID,
    req: InsuranceClaimUpdate,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> InsuranceClaimOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    claim = await session.get(InsuranceClaim, claim_id, populate_existing=True)
    if claim is None or claim.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "insurance claim not found")
    changes = req.model_dump(exclude_unset=True)
    if "member_id" in changes:
        await _check_member(session, family_id, changes["member_id"])
    if "policy_id" in changes:
        await _check_policy(session, family_id, changes["policy_id"])
    if "document_id" in changes:
        await _check_document(session, family_id, changes["document_id"])
    data = await update_claim(session, claim, changes, principal=current.principal)
    await session.commit()
    await publish_change(redis, family_id, "insurance-claims")
    return _claim_out(claim, data)


@router.delete("/insurance-claims/{claim_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_insurance_claim(
    family_id: uuid.UUID,
    claim_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    async with lock_clash_as(session, FamilyBusy()):
        # The same lock as filing an email: see delete_insurance_policy.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
        await require_keys_to_replace(session, family_id)
        claim = await session.get(InsuranceClaim, claim_id)
        if claim is None or claim.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "insurance claim not found")
        await session.delete(claim)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.insurance_claim_delete,
            family_id=family_id,
            resource=str(claim_id),
        )
        await session.commit()
    await publish_change(redis, family_id, "insurance-claims")


# --- expenses ----------------------------------------------------------------


def _expense_out(e: MedicalExpense, data: dict) -> MedicalExpenseOut:
    return MedicalExpenseOut(
        id=e.id,
        member_id=e.member_id,
        policy_id=e.policy_id,
        claim_id=e.claim_id,
        document_id=e.document_id,
        expense_date=e.expense_date,
        category=e.category,
        reimbursable=e.reimbursable,
        amount=float(data.get("amount") or 0),
        currency=data.get("currency"),
        paid_to=data.get("paid_to"),
        description=data.get("description"),
        notes=data.get("notes"),
        reimbursed_amount=data.get("reimbursed_amount"),
        created_at=e.created_at,
    )


@router.get(
    "/medical-expenses", response_model=list[MedicalExpenseOut], responses=HISTORY_RESPONSES
)
async def list_expenses(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    policy_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MedicalExpenseOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [MedicalExpense.family_id == family_id]
    if member_id is not None:
        where.append(MedicalExpense.member_id == member_id)
    if policy_id is not None:
        where.append(MedicalExpense.policy_id == policy_id)
    page = await read_history_page(
        session,
        model=MedicalExpense,
        where=where,
        date_key=MedicalExpense.expense_date,
        date_kind="date",
        scope=history_scope("medical-expenses", family_id, member=member_id, policy=policy_id),
        limit=limit,
        cursor=cursor,
        ciphertext=[MedicalExpense.payload_ciphertext],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    out: list[MedicalExpenseOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read medical expenses", for_write=False
    ) as cipher:
        for e in rows:
            out.append(_expense_out(e, _decrypt(cipher, e)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.medical_expense_read,
        family_id=family_id,
        resource="all",
    )
    await session.commit()
    return out


@router.post(
    "/medical-expenses",
    response_description="Original create result or previously committed acknowledgement",
    response_model=MedicalExpenseOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_medical_expense(
    family_id: uuid.UUID,
    request: Request,
    req: MedicalExpenseCreate,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("write"))),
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
) -> MedicalExpenseOut:
    await _check_member(session, family_id, req.member_id)
    await _check_policy(session, family_id, req.policy_id)
    await _check_claim(session, family_id, req.claim_id)
    await _check_document(session, family_id, req.document_id)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("medical_expense", family_id),
        resource=MedicalExpense,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(MedicalExpense, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "medical expense not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        async with open_family_cipher(
            session, family_id, principal, reason="read medical expenses"
        ) as cipher:
            result = _expense_out(row, _decrypt(cipher, row))
        await session.commit()
        return result
    expense = await create_expense_from(
        session,
        family_id=family_id,
        req=req,
        member_id=req.member_id,
        document_id=req.document_id,
        principal=current.principal,
    )
    if reservation is not None:
        reservation.resource_id = expense.id
    await session.commit()
    await publish_change(redis, family_id, "medical-expenses")
    return _expense_out(expense, tier1_payload(req.model_dump(), EXPENSE_TIER1))


@router.patch("/medical-expenses/{expense_id}", response_model=MedicalExpenseOut)
async def update_medical_expense(
    family_id: uuid.UUID,
    expense_id: uuid.UUID,
    req: MedicalExpenseUpdate,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MedicalExpenseOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    expense = await session.get(MedicalExpense, expense_id, populate_existing=True)
    if expense is None or expense.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "medical expense not found")
    changes = req.model_dump(exclude_unset=True)
    if "member_id" in changes:
        await _check_member(session, family_id, changes["member_id"])
    if "policy_id" in changes:
        await _check_policy(session, family_id, changes["policy_id"])
    if "claim_id" in changes:
        await _check_claim(session, family_id, changes["claim_id"])
    if "document_id" in changes:
        await _check_document(session, family_id, changes["document_id"])
    data = await update_expense(session, expense, changes, principal=current.principal)
    await session.commit()
    await publish_change(redis, family_id, "medical-expenses")
    return _expense_out(expense, data)


@router.delete("/medical-expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_medical_expense(
    family_id: uuid.UUID,
    expense_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("insurance", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    async with lock_clash_as(session, FamilyBusy()):
        # The same lock as filing an email: see delete_insurance_policy.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
        await require_keys_to_replace(session, family_id)
        expense = await session.get(MedicalExpense, expense_id)
        if expense is None or expense.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "medical expense not found")
        await session.delete(expense)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.medical_expense_delete,
            family_id=family_id,
            resource=str(expense_id),
        )
        await session.commit()
    await publish_change(redis, family_id, "medical-expenses")
