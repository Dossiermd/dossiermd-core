"""Family-unit management: create units, invite co-members, accept invites.

This is *co-membership* (multiple logins on one unit), not cross-unit
*connections* (the health tree).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import auth as auth_api
from app.api.auth import (
    CapabilityHandle,
    admit_authenticated,
    admit_request,
    invitation_offer_input,
    prepare_reauth,
    reauth_passkey,
    recheck_owner_session,
    recheck_reauth,
)
from app.audit.log import AuditDetails, record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    get_redis_degraded,
    note_foreign_refusal,
    refresh_current_user,
    require_family_access,
    require_family_admin,
    require_family_member,
    require_locked_family_access,
    require_locked_family_admin,
    user_is_admin,
)
from app.extensions import entitlements
from app.models.audit import ActorType, AuditAction
from app.models.email_challenge import EmailChallenge
from app.models.family import (
    Family,
    FamilyMember,
    Invitation,
    InvitationStatus,
    Membership,
    Role,
)
from app.models.family_key import FamilyKey, FamilyMemberKey, VaultBatch
from app.models.member_link import LinkStatus, MemberLink
from app.models.schedule import Notification
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.schemas import (
    ClaimGrantCreate,
    ClaimGrantOut,
    ClaimSelfRequest,
    EmailDelivery,
    FamilyMemberOut,
    GraduationInviteCreate,
    InvitationAcceptStartRequest,
    InvitationCreate,
    InvitationLookup,
    InvitationOut,
    InvitationProofSentOut,
    MembershipOut,
    MembershipUpdate,
    MoveOutRequest,
    MoveOutResult,
    NutritionUnits,
    PasskeyReauthRequest,
    RecoveryReissueOut,
    RecoveryReissueRequest,
    RecoveryVerifyRequest,
    RecoveryVerifyResponse,
    RecoveryWrapOut,
    TaxonomySystem,
    UnitCreate,
    UnitCreated,
    UnitOut,
    UnitUpdate,
    UploadLimitsOut,
    UsageOut,
)
from app.schemas.quota import quota_responses
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security import recovery
from app.security.boundary import (
    CUSTODY_TNO_V3,
    fold_pending_batches_for_read,
    mint_graduation_key,
    recovery_preparation_engine,
    reissue_recovery_phrase,
)
from app.security.capability_wrap import seal_graduation_bundle
from app.security.envelope import SLOT_STANDARD, PrivateSlotUnavailableError
from app.security.grant_context import (
    resolve_vault_bundle_for_family,
    vault_pending_batches_exception,
)
from app.security.locks import acquire_family_crypto_lock
from app.security.opaque import b64u_decode, b64u_encode
from app.security.rotation import build_tno_family_key
from app.security.tno_metadata import (
    hydrate_member_display_names,
    is_tno_v3_family,
    open_tno_grant_cipher,
    persist_and_mask_member_name,
)
from app.services import auth_links, claim_grants, family_claim
from app.services import email_verification as ev
from app.services import invitation_proof as ip
from app.services.account_acceptance import UNDERAGE_INVITE_MESSAGE, require_adult_account
from app.services.api_key import lock_credential_user
from app.services.archive_import import archive_import_enabled_for
from app.services.cost_admission import admit_graduation_invite, family_kdf_engine
from app.services.device_hold import require_settled_device
from app.services.email import (
    EMAIL_WAIT_S,
    MailIntent,
    email_delivery_configured,
    invite_link,
    send_email,
    spawn_email,
)
from app.services.email_verification import email_status, trusted_email
from app.services.erasure.cut import MembershipChangedError, cut_family, cut_person
from app.services.erasure.preparation import prepare_erasure
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.integration_authority import family_actor_allowed
from app.services.invitations import (
    apply_acceptance,
    can_manage_invitation,
    get_valid_invitation_by_hash,
    live_previous_token,
    retire_previous_link,
)
from app.services.journal import PERSON_RESERVED, journal_claim_blocked
from app.services.members import (
    get_member,
    readable_name,
    require_person_departure_authority,
)
from app.services.moveout import (
    MoveOutError,
    dispatch_move_out_scans,
    move_out_member,
    prepare_move_out,
    scope_graduation_bundle,
)
from app.services.parser_client import upload_limits
from app.services.password_reset_hold import reset_on, wrap_is_usable
from app.services.plan_summary import usage_plan_summary
from app.services.quota import (
    admit_person_creation,
    ensure_member_seat,
    get_family,
    get_usage,
    quota_refusal,
)
from app.services.ratelimit import (
    StoreBudget,
    auth_finish,
    auth_store_transaction,
    claim_mutation_limit,
    invitation_attempt_limit,
    rate_limit,
)
from app.services.recent_auth import require_sharing_auth
from app.services.retry_errors import AUTH_RESPONSES, SECURITY_HOLD_RESPONSES
from app.services.share_link import hash_token
from app.services.units import (
    ACCESS_RANK_DENIED,
    can_manage_membership,
    claim_self_member,
    create_unit,
    detach_login,
    has_surviving_owner,
    revoke_login_grants,
)
from app.tasks import TaskDispatcher, wake_erasure_safely


def _invitation_out(
    inv: Invitation,
    *,
    raw_token: str | None = None,
    email_delivery: EmailDelivery | None = None,
) -> InvitationOut:
    """Serialise an invitation, exposing the RAW capability token ONLY when we hold it (create
    /resend) — at rest only its hash is stored, so list/lookup responses carry token=None.
    ``email_delivery`` is what the send in THIS response did; lists send nothing (None)."""
    out = InvitationOut.model_validate(inv)
    out.token = raw_token
    out.email_delivery = email_delivery
    return out


router = APIRouter(tags=["units"], responses=AUTH_RESPONSES)
logger = logging.getLogger("dossiermd.units")

_INVITE_TTL = timedelta(days=7)


async def _send_invite_email(
    *,
    email: str,
    token: str,
    inviter_name: str,
    family_name: str,
    kind: str = "join",
    user_id: object | None = None,
    family_id: object | None = None,
    fragment_suffix: str = "",
    resent_invitation_id: uuid.UUID | None = None,
) -> EmailDelivery | None:
    """Best-effort: email the invitee their link — call it only AFTER the commit. A delivery
    failure never fails the request; the token/link is also returned in the response. Shared
    by the initial invite and resend so the copy stays in one place; ``kind`` picks between
    the two offers ("join this family" vs "graduate to your own account") — the URL is the
    same, the accept page branches on the looked-up kind.

    The send is spawned and waited on for at most ``EMAIL_WAIT_S``: smtplib's 15 s
    timeout is per socket operation, so an awaited send against a slow relay held the response
    past the client's deadline, and the retry minted a duplicate invitation (a named one also a
    second person and seat); on graduation the new link voids the old one, and on resend
    (``resent_invitation_id``) it does so only once the relay has accepted this mail. Returns
    what happened, so the response never claims an email that didn't leave this server:
    ``sent`` (a relay accepted it), ``not_configured`` (console backend — nothing left the
    server), ``failed`` (the send raised), or None when the relay has not answered within the
    wait — the send carries on in the background, and None's copy only points at the link."""
    link = (
        invite_link(token) + fragment_suffix
    )  # before spawning: a missing base URL must still fail loudly
    if kind == "graduation":
        subject = f"Take your health record with you — from {family_name} on DossierMD"
        text = (
            f"{inviter_name} has been keeping your health record in “{family_name}” on "
            f"DossierMD, and would like you to have it.\n\nOpen this link to set up your "
            f"own DossierMD account and take your health record with you:\n{link}\n\n"
            f"This invite expires in {_INVITE_TTL.days} days. If you didn't expect it, "
            f"you can ignore this email."
        )
    else:
        subject = f"You're invited to {family_name} on DossierMD"
        text = (
            f"{inviter_name} invited you to join “{family_name}” on "
            f"DossierMD.\n\nOpen this link to create your login and join:\n{link}\n\n"
            f"This invite expires in {_INVITE_TTL.days} days. If you didn't expect it, "
            f"you can ignore this email."
        )
    outcome: list[EmailDelivery] = []

    async def deliver() -> None:
        result = await send_email(
            MailIntent("invitation", email, hash_token(token), user_id, family_id), subject, text
        )
        outcome.append(
            ("sent" if email_delivery_configured() else "not_configured")
            if result == "sent"
            else "failed"
        )
        if resent_invitation_id is not None and result == "sent":
            await retire_previous_link(resent_invitation_id, hash_token(token))

    task = spawn_email(deliver(), label="invite email")
    # asyncio.wait never cancels the task, on timeout or when this handler is cancelled.
    await asyncio.wait({task}, timeout=EMAIL_WAIT_S)
    return outcome[0] if outcome else None


