# app/services/inbound_mail/gate.py
"""Email-in transport configuration and metadata-only, exact-binding processor admission.
Missing policy, flag, current owner authority or consent all fail closed before crypto.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db import get_session
from app.deps import CurrentUser, get_current_user
from app.models.family import Family, Membership, Role
from app.models.inbound_mail import InboundAddress, InboundVia
from app.models.user import User
from app.schemas.inbound_mail import InboundProcessorConsent
from app.services.inbound_mail.policy import processor_policy, processor_policy_digest

FLAG_KEY = "email_in"


def email_in_configured(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return bool(s.inbound_address_domain.strip())


def postmark_configured(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return (
        email_in_configured(s)
        and bool(s.inbound_postmark_user.strip())
        and bool(s.inbound_postmark_password.get_secret_value().strip())
    )


def imap_configured(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return (
        email_in_configured(s)
        and bool(s.inbound_imap_host.strip())
        and bool(s.inbound_imap_user.strip())
        and bool(s.inbound_imap_password.get_secret_value().strip())
    )


async def email_in_enabled(session: AsyncSession, user: User, *, family_id: uuid.UUID) -> bool:
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    return (
        await evaluate_target_policy(
            session, PolicyActor(user.id), family_id, FLAG_KEY, PolicyAction("read", "email_in")
        )
    ).allowed


async def require_email_in(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """Legacy flag-only dependency; never authorizes receiving, setup or processing."""
    if not await email_in_enabled(session, current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    return current


@dataclass(frozen=True)
class InboundEligibility:
    allowed: bool
    setup_available: bool
    consent_required: bool
    consent_current: bool
    reason: str


async def inbound_eligibility(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    address_id: uuid.UUID | None = None,
    processor_consent: InboundProcessorConsent | None = None,
    via: InboundVia | None = None,
) -> InboundEligibility:
    def denied(reason: str, *, setup: bool = False, current: bool = False) -> InboundEligibility:
        return InboundEligibility(False, setup, not current, current, reason)

    settings = get_settings()
    if not email_in_configured(settings):
        return denied("unconfigured")
    policy = processor_policy(settings)
    if policy is None:
        return denied("policy_unavailable")
    owner = await session.get(User, user_id, populate_existing=True)
    if owner is None or not owner.is_active:
        return denied("owner_unavailable")
    family = await session.get(Family, family_id, populate_existing=True)
    role = await session.scalar(
        select(Membership.role).where(
            Membership.user_id == user_id, Membership.family_id == family_id
        )
    )
    if (
        family is None
        or family.erasure_requested_at is not None
        or role not in (Role.owner, Role.admin, Role.member)
    ):
        return denied("family_unavailable")
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    if not (
        await evaluate_target_policy(
            session, PolicyActor(user_id), family_id, FLAG_KEY, PolicyAction("execute", "email_in")
        )
    ).allowed:
        return denied("disabled")
    digest = processor_policy_digest(policy)
    if address_id is not None:
        row = await session.scalar(
            select(InboundAddress)
            .where(
                InboundAddress.id == address_id,
                InboundAddress.user_id == user_id,
                InboundAddress.family_id == family_id,
            )
            .execution_options(populate_existing=True)
        )
        if row is None or not row.enabled:
            return denied("address_ineligible", setup=True)
        current = (
            row.processor_consented_at is not None
            and row.processor_consent_version == policy.version
            and row.processor_policy_digest == digest
        )
    else:
        current = (
            processor_consent is not None
            and processor_consent.accepted
            and processor_consent.version == policy.version
            and processor_consent.fingerprint == digest
        )
    if not current:
        return denied("consent_required", setup=True)
    if via is not None and via.value != policy.via:
        return denied("adapter_mismatch", setup=True, current=True)
    return InboundEligibility(True, True, False, True, "available")


def require_eligibility(decision: InboundEligibility) -> None:
    if decision.allowed:
        return
    if decision.reason == "consent_required":
        raise HTTPException(409, "inbound_processor_consent_required")
    raise HTTPException(409, "inbound_email_unavailable")
