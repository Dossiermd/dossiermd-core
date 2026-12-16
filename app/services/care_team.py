"""Care team directory writes — the one creation path (API + demo seed + archive import).

Everything identifying (name, specialty, contact) is Tier-1; see
app/models/care_provider.py for the privacy rationale.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AUDIT_FIXED_REASON, record_audit
from app.models.audit import AuditAction
from app.models.care_provider import CareProvider, CareProviderRecordLink
from app.schemas import CareProviderRole
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.members import get_member


class InvalidEmergencyContact(ValueError):
    detail = {
        "code": "invalid_emergency_contact",
        "message": "Choose a person and enter a name and phone number for an emergency contact.",
    }

    def __init__(self) -> None:
        super().__init__(self.detail["message"])


class InvalidProviderName(ValueError):
    pass


def provider_roles(data: dict[str, Any]) -> list[CareProviderRole]:
    if "roles" not in data:
        return ["care_provider"]
    return list(dict.fromkeys(data["roles"]))


def validate_emergency_contact(member_id: uuid.UUID | None, data: dict[str, Any]) -> None:
    if "emergency_contact" in provider_roles(data) and (
        member_id is None
        or not (data.get("name") or "").strip()
        or not (data.get("phone") or "").strip()
    ):
        raise InvalidEmergencyContact()
    if not (data.get("name") or "").strip():
        raise InvalidProviderName("a name is required")


def provider_payload(
    name: str,
    specialty: str | None,
    phone: str | None,
    email: str | None,
    address: str | None,
    notes: str | None,
    *,
    roles: list[CareProviderRole] | None = None,
    contact_relationship: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": name,
        "roles": provider_roles({} if roles is None else {"roles": roles}),
    }
    for key, value in (
        ("specialty", specialty),
        ("phone", phone),
        ("email", email),
        ("address", address),
        ("notes", notes),
        ("contact_relationship", (contact_relationship or "").strip() or None),
    ):
        if value:
            data[key] = value
    return data


async def set_provider_records(
    session: AsyncSession, provider: CareProvider, record_ids: list[uuid.UUID]
) -> None:
    """Replace-set the provider's condition links ([] clears). Callers validate that
    every record belongs to the provider's family first (the API 404s otherwise)."""
    await session.execute(
        delete(CareProviderRecordLink).where(CareProviderRecordLink.provider_id == provider.id)
    )
    for record_id in dict.fromkeys(record_ids):  # de-dupe (order isn't persisted)
        session.add(
            CareProviderRecordLink(
                family_id=provider.family_id, provider_id=provider.id, record_id=record_id
            )
        )
    await session.flush()


async def provider_record_ids(
    session: AsyncSession, provider_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """provider_id -> linked record ids, one grouped query (the document-links shape)."""
    if not provider_ids:
        return {}
    linked: dict[uuid.UUID, list[uuid.UUID]] = {}
    rows = await session.execute(
        select(CareProviderRecordLink.provider_id, CareProviderRecordLink.record_id)
        .where(CareProviderRecordLink.provider_id.in_(provider_ids))
        # One replace-set writes every link with the same transaction timestamp, so the
        # id tiebreak is what makes the order stable across fetches.
        .order_by(CareProviderRecordLink.created_at, CareProviderRecordLink.id)
    )
    for provider_id, record_id in rows:
        linked.setdefault(provider_id, []).append(record_id)
    return linked


async def create_provider(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    name: str,
    specialty: str | None = None,
    phone: str | None = None,
    email: str | None = None,
    address: str | None = None,
    notes: str | None = None,
    record_ids: list[uuid.UUID] | None = None,
    roles: list[CareProviderRole] | None = None,
    contact_relationship: str | None = None,
    principal: Principal,
) -> CareProvider:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if member_id is not None:
        await get_member(session, family_id, member_id)
    data = provider_payload(
        name,
        specialty,
        phone,
        email,
        address,
        notes,
        roles=roles,
        contact_relationship=contact_relationship,
    )
    validate_emergency_contact(member_id, data)
    provider = CareProvider(family_id=family_id, member_id=member_id, payload_ciphertext=b"")
    session.add(provider)
    await session.flush()
    if record_ids:
        await set_provider_records(session, provider, record_ids)
    async with open_family_cipher(
        session, family_id, principal, reason=AUDIT_FIXED_REASON
    ) as cipher:
        provider.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=provider.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.care_provider_create,
        family_id=family_id,
        resource=str(provider.id),
    )
    return provider