@router.patch("/units/{family_id}", response_model=UnitOut)
async def update_unit(
    family_id: uuid.UUID,
    req: UnitUpdate,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> UnitOut:
    """Update a unit's settings (name, preferred coding taxonomy). Owner/admin
    only; these are Tier-0 metadata."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_family_admin(family_id, current, session)
    family = await session.get(Family, family_id, populate_existing=True)
    if family is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unit not found")
    if req.name is not None:
        family.name = req.name
    if req.preferred_taxonomy is not None:
        family.preferred_taxonomy = req.preferred_taxonomy.value
    if req.default_private is not None:
        family.default_private = req.default_private
    if req.nutrition_units is not None:
        family.nutrition_units = req.nutrition_units.value
    if req.hide_past_reminders is not None:
        family.hide_past_reminders = req.hide_past_reminders
    if req.caregiver_digest_enabled is not None:
        family.caregiver_digest_enabled = req.caregiver_digest_enabled
    if req.digest_email_enabled is not None:
        family.digest_email_enabled = req.digest_email_enabled
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.unit_update,
        family_id=family_id,
    )
    membership = (
        await session.execute(
            select(Membership).where(
                Membership.user_id == current.user.id, Membership.family_id == family_id
            )
        )
    ).scalar_one()
    return UnitOut(
        id=family.id,
        name=family.name,
        is_personal=family.is_personal,
        role=membership.role,
        pending_role=membership.pending_role,
    )


@router.post(
    "/units",
    response_model=UnitCreated,
    status_code=status.HTTP_201_CREATED,
    responses={
        **AUTH_RESPONSES,
        # 429 keeps AUTH_RESPONSES' entry; the daily new-person limit uses the same status.
        **quota_responses("family_already_exists", conflicts=(409,)),
    },
)
async def create_new_unit(
    request: Request,
    req: UnitCreate,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> UnitCreated:
    """Create a unit owned by the caller. Its recovery phrase can reset the caller's password,
    so this re-authenticates like phrase reissue and leave (password + enrolled factor).

    One account = one family: a login that already holds ANY membership gets 409
    ``family_already_exists`` before re-authentication, key provisioning or any write. Only
    a membershipless active login (e.g. after a departure) creates its first family here."""
    if await session.scalar(
        select(Membership.id).where(Membership.user_id == current.user_id).limit(1)
    ):
        raise quota_refusal("family_already_exists")
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "recovery_reissue",
        req.password,
        req.totp_code,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    prepared_key: tuple[FamilyKey, str] | None = None
    tno_member_key: FamilyMemberKey | None = None
    target_family_id: uuid.UUID | None = None
    if get_settings().tno_mode == "enforce":
        if not current.user.pub_user_kem:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "client-held vault keys are required to create a unit in enforce mode",
            )
        target_family_id = uuid.uuid4()
        tno_fk, tno_member_key, tno_bundle, tno_phrase = await build_tno_family_key(
            target_family_id,
            owner_user_id=current.user.id,
            owner_pub_kem=bytes(current.user.pub_user_kem),
        )
        tno_bundle.zeroize()
        prepared_key = (tno_fk, tno_phrase)
    family, recovery_code = await create_unit(
        session,
        owner=current.user,
        name=req.name,
        is_personal=False,
        self_member_name=current.user.display_name,
        prepared_key=prepared_key,
        family_id=target_family_id,
    )
    if tno_member_key is not None:
        session.add(tno_member_key)
        await session.flush()
    # The factor proof is spent under the caller's credential lock, after the new family's
    # lock create_unit took (families before the users row), as reissue and leave do.
    current.user = await lock_credential_user(
        session, current.user_id, token_version=current.token_version
    )
    await recheck_owner_session(session, current, proof)
    link_epoch = auth_links.auth_credential_epoch(current.user)
    await recheck_reauth(session, current.user, proof)
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    return UnitCreated(
        id=family.id,
        name=family.name,
        is_personal=family.is_personal,
        role=Role.owner,
        recovery_code=recovery_code,
    )


@router.post(
    "/units/{family_id}/recovery-phrase",
    response_model=RecoveryReissueOut,
    responses=SECURITY_HOLD_RESPONSES,
)
async def reissue_unit_recovery_phrase(
    request: Request,
    family_id: uuid.UUID,
    req: RecoveryReissueRequest,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> RecoveryReissueOut:
    """Invalidate this unit's recovery phrase and mint a fresh one (shown ONCE).

    Owner/admin only, with password re-auth: rotating the recovery wrap of the
    family DEK makes the previous phrase useless immediately, so a lost or
    exposed phrase can be replaced without touching the encrypted data."""
    await require_settled_device(session, current)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "recovery_reissue",
        req.password,
        req.totp_code,
        family_id=family_id,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    engine = recovery_preparation_engine(session)
    await session.rollback()
    with await recovery.prepare_recovery_wrap(family_id, family_engine=engine) as prepared:
        await require_locked_family_access(family_id, current, session)
        await require_family_admin(family_id, current, session)
        current.user = await lock_credential_user(
            session, current.user_id, token_version=current.token_version
        )
        await recheck_owner_session(session, current, proof)
        link_epoch = auth_links.auth_credential_epoch(current.user)
        await recheck_reauth(session, current.user, proof)
        try:
            phrase = await reissue_recovery_phrase(
                session, family_id, actor_id=str(current.user_id), prepared=prepared
            )
        except LookupError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unit not found") from None
        except PrivateSlotUnavailableError as exc:
            raise HTTPException(
                status.HTTP_428_PRECONDITION_REQUIRED,
                {
                    "code": "vault_locked",
                    "message": "Full vault unlock required to reissue recovery phrase.",
                },
            ) from exc
    # Commit before returning: the phrase is shown once, so the rotated wrap it
    # matches must be durable before the user saves it.
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    return RecoveryReissueOut(recovery_phrase=phrase)


@router.get("/units/{family_id}/recovery-phrase/wrap", response_model=RecoveryWrapOut)
async def get_unit_recovery_wrap(
    family_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> RecoveryWrapOut:
    """The recovery-phrase wrap of a zero-standing-key family, so "Check your recovery phrase"
    runs on the device and the phrase never reaches the server. The wrap is an Argon2id-sealed
    copy of the family keys: without the phrase it opens nothing. The family's published vault
    key comes with it, so a phrase that opens a stale wrap is not reported as correct. A legacy
    family answers null: its phrase is a BIP39 mnemonic the server checks
    (``POST …/recovery-phrase/verify``), because the server already holds that family's key."""
    reservation = await admit_authenticated(redis, current, request, "security_read")
    try:
        row = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
        if row is None or row.recovery_wrapped_dek is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "no recovery key provisioned for this unit"
            )
        if not _checked_on_device(row):
            return RecoveryWrapOut(recovery_wrapped=None)
        return RecoveryWrapOut(
            recovery_wrapped=b64u_encode(row.recovery_wrapped_dek),
            pub_vault=b64u_encode(row.pub_vault) if row.pub_vault else None,
        )
    finally:
        await auth_finish(redis, reservation, outcome="passed")


def _checked_on_device(row: FamilyKey) -> bool:
    wrapped = row.recovery_wrapped_dek
    return row.custody_mode == CUSTODY_TNO_V3 or (
        wrapped is not None and wrapped.startswith(b"\x04")
    )


@router.post("/units/{family_id}/recovery-phrase/verify", response_model=RecoveryVerifyResponse)
async def verify_unit_recovery_phrase(
    family_id: uuid.UUID,
    req: RecoveryVerifyRequest,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> RecoveryVerifyResponse:
    """Check that a saved recovery phrase actually unwraps a LEGACY unit's key — read-only, it
    changes nothing. A zero-standing-key family's phrase is checked on the device against
    ``GET …/recovery-phrase/wrap`` instead, so this refuses one (409 ``check_on_device``)
    without touching the phrase. Rate-limited so it can't be used to grind guesses (moot at
    256 bits of entropy, but defence in depth)."""
    await rate_limit(redis, f"recovery-verify:user:{current.user.id}", limit=10, window_seconds=300)
    row = (
        await session.execute(select(FamilyKey).where(FamilyKey.family_id == family_id))
    ).scalar_one_or_none()
    if row is None or row.recovery_wrapped_dek is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no recovery key provisioned for this unit")
    if _checked_on_device(row):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "check_on_device",
                "message": "This family's recovery phrase is checked on your device.",
            },
        )
    # A legacy phrase is a BIP39 mnemonic with a checksum to check.
    if not recovery.is_valid_recovery_code(req.phrase):
        return RecoveryVerifyResponse(valid=False, well_formed=False)
    if row.recovery_salt is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no recovery key provisioned for this unit")
    try:
        await recovery.unwrap_dek_async(
            row.recovery_wrapped_dek,
            req.phrase,
            row.recovery_salt,
            family_id,
            family_engine=family_kdf_engine(session),
        )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - a wrong phrase raises InvalidTag; report it as invalid
        return RecoveryVerifyResponse(valid=False, well_formed=True)
    return RecoveryVerifyResponse(valid=True, well_formed=True)


