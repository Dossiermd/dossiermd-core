"""Immunisation records — Tier-1 details encrypted through the audited boundary.

vaccine_code/dose_number/given_on are Tier-0 (so schedule adherence computes client-side); the
lot/provider/site/notes ride a Tier-1 payload.
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.immunization import Immunization
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import blind_if_strict, is_blinded, is_tno_v3_family
from app.services.clinical_text import validate_new_clinical_fields

PAYLOAD_FIELDS = ("lot", "provider", "site", "notes")


async def create_immunization(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    vaccine_code: str,
    dose_number: int | None,
    given_on: datetime.date | None,
    payload: dict,
    principal: Principal,
) -> Immunization:
    # Direct callers (not only HTTP) get the same 16 KiB rule, before any row or ciphertext.
    validate_new_clinical_fields({k: payload.get(k) for k in PAYLOAD_FIELDS})
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # The id is set up front (the AAD binds to it) and the code blinded BEFORE the row is
    # added: a self-keyed family's first INSERT must never carry the plaintext code.
    imm = Immunization(
        id=uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        vaccine_code=vaccine_code,
        dose_number=dose_number,
        given_on=given_on,
    )
    tno_v3 = await is_tno_v3_family(session, family_id)
    has_details = any(payload.get(k) for k in PAYLOAD_FIELDS)
    if tno_v3 or has_details:
        async with open_family_cipher(
            session, family_id, principal, reason="record immunization"
        ) as cipher:
            doc = {k: payload.get(k) for k in PAYLOAD_FIELDS}
            if cipher.strict_versioned:
                doc["vaccine_code"] = vaccine_code
                imm.vaccine_code = blind_if_strict(cipher, "vaccine_code", vaccine_code)
            imm.payload_ciphertext = cipher.encrypt_str(
                json.dumps(doc), context=imm.aad_context("payload_ciphertext")
            )
    session.add(imm)
    await session.flush()
    if imm.vaccine_code != vaccine_code:
        set_committed_value(imm, "vaccine_code", vaccine_code)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.immunization_create,
        family_id=family_id,
        resource=str(imm.id),
    )
    return imm


def decrypt_immunization(cipher: FamilyCipher, imm: Immunization) -> dict:
    if not imm.payload_ciphertext:
        return {}
    data = json.loads(
        cipher.decrypt_str(imm.payload_ciphertext, context=imm.aad_context("payload_ciphertext"))
    )
    if is_blinded(imm.vaccine_code) and "vaccine_code" in data:
        set_committed_value(imm, "vaccine_code", str(data["vaccine_code"]))
    return data


async def list_immunizations(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
) -> list[tuple[Immunization, dict]]:
    stmt = select(Immunization).where(Immunization.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(Immunization.member_id == member_id)
    stmt = stmt.order_by(Immunization.given_on.desc().nullslast())
    rows = list((await session.execute(stmt)).scalars())
    if not rows:
        return []
    out: list[tuple[Immunization, dict]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="read immunizations", for_write=False
    ) as cipher:
        for imm in rows:
            out.append((imm, decrypt_immunization(cipher, imm)))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.immunization_read,
        family_id=family_id,
    )
    return out
