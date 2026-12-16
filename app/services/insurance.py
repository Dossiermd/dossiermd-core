"""Insurance writes — policies, claims, and out-of-pocket expenses.

Tiering is uniform: only scheduling/scoping/lifecycle fields are Tier-0 (renewal/service/
expense dates, claim status, expense category, the member/policy/claim/document links); every
amount, number, provider and note is Tier-1 in ``payload_ciphertext``. This whole domain is
deliberately NEVER fed to the assistant/RAG — keep it out of ``rag/structured.py``.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import Document
from app.models.insurance import InsuranceClaim, InsurancePolicy, MedicalExpense
from app.schemas import InsuranceClaimCreate, MedicalExpenseCreate
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal

# The Tier-1 (encrypted) fields for each resource — everything identifying or financial.
POLICY_TIER1 = (
    "insurer",
    "policy_number",
    "member_number",
    "coverage_notes",
    "plan_name",
    "group_number",
    "coverage_type",
    "premium",
    "deductible",
    "out_of_pocket_max",
    "currency",
)
CLAIM_TIER1 = (
    "provider",
    "description",
    "claim_number",
    "billed_amount",
    "allowed_amount",
    "insurer_paid",
    "patient_owes",
    "currency",
    "notes",
)
EXPENSE_TIER1 = (
    "amount",
    "currency",
    "paid_to",
    "description",
    "notes",
    "reimbursed_amount",
)


def tier1_payload(fields: dict, keys: tuple[str, ...]) -> dict:
    """Keep only the given Tier-1 keys that carry a meaningful value (drop None/blank; keep 0)."""
    return {k: fields[k] for k in keys if fields.get(k) is not None and fields.get(k) != ""}


def decrypt_payload(
    cipher: FamilyCipher, row: InsurancePolicy | InsuranceClaim | MedicalExpense
) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        cipher.decrypt_str(row.payload_ciphertext, context=row.aad_context("payload_ciphertext"))
    )
    return data


def merge_tier1(data: dict[str, Any], changes: dict[str, Any], keys: tuple[str, ...]) -> None:
    """Apply a partial update to a decrypted Tier-1 payload: set provided keys, drop blanked
    ones (None/"" → removed; 0 is a real value, kept)."""
    for k in keys:
        if k in changes:
            v = changes[k]
            if v is None or v == "":
                data.pop(k, None)
            else:
                data[k] = v


# --- family-scoped lookups (IDOR: every reference must live in THIS family) ----
# The router turns None into its 404; Inbox filing into a 409 (clients read 404 as "gone").


async def _key_shared[Row: InsurancePolicy | InsuranceClaim](
    session: AsyncSession, model: type[Row], family_id: uuid.UUID, row_id: uuid.UUID
) -> Row | None:
    """The row, held FOR KEY SHARE until the transaction ends: a concurrent DELETE waits for
    the commit instead of turning a later INSERT/UPDATE that references the row into an FK
    violation. Edits of the row still go ahead. SQLite ignores it."""
    return await session.scalar(
        select(model)
        .where(model.id == row_id, model.family_id == family_id)
        # read=True makes it FOR KEY SHARE; key_share=True alone is FOR NO KEY UPDATE.
        .with_for_update(read=True, key_share=True)
        .execution_options(populate_existing=True)
    )


async def family_policy(
    session: AsyncSession, family_id: uuid.UUID, policy_id: uuid.UUID, *, locked: bool = False
) -> InsurancePolicy | None:
    if locked:
        return await _key_shared(session, InsurancePolicy, family_id, policy_id)
    row = await session.get(InsurancePolicy, policy_id)
    return row if row is not None and row.family_id == family_id else None


async def family_claim(
    session: AsyncSession, family_id: uuid.UUID, claim_id: uuid.UUID, *, locked: bool = False
) -> InsuranceClaim | None:
    if locked:
        return await _key_shared(session, InsuranceClaim, family_id, claim_id)
    row = await session.get(InsuranceClaim, claim_id)
    return row if row is not None and row.family_id == family_id else None


async def family_document(
    session: AsyncSession, family_id: uuid.UUID, document_id: uuid.UUID
) -> Document | None:
    row = await session.get(Document, document_id)
    return row if row is not None and row.family_id == family_id else None


# Back-compat alias used by the archive importer.
def policy_payload(insurer: str, policy_number, member_number, coverage_notes) -> dict:
    return tier1_payload(
        {
            "insurer": insurer,
            "policy_number": policy_number,
            "member_number": member_number,
            "coverage_notes": coverage_notes,
        },
        POLICY_TIER1,
    )


async def create_policy(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    renewal_date: datetime.date | None,
    principal: Principal,
    **tier1: object,
) -> InsurancePolicy:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    policy = InsurancePolicy(
        family_id=family_id,
        member_id=member_id,
        renewal_date=renewal_date,
        payload_ciphertext=b"",
    )
    session.add(policy)
    await session.flush()
    data = tier1_payload(dict(tier1), POLICY_TIER1)
    data.setdefault("insurer", tier1.get("insurer") or "")
    async with open_family_cipher(
        session, family_id, principal, reason="create insurance policy"
    ) as cipher:
        policy.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=policy.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.insurance_create,
        family_id=family_id,
        resource=str(policy.id),
    )
    return policy


async def create_claim(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    policy_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
    service_date: datetime.date | None,
    status: str,
    principal: Principal,
    cipher: FamilyCipher | None = None,
    **tier1: object,
) -> InsuranceClaim:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    claim = InsuranceClaim(
        family_id=family_id,
        member_id=member_id,
        policy_id=policy_id,
        document_id=document_id,
        service_date=service_date,
        status=status,
        payload_ciphertext=b"",
    )
    session.add(claim)
    await session.flush()
    data = tier1_payload(dict(tier1), CLAIM_TIER1)
    async with family_cipher_scope(
        session, family_id, principal, reason="create insurance claim", cipher=cipher
    ) as cipher:
        claim.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=claim.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.insurance_claim_create,
        family_id=family_id,
        resource=str(claim.id),
    )
    return claim


async def create_claim_from(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    req: InsuranceClaimCreate,
    member_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> InsuranceClaim:
    """`create_claim` from the API's create body: the one mapping of its fields, shared by
    `POST …/insurance-claims` and Inbox filing. The caller gives the person and the linked
    document (the route passes the body's own; filing passes the filing person and the
    document its `file` names) and has already validated every id. Filing also passes the one
    cipher its phase 3 opened; the route passes none, so one is opened here."""
    fields = req.model_dump()
    return await create_claim(
        session,
        family_id=family_id,
        member_id=member_id,
        policy_id=req.policy_id,
        document_id=document_id,
        service_date=req.service_date,
        status=req.status,
        principal=principal,
        cipher=cipher,
        **{k: fields.get(k) for k in CLAIM_TIER1},
    )


async def update_claim(
    session: AsyncSession,
    claim: InsuranceClaim,
    changes: dict[str, Any],
    *,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> dict[str, Any]:
    """Apply a PATCH-style change set (`model_dump(exclude_unset=True)`) to a claim and return
    its decrypted payload. The caller has already validated every member/policy/document id.
    `cipher` is an open cipher of the claim's family (Inbox filing's); without one, one opens."""
    async with family_cipher_scope(
        session, claim.family_id, principal, reason="update insurance claim", cipher=cipher
    ) as cipher:
        data = decrypt_payload(cipher, claim)
        merge_tier1(data, changes, CLAIM_TIER1)
        claim.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=claim.aad_context("payload_ciphertext")
        )
    # Set after the cipher block (opening one reads the key, which would autoflush them) so the
    # claim is written in ONE UPDATE: on a row's second UPDATE in a transaction PostgreSQL
    # FK-checks every reference again, even an unchanged one — a KEY SHARE on the policy that can
    # deadlock with the policy's DELETE while the claim is locked (Inbox filing holds it).
    if "member_id" in changes:
        claim.member_id = changes["member_id"]
    if "policy_id" in changes:
        claim.policy_id = changes["policy_id"]
    if "document_id" in changes:
        claim.document_id = changes["document_id"]
    if "service_date" in changes:
        claim.service_date = changes["service_date"]
    if changes.get("status"):
        claim.status = changes["status"]
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.insurance_claim_update,
        family_id=claim.family_id,
        resource=str(claim.id),
    )
    return data


async def create_expense(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    policy_id: uuid.UUID | None,
    claim_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
    expense_date: datetime.date,
    category: str,
    reimbursable: bool,
    principal: Principal,
    cipher: FamilyCipher | None = None,
    **tier1: object,
) -> MedicalExpense:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    expense = MedicalExpense(
        family_id=family_id,
        member_id=member_id,
        policy_id=policy_id,
        claim_id=claim_id,
        document_id=document_id,
        expense_date=expense_date,
        category=category,
        reimbursable=reimbursable,
        payload_ciphertext=b"",
    )
    session.add(expense)
    await session.flush()
    data = tier1_payload(dict(tier1), EXPENSE_TIER1)
    async with family_cipher_scope(
        session, family_id, principal, reason="create medical expense", cipher=cipher
    ) as cipher:
        expense.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=expense.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.medical_expense_create,
        family_id=family_id,
        resource=str(expense.id),
    )
    return expense


async def create_expense_from(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    req: MedicalExpenseCreate,
    member_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> MedicalExpense:
    """The expense twin of `create_claim_from`."""
    fields = req.model_dump()
    return await create_expense(
        session,
        family_id=family_id,
        member_id=member_id,
        policy_id=req.policy_id,
        claim_id=req.claim_id,
        document_id=document_id,
        expense_date=req.expense_date,
        category=req.category,
        reimbursable=req.reimbursable,
        principal=principal,
        cipher=cipher,
        **{k: fields.get(k) for k in EXPENSE_TIER1},
    )


async def update_expense(
    session: AsyncSession,
    expense: MedicalExpense,
    changes: dict[str, Any],
    *,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> dict[str, Any]:
    """The expense twin of `update_claim`."""
    async with family_cipher_scope(
        session, expense.family_id, principal, reason="update medical expense", cipher=cipher
    ) as cipher:
        data = decrypt_payload(cipher, expense)
        merge_tier1(data, changes, EXPENSE_TIER1)
        expense.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=expense.aad_context("payload_ciphertext")
        )
    # After the cipher block, so the expense is written in ONE UPDATE (see `update_claim`).
    if "member_id" in changes:
        expense.member_id = changes["member_id"]
    if "policy_id" in changes:
        expense.policy_id = changes["policy_id"]
    if "claim_id" in changes:
        expense.claim_id = changes["claim_id"]
    if "document_id" in changes:
        expense.document_id = changes["document_id"]
    if changes.get("expense_date"):
        expense.expense_date = changes["expense_date"]
    if changes.get("category"):
        expense.category = changes["category"]
    if "reimbursable" in changes and changes["reimbursable"] is not None:
        expense.reimbursable = changes["reimbursable"]
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.medical_expense_update,
        family_id=expense.family_id,
        resource=str(expense.id),
    )
    return data