@router.get("/families/{family_id}/usage", response_model=UsageOut)
async def unit_usage(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> UsageOut:
    """This unit's seat/storage usage and coding preference."""
    family = await get_family(session, family_id)
    usage = await get_usage(session, family)
    plan = await entitlements().usage(session, family, current.user)
    limits = upload_limits(get_settings())
    out = UsageOut(
        members_used=usage.members_used,
        member_seats=usage.member_seats,
        users_used=usage.users_used,
        user_seats=usage.user_seats,
        storage_used_bytes=usage.storage_used_bytes,
        storage_quota_bytes=usage.storage_quota_bytes,
        upload_limits=UploadLimitsOut(
            file_bytes=limits["input_file_bytes"],
            total_bytes=limits["input_total_bytes"],
            files=limits["max_files"],
        ),
        preferred_taxonomy=TaxonomySystem(family.preferred_taxonomy),
        default_private=family.default_private,
        nutrition_units=NutritionUnits(family.nutrition_units or "metric"),
        hide_past_reminders=family.hide_past_reminders,
        caregiver_digest_enabled=family.caregiver_digest_enabled,
        digest_email_enabled=family.digest_email_enabled,
        archive_import_enabled=await archive_import_enabled_for(
            session, current, family_id=family_id
        ),
        plan_summary=await usage_plan_summary(session, family=family, user=current.user, plan=plan),
    )
    if plan is not None:
        # Legacy billing fields stay at their defaults when no plan applies.
        out.billing_enabled = True
        out.plan = plan.plan
        out.plan_status = plan.status
        out.trial_ends_at = plan.trial_ends_at
        out.current_period_end = plan.current_period_end
        out.cancel_at_period_end = plan.cancel_at_period_end
    return out


@router.get("/units", response_model=list[UnitOut])
async def list_my_units(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[UnitOut]:
    rows = (
        await session.execute(
            select(Family, Membership.role, Membership.pending_role)
            .join(Membership, Membership.family_id == Family.id)
            .where(Membership.user_id == current.user.id)
        )
    ).all()
    return [
        UnitOut(
            id=f.id, name=f.name, is_personal=f.is_personal, role=role, pending_role=pending_role
        )
        for f, role, pending_role in rows
    ]


async def _require_invitation_manager(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID, role: Role
) -> None:
    actor_role = await session.scalar(
        select(Membership.role).where(
            Membership.family_id == family_id, Membership.user_id == user_id
        )
    )
    if not can_manage_invitation(actor_role, role):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only an owner can grant ownership")


async def _prove_sharing_then_lock(
    request: Request,
    family_id: uuid.UUID,
    current: CurrentUser,
    session: AsyncSession,
    redis: Any,
) -> None:
    """Every check above ran under the dependency's family lock. The sharing proof waits on
    Redis, so the lock is released for it and taken again; the caller's checks then repeat."""
    await session.rollback()
    await require_sharing_auth(request, current, session, redis, family_id)
    await require_locked_family_access(family_id, current, session)
    await require_family_admin(family_id, current, session)


INVITATION_CHANGED = (
    "An invitation with different details was already created from this form. Check the pending "
    "invitations before you send another."
)


@router.post(
    "/units/{family_id}/invitations",
    response_description="Original create result or previously committed acknowledgement",
    response_model=InvitationOut,
    responses={
        **quota_responses("member_limit_reached", "person_creation_limit", conflicts=(409,)),
        **SHARING_RESPONSES,
    },
    status_code=status.HTTP_201_CREATED,
)
async def invite_member(
    family_id: uuid.UUID,
    req: InvitationCreate,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_admin),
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
) -> InvitationOut:
    await _require_invitation_manager(session, family_id, current.user.id, req.role)
    if req.member_id is not None:
        await get_member(session, family_id, req.member_id, detail="person not found in this unit")
    await _prove_sharing_then_lock(request, family_id, current, session, redis)
    await _require_invitation_manager(session, family_id, current.user.id, req.role)

    member_id = req.member_id
    # If this invite claims an existing managed person, validate it's claimable.
    if member_id is not None:
        member = await get_member(
            session, family_id, member_id, detail="person not found in this unit"
        )
        if member.user_id is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "this person already has their own login")
        # Accepting would make a login this person; refuse here, where the inviter holding
        # the birth date sees it, rather than handing the invitee a link that must fail.
        require_adult_account(member, tz=current.user.timezone, message=UNDERAGE_INVITE_MESSAGE)
        # A journal a removed login wrote stays that login's: refuse up front instead of
        # minting a link that accept would refuse anyway. The account lookup only
        # tells the author apart from anyone else — it is never echoed.
        invitee_id = (
            await session.execute(select(User.id).where(User.email == req.email.lower()))
        ).scalar_one_or_none()
        if await journal_claim_blocked(session, member, invitee_id):
            raise HTTPException(status.HTTP_409_CONFLICT, PERSON_RESERVED)
    # A form's retry after a lost response answers with the invitation the first
    # attempt made. Looked up BEFORE the seat check: a named invite's first attempt may have
    # taken the last seat for the person it created. Nothing else runs on a replay — no second
    # person, no second email. Only the token's hash is stored, so the replay carries
    # token=None and the client offers Resend for a fresh link.
    reservation = await reserve(
        session, request, current.user.id, form_endpoint("invitation", family_id)
    )
    if isinstance(reservation, Replayed):
        replayed = await session.get(Invitation, reservation.resource_id)
        if replayed is None or replayed.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found")
        # The first attempt's invitation went to its own address, with its own role. An edit
        # made since is refused, never answered as if it had been sent. A request for a new
        # person has no id to compare, so it compares the name the first attempt stored.
        new_name = req.name.strip() if req.member_id is None and req.name else ""
        if new_name and replayed.member_id is not None:
            invited = await get_member(session, family_id, replayed.member_id)
            same_person = invited.display_name == new_name
        else:
            same_person = not new_name and replayed.member_id == req.member_id
        if replayed.email != req.email.lower() or replayed.role != req.role or not same_person:
            raise HTTPException(status.HTTP_409_CONFLICT, INVITATION_CHANGED)
        return _invitation_out(replayed)
    if member_id is None and req.name and req.name.strip():
        # A named invite for a new person: create the managed person now so the name
        # lives in the system and the invitee inherits it (never sets their own).
        family = await get_family(session, family_id)
        await ensure_member_seat(session, family)
        # A new person spends the inviter's daily allowance; a replay never does.
        await admit_person_creation(session, actor_user_id=current.user.id, incoming=1)
        raw_member_name = req.name.strip()
        if await is_tno_v3_family(session, family_id):
            new_member = FamilyMember(family_id=family_id, display_name="")
            session.add(new_member)
            await session.flush()  # assign id
            member_cipher = await open_tno_grant_cipher(session, family_id)
            try:
                await persist_and_mask_member_name(
                    session, member_cipher, new_member, raw_member_name
                )
            finally:
                member_cipher.close()
        else:
            new_member = FamilyMember(family_id=family_id, display_name=raw_member_name)
            session.add(new_member)
            await session.flush()  # assign id
        member_id = new_member.id

    raw_token = secrets.token_urlsafe(32)  # 256-bit capability token — returned once, below
    invitation = Invitation(
        family_id=family_id,
        invited_by_user_id=current.user.id,
        email=req.email.lower(),
        role=req.role,
        member_id=member_id,
        token=hash_token(raw_token),  # store only the hash (invariant #3)
        status=InvitationStatus.pending,
        expires_at=datetime.now(tz=UTC) + _INVITE_TTL,
    )
    session.add(invitation)
    await session.flush()
    if reservation is not None:
        reservation.resource_id = invitation.id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.invitation_create,
        family_id=family_id,
        resource=str(invitation.id),
    )
    await session.commit()

    # Email the invitee a link to create their login / accept. Best-effort: a
    # delivery failure never fails the invite (the raw token/link is also returned once).
    family = await get_family(session, family_id)
    delivery = await _send_invite_email(
        email=invitation.email,
        token=raw_token,
        inviter_name=current.user.display_name,
        family_name=family.name,
        user_id=current.user_id,
        family_id=family_id,
    )
    return _invitation_out(invitation, raw_token=raw_token, email_delivery=delivery)


ENTRIES_STILL_LOCKED = {
    "code": "graduation_entries_waiting",
    "message": (
        "Some of this person's entries are still locked and couldn't be opened, so their record "
        "can't be handed over yet. Nothing was changed. Try again in a few minutes."
    ),
}


def _require_entry_keys(family_id: uuid.UUID) -> None:
    """The request must carry the seed that opens entries stored without keys. Asked for even
    when none waits now: one may arrive before the link is made. A device sends it after the 428,
    so this runs before the sharing proof is spent."""
    bundle = resolve_vault_bundle_for_family(family_id)
    has_seed = bundle.priv_vault_seed is not None
    bundle.zeroize()
    if not has_seed:
        raise vault_pending_batches_exception(family_id=family_id, slot=SLOT_STANDARD)


