"""Genetics variant writes — the one creation path (API + demo seed + archive import).

Everything clinical is Tier-1 (see app/models/genetics.py). Variant data is Tier-2
by default and is never fed to any processing/egress path.
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.genetics import GeneticVariant
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal

_PAYLOAD_KEYS = ("gene", "variant", "zygosity", "classification", "condition", "lab", "notes")


def variant_payload(**fields: str | None) -> dict:
    data: dict = {"gene": fields.get("gene") or ""}
    for key in _PAYLOAD_KEYS:
        if key == "gene":
            continue
        value = fields.get(key)
        if value:
            data[key] = value
    return data


async def create_variant(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    tested_on: datetime.date | None,
    exclude_from_processing: bool = True,
    principal: Principal,
    **fields: str | None,
) -> GeneticVariant:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    variant = GeneticVariant(
        family_id=family_id,
        member_id=member_id,
        tested_on=tested_on,
        exclude_from_processing=exclude_from_processing,
        payload_ciphertext=b"",
    )
    session.add(variant)
    await session.flush()
    data = variant_payload(**fields)
    async with open_family_cipher(
        session, family_id, principal, reason="create genetic variant"
    ) as cipher:
        variant.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data),
            context=variant.aad_context("payload_ciphertext"),
            private=bool(variant.exclude_from_processing),
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.genetic_variant_create,
        family_id=family_id,
        resource=str(variant.id),
    )
    return variant