@router.post(
    "/families/{family_id}/members/{member_id}/graduation-invite",
    response_model=InvitationOut,
    responses=SHARING_RESPONSES,
    status_code=status.HTTP_201_CREATED,
)
async def invite_member_to_graduate(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: GraduationInviteCreate,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> InvitationOut:
    """Invite a MANAGED person to set up their own independent account and take their
    health record with them (owner/admin).

    The mirror image of ``invite_member(member_id=…)``: that gives someone a login *in
    this family*; this hands the person their record and lets them leave with it. Accepting
    (``POST /auth/register-and-graduate``) creates their login and runs the move-out with
    the ``retention``/``create_connection`` choices captured here — so what was offered is
    exactly what happens."""
    await get_member(session, family_id, member_id, detail="person not found in this unit")
    is_tno = await is_tno_v3_family(session, family_id)
    if is_tno:
        _require_entry_keys(family_id)
        # Outside the family lock, as every admission is; the next line takes it again.
        await session.rollback()
        await admit_graduation_invite(redis, family_id)
    await _prove_sharing_then_lock(request, family_id, current, session, redis)
    member = await get_member(session, family_id, member_id, detail="person not found in this unit")
    if is_tno:
        # The link can't open entries stored without keys before it was made, so none may wait.
        await fold_pending_batches_for_read(
            session, family_id, current.principal, reason="graduation invite"
        )
        still_waiting = await session.scalar(
            select(VaultBatch.id)
            .where(
                VaultBatch.family_id == family_id,
                VaultBatch.member_id == member_id,
                VaultBatch.slot == SLOT_STANDARD,
            )
            .limit(1)
        )
        if still_waiting is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, ENTRIES_STILL_LOCKED)
    if member.user_id is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "this person already has a login — they can move out themselves",
        )
    # The graduate's new account is held to the age rule at accept; say so to the inviter now.
    require_adult_account(member, tz=current.user.timezone, message=UNDERAGE_INVITE_MESSAGE)
    # A person shared in from a connected account lives in the OTHER unit — their record
    # isn't ours to hand over. (Mirrors delete_member's check.)
    linked = (
        await session.execute(
            select(MemberLink.id)
            .where(
                MemberLink.status == LinkStatus.confirmed,
                or_(MemberLink.a_member_id == member_id, MemberLink.b_member_id == member_id),
            )
            .limit(1)
        )
    ).first()
    if linked is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This person is shared from a connected account — their record lives there, so "
            "they can't graduate from this family.",
        )
    # A graduate is always a brand-new account, so it can never be the author of a journal a
    # removed login wrote — refuse before superseding anything.
    if await journal_claim_blocked(session, member, None):
        raise HTTPException(status.HTTP_409_CONFLICT, PERSON_RESERVED)

    # At most ONE pending graduation invite per person, enforced here at mint time. Two
    # live links for the same person (a typo'd first address, say) would otherwise both be
    # acceptable: accepting never sets `user_id` in this family, so the "still managed"
    # re-check stays true for a second in-flight accept and BOTH would run a full move-out —
    # two accounts, two families, two bridges, and under a placeholder retention the second
    # graduate lands in a near-empty one. Nothing in the DB can backstop that (two different
    # account emails violate no constraint), so the newest offer voids the older ones and
    # concurrent accepts collapse to the same token, which the invitation row lock in
    # ``/auth/register-and-graduate`` already serialises.
    # ``with_for_update`` is essential, not defensive: without it this SELECT reads
    # unlocked, and a sibling invite being accepted RIGHT NOW (the accept path holds the row
    # locked until it commits) would still read `pending` here. The revoke would then queue,
    # block on the lock at flush, and land as an unconditioned `UPDATE … WHERE id=:id` —
    # flipping a just-ACCEPTED invitation back to `revoked`, with a misleading audit row to
    # match. Locking makes Postgres (READ COMMITTED) re-evaluate the WHERE after acquiring
    # each lock, so a row the accept just took drops out of the result and is never touched.
    superseded = (
        await session.execute(
            select(Invitation)
            .where(
                Invitation.family_id == family_id,
                Invitation.member_id == member_id,
                Invitation.kind == "graduation",
                Invitation.status == InvitationStatus.pending,
            )
            .with_for_update()
        )
    ).scalars()
    for old in superseded:
        old.status = InvitationStatus.revoked
        old.wrapped_graduation_bundle = None
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.invitation_cancel,
            family_id=family_id,
            resource=str(old.id),
        )

    raw_token = secrets.token_urlsafe(32)  # 256-bit capability token — returned once, below
    invitation = Invitation(
        family_id=family_id,
        invited_by_user_id=current.user.id,
        email=req.email.lower(),
        role=Role.member,  # unused on this path (no membership is created here)
        member_id=member_id,
        kind="graduation",
        moveout_retention=req.retention,
        moveout_connect=req.create_connection,
        token=hash_token(raw_token),  # store only the hash (invariant #3)
        status=InvitationStatus.pending,
        expires_at=datetime.now(tz=UTC) + _INVITE_TTL,
    )
    session.add(invitation)
    await session.flush()
    gk_suffix = ""
    if is_tno:
        resolved_bundle = resolve_vault_bundle_for_family(family_id)
        scoped_bundle = scope_graduation_bundle(resolved_bundle)
        try:
            invitation.graduation_key, scoped_bundle.graduation_seed = await mint_graduation_key(
                family_id, key_epoch=scoped_bundle.key_epoch
            )
            gk = secrets.token_urlsafe(32)
            invitation.wrapped_graduation_bundle = seal_graduation_bundle(
                gk, invitation_id=invitation.id, bundle=scoped_bundle
            )
            gk_suffix = f"&gk={gk}"
        finally:
            scoped_bundle.zeroize()
            resolved_bundle.zeroize()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.invitation_create,
        family_id=family_id,
        resource=str(invitation.id),
    )
    await session.commit()

    family = await get_family(session, family_id)
    # NEVER include the graduation key (`gk_suffix`) in any server-sent email!
    # The parent shares the full invite link (containing `&gk=...`) out-of-band.
    delivery = await _send_invite_email(
        email=invitation.email,
        token=raw_token,
        inviter_name=current.user.display_name,
        family_name=family.name,
        user_id=current.user_id,
        family_id=family_id,
        kind="graduation",
        fragment_suffix="",
    )
    return _invitation_out(invitation, raw_token=f"{raw_token}{gk_suffix}", email_delivery=delivery)


@router.get("/units/{family_id}/invitations", response_model=list[InvitationOut])
async def list_invitations(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> list[InvitationOut]:
    rows = await session.execute(select(Invitation).where(Invitation.family_id == family_id))
    # token is None here — only its hash is stored and the raw can't be recovered; resend to
    # mint a fresh link.
    return [_invitation_out(inv) for inv in rows.scalars()]


async def invitation_preview(session: AsyncSession, inv: Invitation | None) -> InvitationLookup:
    """The safe accept-page preview, shared by the token lookup and an opened handle."""
    if inv is None or inv.status != InvitationStatus.pending:
        return InvitationLookup(valid=False)
    expires_at = inv.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at < datetime.now(tz=UTC):
        return InvitationLookup(valid=False)
    family = await session.get(Family, inv.family_id)
    invited_name: str | None = None
    if inv.member_id is not None:
        member = await get_member(session, inv.family_id, inv.member_id, named=False)
        invited_name = readable_name(member)
    return InvitationLookup(
        valid=True,
        role=inv.role if inv.kind != "graduation" else None,
        email=inv.email,
        # Join ids recover a lost accept on web; graduation and spent/invalid lookups reveal none.
        family_id=inv.family_id if inv.kind == "join" else None,
        family_name=family.name if family else None,
        invited_name=invited_name,
        kind=inv.kind,
        # Accepting this graduation also links the two families (the inviter's "keep
        # connected" choice) — the accept page must say so first.
        keep_connected=inv.kind == "graduation" and bool(inv.moveout_connect),
    )


@router.delete(
    "/units/{family_id}/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def cancel_invitation(
    family_id: uuid.UUID,
    invitation_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Cancel a pending invite (owner/admin). Already-accepted invites are left alone."""
    inv = await session.get(Invitation, invitation_id, populate_existing=True)
    if inv is None or inv.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found")
    await _require_invitation_manager(session, family_id, current.user.id, inv.role)
    if inv.status == InvitationStatus.pending:
        inv.status = InvitationStatus.revoked
        inv.wrapped_graduation_bundle = None
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.invitation_cancel,
        family_id=family_id,
        resource=str(invitation_id),
    )
    await session.commit()


@router.post(
    "/units/{family_id}/invitations/{invitation_id}/resend",
    response_model=InvitationOut,
    responses=SHARING_RESPONSES,
)
async def resend_invitation(
    family_id: uuid.UUID,
    invitation_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> InvitationOut:
    """Re-send a pending invite (owner/admin), refreshing its expiry window — for an
    invitee who never responded or whose link expired. Because only the token's hash is
    stored (the raw can't be recovered), resend mints a FRESH token: the new link is emailed
    and returned once. The link it replaces stops working once the new email is accepted for
    delivery. If that email fails, the earlier link keeps working until its own original
    expiry. At most two links work at once: when resends keep failing, the newest link and the
    one from before the first failure. A server that sends no email replaces the link at once.
    Cancelling the invite stops every link. Accepted/revoked invites can't be resent."""

    async def authorize(*, lock: bool = False) -> Invitation:
        inv = await session.get(
            Invitation, invitation_id, populate_existing=True, with_for_update=lock
        )
        if inv is None or inv.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found")
        await _require_invitation_manager(session, family_id, current.user.id, inv.role)
        return inv

    await authorize()
    await _prove_sharing_then_lock(request, family_id, current, session, redis)
    inv = await authorize(lock=True)  # an earlier resend's mail may be landing right now
    if inv.status != InvitationStatus.pending:
        raise HTTPException(status.HTTP_409_CONFLICT, "only pending invitations can be resent")
    # A fresh link is a fresh offer: held to the same age rule as minting one (the birth date
    # may have been recorded since, or the invite predates the rule).
    if inv.member_id is not None:
        member = await session.get(FamilyMember, inv.member_id)
        if member is not None:
            require_adult_account(member, tz=current.user.timezone, message=UNDERAGE_INVITE_MESSAGE)
    raw_token = secrets.token_urlsafe(32)
    # Keep the link already in the invitee's inbox until the new one is on its way. When one is
    # already kept, its replacement was never confirmed sent, so the kept one still wins.
    if live_previous_token(inv) is None:
        inv.previous_token, inv.previous_expires_at = inv.token, inv.expires_at
    inv.token = hash_token(raw_token)
    inv.expires_at = datetime.now(tz=UTC) + _INVITE_TTL
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.invitation_resend,
        family_id=family_id,
        resource=str(invitation_id),
    )
    await session.commit()
    family = await get_family(session, family_id)
    delivery = await _send_invite_email(
        email=inv.email,
        token=raw_token,
        inviter_name=current.user.display_name,
        family_name=family.name,
        user_id=current.user_id,
        family_id=family_id,
        kind=inv.kind,
        resent_invitation_id=inv.id,
    )
    return _invitation_out(inv, raw_token=raw_token, email_delivery=delivery)


async def _family_memberships(session: AsyncSession, family_id: uuid.UUID) -> list[Membership]:
    return list(
        (
            await session.execute(
                select(Membership)
                .where(Membership.family_id == family_id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )


async def _members_by_user(
    session: AsyncSession, family_id: uuid.UUID
) -> dict[uuid.UUID, uuid.UUID]:
    """user_id -> their FamilyMember id in this family (their profile). When a user has
    more than one member row, prefer the one flagged is_self."""
    rows = list(
        (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.user_id.is_not(None),
                )
            )
        ).scalars()
    )
    by_user: dict[uuid.UUID, uuid.UUID] = {}
    for m in rows:
        uid = m.user_id
        if uid is None:  # excluded by the query, but keeps the type checker happy
            continue
        if uid not in by_user or m.is_self:
            by_user[uid] = m.id
    return by_user


@router.get("/families/{family_id}/memberships", response_model=list[MembershipOut])
async def list_memberships(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MembershipOut]:
    """Everyone with a login on this family + their role — the Users page roster."""
    memberships = await _family_memberships(session, family_id)
    users = {
        u.id: u
        for u in (
            await session.execute(select(User).where(User.id.in_([m.user_id for m in memberships])))
        ).scalars()
    }
    # Map each login to its own FamilyMember (their profile) so the Users page can
    # link a row to that person's page. Prefer the member flagged is_self.
    member_by_user = await _members_by_user(session, family_id)
    out: list[MembershipOut] = []
    for m in memberships:
        u = users.get(m.user_id)
        if u is None:
            continue
        out.append(
            MembershipOut(
                user_id=u.id,
                email=u.email,
                display_name=u.display_name,
                role=m.role,
                email_status=email_status(u),
                pending_role=m.pending_role,
                is_self=u.id == current.user.id,
                member_id=member_by_user.get(u.id),
            )
        )
    out.sort(key=lambda x: (x.role != Role.owner, x.display_name.lower()))
    return out


@router.patch("/families/{family_id}/memberships/{user_id}", response_model=MembershipOut)
async def update_membership(
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    req: MembershipUpdate,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
) -> MembershipOut:
    """Change a co-member's role (owner/admin). Guards against self-edits, orphaning
    the family of its last owner, and non-owners granting ownership."""
    if user_id == current.user.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "you can't change your own role")
    memberships = await _family_memberships(session, family_id)
    target = next((m for m in memberships if m.user_id == user_id), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not a member of this family")

    actor = next((m for m in memberships if m.user_id == current.user.id), None)
    if not can_manage_membership(actor.role if actor else None, target.role):
        raise HTTPException(status.HTTP_403_FORBIDDEN, ACCESS_RANK_DENIED)
    if req.role == Role.owner and (actor is None or actor.role != Role.owner):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only an owner can grant ownership")
    if (
        target.role == Role.owner
        and req.role != Role.owner
        and not await has_surviving_owner(session, family_id, user_id)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "the family must keep at least one owner")

    if target.pending_role is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an owner must confirm or decline the pending role first"
        )
    user = (
        await session.execute(
            select(User).where(User.id == user_id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    rank = (Role.viewer, Role.member, Role.admin, Role.owner)
    elevating = req.role in (Role.admin, Role.owner) and rank.index(req.role) > rank.index(
        target.role
    )
    # Raising someone to admin follows the privileged-invitation rule: an admin
    # can only ask, an owner confirms on /confirm-role, and the address must be verified.
    pending_only = elevating and (actor is None or actor.role != Role.owner)
    if elevating and not pending_only and trusted_email(user) is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "email_unverified",
                "message": (
                    "They need to verify their email address before you can confirm this role."
                ),
            },
        )
    if pending_only:
        target.pending_role = req.role
    else:
        target.role = req.role
        await revoke_login_grants(session, family_id, user_id, role=req.role)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.membership_role_change,
        family_id=family_id,
        resource=str(user_id),
        reason="owner" if req.role == Role.owner and not pending_only else None,
    )
    await session.commit()
    member_by_user = await _members_by_user(session, family_id)
    return MembershipOut(
        user_id=user_id,
        email=user.email,
        display_name=user.display_name,
        role=target.role,
        email_status=email_status(user),
        pending_role=target.pending_role,
        is_self=False,
        member_id=member_by_user.get(user_id),
    )


async def _resolve_pending_role(
    session: AsyncSession,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    current: CurrentUser,
    redis,
    *,
    confirm: bool,
) -> MembershipOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # Lock the roster so two confirmations cannot both consume the same pending role.
    memberships = list(
        (
            await session.execute(
                select(Membership)
                .where(Membership.family_id == family_id)
                .order_by(Membership.family_id, Membership.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    actor = next((m for m in memberships if m.user_id == current.user.id), None)
    if actor is None or actor.role != Role.owner:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "only an owner can confirm or decline this role"
        )
    target = next((m for m in memberships if m.user_id == user_id), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not a member of this family")
    pending = target.pending_role
    if pending is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no role is waiting for confirmation")
    user = (
        await session.execute(
            select(User).where(User.id == user_id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    if confirm and trusted_email(user) is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "email_unverified",
                "message": (
                    "They need to verify their email address before you can confirm this role."
                ),
            },
        )
    if confirm:
        target.role = pending
    target.pending_role = None
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.membership_role_change,
        family_id=family_id,
        resource=str(user_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "memberships")
    await publish_user_change(redis, user_id, "profile")
    user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
    member_by_user = await _members_by_user(session, family_id)
    return MembershipOut(
        user_id=user_id,
        email=user.email,
        display_name=user.display_name,
        role=target.role,
        email_status=email_status(user),
        pending_role=target.pending_role,
        is_self=user_id == current.user.id,
        member_id=member_by_user.get(user_id),
    )


@router.post(
    "/families/{family_id}/memberships/{user_id}/confirm-role", response_model=MembershipOut
)
async def confirm_membership_role(
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MembershipOut:
    """An owner confirms the role offered by a privileged invitation."""
    return await _resolve_pending_role(session, family_id, user_id, current, redis, confirm=True)


@router.post(
    "/families/{family_id}/memberships/{user_id}/decline-role", response_model=MembershipOut
)
async def decline_membership_role(
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> MembershipOut:
    """An owner declines elevation, leaving the invited account's view-only access."""
    return await _resolve_pending_role(session, family_id, user_id, current, redis, confirm=False)


@router.delete(
    "/families/{family_id}/memberships/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_membership(
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Revoke a co-member's login access. Their tracked person + history stay (it
    becomes managed again — `user_id` is cleared). Can't remove yourself (use
    close-account) or the family's last owner."""
    if user_id == current.user.id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "use account closure to remove your own access"
        )
    memberships = await _family_memberships(session, family_id)
    target = next((m for m in memberships if m.user_id == user_id), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not a member of this family")
    actor = next((m for m in memberships if m.user_id == current.user.id), None)
    if not can_manage_membership(actor.role if actor else None, target.role):
        raise HTTPException(status.HTTP_403_FORBIDDEN, ACCESS_RANK_DENIED)
    if target.role == Role.owner and not await has_surviving_owner(session, family_id, user_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "the family must keep at least one owner")
    await detach_login(session, family_id, user_id, actor_id=str(current.user.id), reason="orphan")
    await session.commit()


@router.post(
    "/families/{family_id}/members/{member_id}/move-out",
    response_model=MoveOutResult,
    responses=AUTH_RESPONSES,
)
async def move_out(
    request: Request,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: MoveOutRequest,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> MoveOutResult:
    """Move a grown/claimed login member out into their own new family, with their
    data. Builds a per-person archive, stands up a fresh personal family for their
    login, re-imports the slice there, and detaches their login from this family
    (their person stays here — history retained, or reduced to a placeholder per
    ``retention``). A login-owned person must perform their own departure.

    Returns the new family id + its one-time recovery phrase (shown ONCE) and — when
    ``create_connection`` is set — a pending connection request. The purge is asynchronous;
    ``purged_counts`` is empty and the erasure request records the completed counts."""
    if not await family_actor_allowed(
        session, user_id=current.user_id, family_id=family_id, write=False
    ):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(404, "person not found in this family")
    # Authorize BEFORE revealing whether the member exists: owner/admin, or the member
    # themselves. Unavailable local authority is a 404 so native session classifiers
    # keep the signed-in login and offline vault.
    member = await session.get(FamilyMember, member_id, populate_existing=True)
    is_admin = await user_is_admin(session, current.user.id, family_id)
    is_self_move = (
        member is not None and member.user_id is not None and member.user_id == current.user.id
    )
    if not (is_admin or is_self_move):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "person not found in this family")
    member = await get_member(
        session, family_id, member_id, detail="person not found in this family"
    )
    require_person_departure_authority(member, current.user_id)
    if member.user_id is None:
        raise HTTPException(422, "member has no login to move out to")
    moving_user_id = member.user_id
    # The new family's recovery phrase is returned to the caller: re-authenticate like leave.
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "family_leave",
        req.password,
        req.totp_code,
        family_id=family_id,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )

    async def lock_families(new_family_id: uuid.UUID) -> None:
        try:
            await lock_user_inbound_families(
                session, moving_user_id, additional_family_ids=(family_id, new_family_id)
            )
        except LookupError:
            await refresh_current_user(session, current)
            raise MoveOutError(409, "Move-out unavailable. Please try again.") from None
        await refresh_current_user(session, current)
        if not await family_actor_allowed(
            session, user_id=current.user_id, family_id=family_id, write=False
        ):
            raise HTTPException(404, "person not found in this family")

    try:
        async with prepare_move_out(
            session,
            family_id=family_id,
            member_id=member_id,
            principal=current.principal,
            lock_families=lock_families,
        ) as prepared:
            member = await get_member(session, family_id, member_id)
            require_person_departure_authority(member, current.user_id)
            if member.user_id != moving_user_id:
                raise HTTPException(409, "Your family access changed. Please try again.")
            is_admin = await user_is_admin(session, current.user.id, family_id)
            is_self_move = member.user_id == current.user.id
            if not (is_admin or is_self_move):
                raise HTTPException(404, "person not found in this family")
            await recheck_owner_session(session, current, proof)
            link_epoch = auth_links.auth_credential_epoch(current.user)
            await recheck_reauth(session, current.user, proof)
            target_user_id = member.user_id
            try:
                outcome = await move_out_member(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    principal=current.principal,
                    actor_id=str(current.user.id),
                    dispatcher=dispatcher,
                    create_connection=req.create_connection,
                    bridge_proposer_user_id=current.user_id,
                    retention="full_copy",
                    prepared=prepared,
                )
            except MoveOutError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc
            if req.retention != "full_copy":
                try:
                    await cut_person(
                        session,
                        family_id,
                        member_id=member_id,
                        target_user_id=target_user_id,
                        stays=req.retention,
                        new_owner_user_id=None,
                        via="self" if is_self_move else "owner",
                        actor_id=str(current.user.id),
                        detach=False,
                    )
                except LookupError as exc:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "person not found") from exc
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(current.user.id),
                action=AuditAction.member_moveout,
                family_id=family_id,
                resource=str(member_id),
            )
            # A text-free departure announcement survives the placeholder sweep.
            session.add(
                Notification(
                    family_id=family_id,
                    kind="moved_out",
                    member_id=member_id,
                    due_on=datetime.now(UTC).date(),
                )
            )
            await session.commit()
            await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
            await dispatch_move_out_scans(session, prepared, dispatcher)
            await wake_erasure_safely(dispatcher)
            for fid in (family_id, outcome.new_family_id):
                for resource in ("members", "tree", "connections", "links", "notifications"):
                    await publish_change(redis, fid, resource)
            return MoveOutResult(
                new_family_id=outcome.new_family_id,
                recovery_phrase=outcome.recovery_phrase,
                connection_id=outcome.connection_id,
                imported_counts=outcome.imported_counts,
                purged_counts=outcome.purged_counts,
            )

    except MoveOutError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


CLAIM_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"description": description}
    for code, description in {
        400: "Current password or two-factor code missing or invalid",
        401: "Session no longer available",
        403: "Insufficient role",
        404: "Person not found in this family",
        409: "Claim permission, person or reauthentication proof unavailable",
        422: "Invalid request",
        429: "Claim permission attempt limit reached",
        503: "Claim checks temporarily unavailable",
    }.items()
}


@router.post(
    "/families/{family_id}/members/{member_id}/claim-grants",
    response_model=ClaimGrantOut,
    status_code=201,
    response_description="Independent single-use claim permission; token returned once",
    responses={**CLAIM_RESPONSES, **SHARING_RESPONSES},
)
async def create_claim_grant(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: ClaimGrantCreate,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> ClaimGrantOut:
    # Cheap preflight carries no authority across the KDF/family-lock boundary.
    await claim_mutation_limit(redis, current.user_id)
    await get_member(session, family_id, member_id)
    await require_sharing_auth(request, current, session, redis, family_id)
    proof = await auth_api.prepare_mutation_reauthentication(
        session,
        current,
        password=req.current_password,
        totp_code=req.totp_code,
        purpose="claim_grant",
        request=request,
        redis=redis,
        redis_degraded=redis_degraded,
        family_id=family_id,
        owner_proof=req,
        passkey=auth_api.reauth_passkey(req),
    )
    await session.rollback()
    with session.no_autoflush:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        users, memberships = await claim_grants.lock_claim_actors(
            session, family_id=family_id, user_ids={current.user_id, req.claimant_user_id}
        )
        if proof.credential_epoch is not None:
            await auth_links.recheck_owner_session(session, current)
        else:
            await refresh_current_user(session, current)
        if current.user_id not in memberships or memberships[current.user_id].role not in (
            Role.owner,
            Role.admin,
        ):
            raise HTTPException(403, "requires owner/admin role")
        await claim_grants.lock_claim_target(session, family_id, member_id)
        link_epoch = auth_links.auth_credential_epoch(users[current.user_id])
        await auth_api.consume_mutation_reauthentication(
            users[current.user_id],
            proof,
            session=session,
            purpose="claim_grant",
            redis=redis,
            redis_degraded=redis_degraded,
        )
        await session.flush()  # preserve transactional recovery-code consumption across refresh
        grant, token = await claim_grants.mint_claim_grant(
            session,
            family_id=family_id,
            member_id=member_id,
            issuer=users[current.user_id],
            claimant_user_id=req.claimant_user_id,
        )
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user_id),
            action=AuditAction.claim_grant_create,
            family_id=family_id,
            resource=str(member_id),
            details=AuditDetails(related_ids=(grant.id,)),
        )
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    response.headers["Cache-Control"] = "no-store"
    return ClaimGrantOut(id=grant.id, token=token, expires_at=grant.expires_at)


@router.delete(
    "/families/{family_id}/members/{member_id}/claim-grants",
    status_code=204,
    response_description="Outstanding claim permissions cancelled",
    responses=CLAIM_RESPONSES,
)
async def revoke_claim_grants(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    await claim_mutation_limit(redis, current.user_id)
    await get_member(session, family_id, member_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_family_admin(family_id, current, session)
    await lock_credential_user(session, current.user_id, token_version=current.token_version)
    await claim_grants.lock_claim_target(session, family_id, member_id, allow_owned=True)
    await claim_grants.revoke_person_claim_grants(session, family_id=family_id, member_id=member_id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user_id),
        action=AuditAction.claim_grant_revoke,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post(
    "/families/{family_id}/members/{member_id}/claim-self",
    response_model=FamilyMemberOut,
    response_description="Person claimed with independent permission",
    responses=CLAIM_RESPONSES,
)
async def claim_self(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: ClaimSelfRequest | None = Body(default=None),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> FamilyMemberOut:
    """Point your login at an existing person in this unit ("that one is me"), and drop the
    empty placeholder person your account was created with.

    The step after seeding a unit from an imported archive (which creates everyone as a
    managed person). A separate verified owner/admin must issue a single-use grant.
    409 if the person already has their own login, or if your current profile has data of
    its own (that's a merge, which this deliberately won't guess at)."""

    async def revalidate() -> None:
        await refresh_current_user(session, current)

    member = await claim_self_member(
        session,
        family_id=family_id,
        member_id=member_id,
        user=current.user,
        grant_token=req.grant_token if req else None,
        revalidate=revalidate,
    )
    await session.commit()
    await publish_change(redis, family_id, "members")
    await publish_change(redis, family_id, "tree")
    # is_self in the response is per-caller (like app/api/members.py _member_out), not the
    # stored root column — the claimer must see themself as "you" even when the stored
    # column stayed False (a co-member claiming without transferring the family's root).
    await hydrate_member_display_names(session, family_id, [member])
    out = FamilyMemberOut.model_validate(member)
    out.is_self = member.user_id == current.user.id
    return out


INVITE_UNAVAILABLE = {
    "code": "invitation_unavailable",
    "message": (
        "This invitation is no longer available. Ask the person who invited you for a new link."
    ),
}
INVITE_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"description": description}
    for code, description in {
        400: "Invalid or expired invitation proof",
        409: "Invitation cannot currently be completed",
        413: "Invitation request or record exceeds the size limit",
        422: "Invalid request",
        429: "Invitation attempt limit reached",
        503: "Invitation checks temporarily unavailable",
    }.items()
}


@router.post(
    "/invitations/accept/start",
    response_model=InvitationProofSentOut,
    status_code=202,
    response_description="If the invitation is available, inbox proof has been requested",
    responses=INVITE_RESPONSES,
)
async def start_accept_invitation(
    req: InvitationAcceptStartRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    x_capability_handle: CapabilityHandle = None,
) -> InvitationProofSentOut:
    budget = StoreBudget()
    async with auth_store_transaction(budget=budget):
        await admit_request(
            redis, request, "email_verify", email=current.user.email, current=current
        )
    # An opened offer handle with an empty body.
    offer = await invitation_offer_input(redis, handle=x_capability_handle)
    try:
        if offer is None:
            raise HTTPException(404, INVITE_UNAVAILABLE)
        invitation = await get_valid_invitation_by_hash(
            session, offer.token_hash, invitation_id=offer.invitation_id, lock=False
        )
    except HTTPException:
        return InvitationProofSentOut(challenge_id=uuid.uuid4())
    async with auth_store_transaction(budget=budget):
        await invitation_attempt_limit(redis, invitation.id, stage="start", email=invitation.email)
    await refresh_current_user(session, current)
    if invitation.kind != "join" or ip._email(invitation.email) != ip._email(current.user.email):
        return InvitationProofSentOut(challenge_id=uuid.uuid4())
    try:
        issued = await ip.issue_invite_challenge(
            session,
            invitation,
            password=None,
            registration=None,
            user=current.user,
            admission_deadline=budget.deadline(),
            offer_hash=offer.token_hash,
        )
    except HTTPException as exc:
        if exc.status_code not in (429, 503):
            raise
        return InvitationProofSentOut(
            challenge_id=await ip.pending_invite_challenge_id(
                session, invitation, user=current.user
            )
        )
    inviter, family_id = invitation.invited_by_user_id, invitation.family_id
    await session.commit()
    ip.spawn_invite_proof_mail(
        issued,
        inviter_user_id=cast(uuid.UUID, inviter),
        family_id=family_id,
    )
    return InvitationProofSentOut(challenge_id=issued.challenge.id)


async def accept_invitation_action(
    session: AsyncSession,
    redis: Any,
    current: CurrentUser,
    *,
    budget: StoreBudget,
    challenge_id: uuid.UUID | None,
    resolve: Callable[[uuid.UUID | None, bool], Awaitable[Invitation]],
    check: Callable[[EmailChallenge, Invitation, User], bool],
) -> UnitOut:
    """Existing-account acceptance, shared by the token body and a capability handle. The
    offer and inbox proof are re-resolved and checked under the final locks and consumed
    only in the successful transaction."""
    if challenge_id is None:
        code = (
            "email_unverified" if current.user.email_verified_at is None else "inbox_proof_required"
        )
        message = "Confirm your email to accept this invitation. Reload this page to get a code."
        raise HTTPException(409, {"code": code, "message": message})
    try:
        preflight = await resolve(None, False)
        async with auth_store_transaction(budget=budget):
            await invitation_attempt_limit(
                redis, preflight.id, stage="verify", email=preflight.email
            )
        invitation = await resolve(current.user_id, True)
    except HTTPException as exc:
        if exc.status_code in (409, 429, 503):
            raise
        raise HTTPException(400, INVITE_UNAVAILABLE) from None
    await refresh_current_user(session, current)
    # Read current credentials after the family freeze, before target/invite/challenge rows.
    user = await lock_credential_user(session, current.user_id)
    if user.token_version != current.token_version:
        raise HTTPException(400, ev.CODE_INVALID)
    if invitation.member_id is not None:
        member = await session.scalar(
            select(FamilyMember)
            .where(FamilyMember.id == invitation.member_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            member is None
            or member.family_id != invitation.family_id
            or member.erasure_requested_at is not None
        ):
            raise HTTPException(400, INVITE_UNAVAILABLE)
    locked_invitation = await session.scalar(
        select(Invitation)
        .where(Invitation.id == invitation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_invitation is None:
        raise HTTPException(400, INVITE_UNAVAILABLE)
    invitation = locked_invitation
    ch = await session.scalar(
        select(EmailChallenge)
        .where(
            EmailChallenge.id == challenge_id,
            EmailChallenge.purpose.in_(ev._INVITE_PURPOSES),
            EmailChallenge.payload["invite_id"].as_string() == str(invitation.id),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ch is None or not check(ch, invitation, user):
        await session.commit()
        raise HTTPException(400, ev.CODE_INVALID)
    try:
        family = await apply_acceptance(session, invitation, user, tz=user.timezone)
    except HTTPException as exc:
        await session.rollback()
        if exc.status_code in (401, 403):
            raise HTTPException(409, exc.detail) from exc
        raise
    membership = (
        await session.execute(
            select(Membership).where(
                Membership.user_id == user.id, Membership.family_id == family.id
            )
        )
    ).scalar_one()
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)
    ev.consume(ch)
    result = UnitOut(
        id=family.id,
        name=family.name,
        is_personal=family.is_personal,
        role=membership.role,
        pending_role=membership.pending_role,
    )
    await session.commit()
    return result


class MemberPublicKeyOut(BaseModel):
    user_id: uuid.UUID
    pub_user_kem: str | None = None
    pub_user_sign: str | None = None
    has_family_key: bool = False
    # The day this member reset their password, while they wait for the key to be shared again.
    # Only for an owner or admin, who decide whether to share it.
    reset_on: date | None = None


class MemberKeyWrapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID
    key_epoch: int = Field(ge=1)
    wrapped_vk: str = Field(min_length=1, max_length=4096)
    signature: str = Field(min_length=1, max_length=256)


class MemberKeyWrapOut(BaseModel):
    family_id: uuid.UUID
    user_id: uuid.UUID
    key_epoch: int
    signer_user_id: uuid.UUID


@router.get("/units/{family_id}/member-keys/public", response_model=list[MemberPublicKeyOut])
async def list_member_public_keys(
    family_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> list[MemberPublicKeyOut]:
    """Return each unit member's public KEM/signing keys so an owner can wrap a ``tno_v3``
    family key to another member and recipients can verify the signer's public key."""
    reservation = await admit_authenticated(redis, current, request, "security_read")
    try:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
        current_epoch = fk.key_epoch if fk is not None else 1
        wraps = {
            row.user_id: row
            for row in (
                await session.execute(
                    select(FamilyMemberKey).where(
                        FamilyMemberKey.family_id == family_id,
                        FamilyMemberKey.key_epoch == current_epoch,
                    )
                )
            ).scalars()
        }
        members = (
            await session.execute(
                select(User)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.family_id == family_id, User.is_active.is_(True))
            )
        ).scalars()
        sees_resets = await user_is_admin(session, current.user_id, family_id)
        # A deactivated login is left out: a key change gives it no copy either.
        # A wrap kept through a credential reset is sealed to the replaced public key: that
        # member does not hold the family key until someone shares it again.
        listed = [
            MemberPublicKeyOut(
                user_id=member.id,
                pub_user_kem=b64u_encode(bytes(member.pub_user_kem))
                if member.pub_user_kem
                else None,
                pub_user_sign=b64u_encode(bytes(member.pub_user_sign))
                if member.pub_user_sign
                else None,
                has_family_key=member.id in wraps and wrap_is_usable(member, wraps[member.id]),
                reset_on=reset_on(member, family_id) if sees_resets else None,
            )
            for member in members
        ]
        for row in listed:
            if row.has_family_key:
                row.reset_on = None  # shared again since: nothing is waiting
        return listed
    finally:
        await auth_finish(redis, reservation, outcome="passed")


@router.post(
    "/units/{family_id}/member-keys",
    response_model=MemberKeyWrapOut,
    status_code=status.HTTP_201_CREATED,
)
async def wrap_family_key_for_member(
    family_id: uuid.UUID,
    req: MemberKeyWrapIn,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> MemberKeyWrapOut:
    """Wrap a ``tno_v3`` family key bundle to another member of the unit.

    Requires a canonical raw-64B Ed25519 signature by ``current.user.pub_user_sign`` over
    ``dm-fmk-sig-v3|fmk:v3:<family_id>:<user_id>:<key_epoch>|<wrapped_vk>``.
    """
    reservation = await admit_authenticated(redis, current, request, "credential_change")
    try:
        return await _wrap_family_key_for_member_body(family_id, req, current, session)
    finally:
        await auth_finish(redis, reservation, outcome="passed")


class FamilyClaimStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: uuid.UUID
    token: str = Field(min_length=20, max_length=128)


class FamilyClaimStartOut(BaseModel):
    family_id: uuid.UUID
    key_epoch: int
    pub_vault: str
    recovery_wrapped: str
    possession_challenge: str


class FamilyClaimFinishIn(PasskeyReauthRequest):
    """The claim, plus the erase of the family this login holds now: one account owns one
    family, so the restored family replaces it. Re-authenticated like a family erase (the
    password or an OPAQUE KE3, the enrolled second factor) with a typed ``confirm="DELETE"``."""

    model_config = ConfigDict(extra="forbid")

    family_id: uuid.UUID
    token: str = Field(min_length=20, max_length=128)
    key_epoch: int = Field(ge=1)
    wrapped_vk: str = Field(min_length=1, max_length=4096)
    signature: str = Field(min_length=1, max_length=256)
    possession_proof: str = Field(min_length=43, max_length=44)
    replace_family_id: uuid.UUID
    password: str = Field(default="", max_length=1024, repr=False)
    totp_code: str | None = Field(default=None, max_length=32)
    confirm: str


class FamilyClaimFinishOut(BaseModel):
    family_id: uuid.UUID


@router.post("/family-claims/start", response_model=FamilyClaimStartOut)
async def start_family_claim(
    req: FamilyClaimStartIn,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> FamilyClaimStartOut:
    """Open a family restored from a backup with the operator's one-time link: check the link
    (not spent here) and return the family's phrase-wrapped keys plus a possession challenge
    for this login. The recovery phrase is used on the device only."""
    reservation = await admit_authenticated(redis, current, request, "credential_change")
    outcome: Literal["passed", "failed"] = "failed"
    try:
        out = await family_claim.start(session, current.user, req.family_id, req.token)
        await session.commit()
        outcome = "passed"
        return FamilyClaimStartOut(**out)
    finally:
        await auth_finish(redis, reservation, outcome=outcome)


@router.post(
    "/family-claims/finish",
    response_model=FamilyClaimFinishOut,
    status_code=status.HTTP_201_CREATED,
)
async def finish_family_claim(
    req: FamilyClaimFinishIn,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> FamilyClaimFinishOut:
    """Spend the link: check the possession proof and the signed key copy, make this login the
    restored family's owner, and erase the family it held until now in the same transaction.
    Refused unless that family is this login's only one and it is its only login."""
    if req.confirm != "DELETE":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "type DELETE to confirm")
    if req.replace_family_id == req.family_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, family_claim.CLAIM_INVALID)
    # A made-up link is refused before the re-auth and before any lock or erasure preparation
    # touches the family it names.
    await family_claim.require_live_link(session, req.family_id, req.token)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "family_erase",
        req.password,
        req.totp_code,
        family_id=req.replace_family_id,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    try:
        # The restored family has no logins, so the preparation adds nobody for it; naming it
        # takes both crypto locks in one sorted step.
        async with prepare_erasure(session, family_ids=[req.replace_family_id, req.family_id]):
            current.user = await lock_credential_user(
                session, current.user_id, token_version=current.token_version
            )
            await recheck_owner_session(session, current, proof)
            link_epoch = auth_links.auth_credential_epoch(current.user)
            await recheck_reauth(session, current.user, proof)
            await family_claim.require_sole_family(session, current.user.id, req.replace_family_id)
            await family_claim.finish(
                session,
                current.user,
                req.family_id,
                req.token,
                key_epoch=req.key_epoch,
                wrapped_vk=req.wrapped_vk,
                signature=req.signature,
                possession_proof=req.possession_proof,
            )
            await cut_family(
                session,
                req.replace_family_id,
                requested_by=current.user.id,
                via="self",
                actor_id=str(current.user.id),
            )
    except MembershipChangedError:
        raise HTTPException(409, "Your family access changed. Please try again.") from None
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    await wake_erasure_safely(dispatcher)
    await publish_change(redis, req.family_id, "memberships")
    await publish_user_change(redis, current.user.id, "profile")
    return FamilyClaimFinishOut(family_id=req.family_id)


async def _wrap_family_key_for_member_body(
    family_id: uuid.UUID,
    req: MemberKeyWrapIn,
    current: CurrentUser,
    session: AsyncSession,
) -> MemberKeyWrapOut:
    # Every read below, and the check-then-insert of the wrap, runs under the family's crypto
    # transaction lock, as the sibling membership mutations do: two concurrent shares then
    # serialize instead of one ending in an integrity error. The route dependency already
    # holds it; taking it here keeps the body safe on its own (it is re-entrant).
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    fk = await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if fk is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "family key not found")
    if fk.custody_mode != CUSTODY_TNO_V3:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "member key wrapping is only supported for tno_v3 families",
        )
    if req.key_epoch != fk.key_epoch:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"key_epoch mismatch (expected {fk.key_epoch}, got {req.key_epoch})",
        )
    target_membership = await session.scalar(
        select(Membership)
        .where(
            Membership.family_id == family_id,
            Membership.user_id == req.user_id,
        )
        .execution_options(populate_existing=True)
    )
    if target_membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "target user is not a member of this unit")
    target_user = await session.get(User, req.user_id, populate_existing=True)
    if target_user is None or not target_user.pub_user_kem:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "target member has no public KEM key enrolled",
        )
    if not current.user.pub_user_sign:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "signer has no public Ed25519 signing key enrolled",
        )
    try:
        wrapped_vk = b64u_decode(req.wrapped_vk)
        signature = b64u_decode(req.signature)
    except Exception as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid base64url encoding"
        ) from exc
    if not wrapped_vk:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "wrapped_vk is required")
    if len(signature) != 64:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "signature must be a raw 64-byte Ed25519 value"
        )
    sign_pk = Ed25519PublicKey.from_public_bytes(bytes(current.user.pub_user_sign))
    canonical_msg = (
        b"dm-fmk-sig-v3|"
        + f"fmk:v3:{family_id}:{req.user_id}:{fk.key_epoch}".encode("ascii")
        + b"|"
        + wrapped_vk
    )
    try:
        sign_pk.verify(signature, canonical_msg)
    except InvalidSignature as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid signature") from exc

    existing = await session.scalar(
        select(FamilyMemberKey)
        .where(
            FamilyMemberKey.family_id == family_id,
            FamilyMemberKey.user_id == req.user_id,
            FamilyMemberKey.key_epoch == fk.key_epoch,
        )
        .execution_options(populate_existing=True)
    )
    if existing is None:
        session.add(
            FamilyMemberKey(
                family_id=family_id,
                user_id=req.user_id,
                key_epoch=fk.key_epoch,
                wrapped_vk=wrapped_vk,
                signer_user_id=current.user.id,
                signature=signature,
            )
        )
    else:
        # Replacing a wrap that already exists for this epoch substitutes the key that member's
        # device will trust: a wrap of an attacker-chosen bundle makes the target encrypt new
        # records under a key the signer knows and nobody else can read. So an existing wrap is
        # replaced only by its own member, or by an OWNER for a non-owner member (the co-owner
        # re-wrap after a credential reset). An admin never rewrites an owner's or a peer's wrap.
        caller_membership = await session.scalar(
            select(Membership)
            .where(
                Membership.family_id == family_id,
                Membership.user_id == current.user.id,
            )
            .execution_options(populate_existing=True)
        )
        replaces_own = req.user_id == current.user.id
        caller_is_owner = caller_membership is not None and caller_membership.role == Role.owner
        owner_replaces_non_owner = caller_is_owner and target_membership.role != Role.owner
        # A wrap kept through the target's credential reset opens nothing (it is sealed to the
        # public key that reset replaced), so sharing again is a first share, not a substitution.
        # An OWNER's dead wrap is still shared again only by another owner (or the owner
        # themself): an admin choosing the key an owner's device will trust is the substitution
        # this check exists to stop.
        replaces_dead_wrap = not wrap_is_usable(target_user, existing) and (
            target_membership.role != Role.owner or caller_is_owner
        )
        if not (replaces_own or owner_replaces_non_owner or replaces_dead_wrap):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "member_key_exists",
                    "message": "This member already holds the family key for this epoch.",
                },
            )
        existing.wrapped_vk = wrapped_vk
        existing.signer_user_id = current.user.id
        existing.signature = signature

    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.unit_update,
        family_id=family_id,
        resource=str(req.user_id),
    )
    await session.commit()
    return MemberKeyWrapOut(
        family_id=family_id,
        user_id=req.user_id,
        key_epoch=fk.key_epoch,
        signer_user_id=current.user.id,
    )
