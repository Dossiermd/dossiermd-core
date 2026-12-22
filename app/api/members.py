"""People, biological relationships, and the family-tree view.

A *FamilyMember* is any tracked person — including non-login relatives like a
mother, father, or grandparent recorded purely so their (medically relevant)
history lives in the tree. Relationships between members form the genetic graph
that drives degree-of-relatedness and, later, hereditary propagation.

All endpoints here are unit-scoped and require unit membership. (Per-action role
enforcement beyond membership remains a known gap — see SECURITY.md.)
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import prepare_reauth, reauth_passkey, recheck_owner_session, recheck_reauth
from app.api.uploads import conditional_image_response, read_capped
from app.audit.log import record_audit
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
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.document import ScanStatus
from app.models.family import Family, FamilyMember
from app.models.member_link import LinkStatus, MemberLink
from app.models.record import RecordType
from app.models.relationship import MemberRelationship, RelationType
from app.models.report import ProfileShareLink
from app.realtime import publish_change
from app.schemas import (
    ConnectedTreeEdge,
    ConnectedTreeNode,
    ConnectedTreeResponse,
    ConnectedUnitRef,
    ErasureAcceptedOut,
    FamilyMemberCreate,
    FamilyMemberOut,
    FamilyMemberUpdate,
    HereditaryRiskItem,
    MemberDeleteRequest,
    RelationshipCreate,
    RelationshipOut,
    ReportShareCreate,
    ReportShareLinkOut,
    TreeEdge,
    TreeNode,
    TreeRepresentation,
    TreeResponse,
)
from app.schemas.foreground import FOREGROUND_KDF_RESPONSES
from app.schemas.quota import quota_responses
from app.schemas.recent_auth import SHARING_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.tno_metadata import (
    hydrate_member_display_names,
    is_tno_v3_family,
    open_tno_grant_cipher,
    persist_and_mask_member_name,
)
from app.services import auth_links
from app.services import records as records_service
from app.services.api_key import lock_credential_user
from app.services.email import (
    EMAIL_WAIT_S,
    OUTWARD_SHARE_SUBJECT,
    capability_link,
    outward_share_intro,
    send_link_email,
)
from app.services.erasure.cut import cut_person
from app.services.family_tree import (
    DEFAULT_MAX_UNITS,
    assemble_connected_tree,
    group_representations,
    visible_logical_ids,
)
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.file_safety import SIGNATURE_BYTES, classify_file
from app.services.file_scan import commit_and_purge
from app.services.hereditary import compute_hereditary_risk
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.link_revoke import link_revoke_rights, may_revoke_link, require_link_revoker
from app.services.malware import MalwareScanner, get_scanner
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member as resolve_member
from app.services.members import require_person_departure_authority
from app.services.outward import retire_link_blobs, sealed_mint_required
from app.services.photo import (
    ALLOWED_CONTENT_TYPES,
    MAX_PHOTO_BYTES,
    clear_member_photo,
    set_member_photo,
)
from app.services.quota import (
    admit_person_creation,
    ensure_member_seat,
    get_family,
    lock_family,
)
from app.services.recent_auth import require_sharing_auth
from app.services.report_sections import (
    DOCTOR_SELECTION_POLICY,
    ReviewedReport,
    link_review_required,
)
from app.services.report_share import (
    REPORT_UNAVAILABLE,
    ReportUnavailableError,
    create_report_link,
    link_sections,
    list_report_links,
)
from app.services.retry_errors import AUTH_RESPONSES
from app.services.schedule import silence_member_reminders
from app.services.share_link import preflight_then_prepare, require_capability_release
from app.services.tree import (
    DEFAULT_MAX_DEGREE,
    classify_relations,
    compute_tree,
    creates_ancestry_cycle,
    relation_label,
    shared_parent_edges,
)
from app.tasks import TaskDispatcher, commit_and_run_followups, wake_erasure_safely

router = APIRouter(prefix="/families/{family_id}", tags=["members"])


async def _get_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    member = await resolve_member(session, family_id, member_id)
    return member


async def _attach_link_info(
    session: AsyncSession, family_id: uuid.UUID, members: list[FamilyMember]
) -> None:
    """Tag each member with the connected unit they're identity-linked to (a
    *confirmed* MemberLink), so the UI marks shared-in people "Linked", not
    "Managed". Sets a transient ``linked_unit_name`` attribute (None if unlinked).
    """
    for m in members:
        m.linked_unit_name = None  # type: ignore[attr-defined]
    links = (
        await session.execute(
            select(MemberLink).where(
                MemberLink.status == LinkStatus.confirmed,
                or_(MemberLink.a_family_id == family_id, MemberLink.b_family_id == family_id),
            )
        )
    ).scalars()
    member_other: dict[uuid.UUID, uuid.UUID] = {}
    for link in links:
        if link.a_family_id == family_id:
            member_other[link.a_member_id] = link.b_family_id
        if link.b_family_id == family_id and link.b_member_id is not None:
            member_other[link.b_member_id] = link.a_family_id
    if not member_other:
        return
    names = dict(
        (
            await session.execute(
                select(Family.id, Family.name).where(Family.id.in_(set(member_other.values())))
            )
        ).all()
    )
    for m in members:
        other = member_other.get(m.id)
        if other is not None:
            m.linked_unit_name = names.get(other)  # type: ignore[attr-defined]


def _member_out(m: FamilyMember, caller_id: uuid.UUID) -> FamilyMemberOut:
    """Serialize a member with ``is_self`` computed **relative to the caller** (their
    own login ``user_id``) — NOT the stored ``is_self`` column, which marks the family's
    *root* person. Without this, a co-login on a shared family (e.g. Riley on the
    owner's family) sees the owner flagged as "you" everywhere: the account avatar/
    initial, member-picker defaults, "(you)" labels, and the Android self-member."""
    out = FamilyMemberOut.model_validate(m)
    out.is_self = m.user_id == caller_id
    return out


# --- People ----------------------------------------------------------------

_LIFE_DATE_FIELDS = frozenset(
    {"birth_year", "birth_date", "is_deceased", "deceased_on", "deceased_on_approximate"}
)


def _life_date_errors(
    *,
    birth_year: int | None,
    birth_date: datetime.date | None,
    is_deceased: bool | None,
    deceased_on: datetime.date | None,
    deceased_on_approximate: bool | None,
    changed: set[str] | frozenset[str],
) -> list[dict[str, Any]]:
    """Impossible life dates as FastAPI-validation-shaped errors (the clients already render
    a list detail as sentences). Messages name the field, never the value.

    Compares at the coarsest precision the data has: an approximate date of passing is only
    its year. The death checks run only when the person IS deceased, so a stale
    ``deceased_on`` left on a living person (Android can't clear it) never blocks an edit.
    There is deliberately no ``birth_year == birth_date.year`` rule — Android can't clear
    ``birth_date``, so it would refuse a legitimate year-only correction.
    Assist twin (never the guard): web/src/lib/lifeDates.ts ``lifeDatesProblem``."""
    # +1 day: a caller whose local date is already ahead of UTC may enter "today".
    latest = datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=1)
    errors: list[tuple[str, str]] = []
    if birth_year is not None and birth_year > latest.year:
        errors.append(("birth_year", "Birth year can't be in the future."))
    if birth_date is not None and birth_date > latest:
        errors.append(("birth_date", "Date of birth can't be in the future."))
    if is_deceased and deceased_on is not None:
        if deceased_on > latest:
            errors.append(("deceased_on", "Date of passing can't be in the future."))
        before_birth = (birth_year is not None and deceased_on.year < birth_year) or (
            birth_date is not None
            and (
                deceased_on.year < birth_date.year
                if deceased_on_approximate
                else deceased_on < birth_date
            )
        )
        if before_birth:
            # Point at what the caller changed: the date of passing unless only a birth
            # field was sent (then that field — the stored death is not what they edited).
            if "deceased_on" in changed or "is_deceased" in changed:
                loc = "deceased_on"
            elif "birth_date" in changed:
                loc = "birth_date"
            elif "birth_year" in changed:
                loc = "birth_year"
            else:  # only deceased_on_approximate was sent
                loc = "deceased_on"
            errors.append((loc, "Date of passing can't be before the date of birth."))
    return [{"type": "value_error", "loc": ["body", f], "msg": m} for f, m in errors]


async def _maybe_record_cause_of_death(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member: FamilyMember,
    cause: str | None,
    hereditary: bool,
    current: CurrentUser,
    dispatcher: TaskDispatcher,
) -> bool:
    """Store an optional cause of death as a condition record for a deceased member.

    The family-history-first way to keep a cause of death is as a (usually hereditary)
    condition, so it flows into hereditary-risk, family-history nudges and export — not a
    dead-end column. Created + propagated exactly like any record from POST /records.
    No-op unless the member is deceased and a non-empty cause was supplied. Returns True
    when a record was created."""
    cause = (cause or "").strip()
    if not member.is_deceased or not cause:
        return False
    record = await records_service.create_record(
        session,
        family_id=family_id,
        member_id=member.id,
        record_type=RecordType.condition,
        title=cause,
        body="Cause of death",
        occurred_on=member.deceased_on,
        occurred_on_approximate=member.deceased_on is not None,
        is_hereditary=hereditary,
        principal=current.principal,
    )
    await dispatcher.propagate(session, record, current.user.id)
    return True


@router.post(
    "/members",
    response_description="Original create result or previously committed acknowledgement",
    response_model=FamilyMemberOut,
    status_code=status.HTTP_201_CREATED,
    responses=quota_responses("member_limit_reached", "person_creation_limit", conflicts=(409,)),
)
async def create_member(
    family_id: uuid.UUID,
    req: FamilyMemberCreate,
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
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> FamilyMemberOut:
    errors = _life_date_errors(
        birth_year=req.birth_year,
        birth_date=req.birth_date,
        is_deceased=req.is_deceased,
        deceased_on=req.deceased_on,
        deceased_on_approximate=req.deceased_on_approximate,
        changed=_LIFE_DATE_FIELDS,
    )
    if errors:
        raise HTTPException(422, detail=errors)  # int literal: the constant was renamed
    # A form's retry after a lost response answers with the person the first attempt
    # created. Looked up BEFORE the seat check: that attempt may have taken the last seat, and
    # its retry would otherwise be refused for the person it is asking about. Nothing else
    # runs on a replay — no second cause-of-death condition, no second relationship, no
    # second fan-out. A seat 403 or a relationship 404/409 below rolls the reservation back
    # with everything else, so the key is not spent.
    caller_id = current.user.id  # before reserve(): its race path expires loaded objects
    # The receipt INSERT takes a user FK lock. Take the family lock first (the seat
    # check's row lock and a cause-of-death cipher re-enter it).
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    reservation = await reserve(session, request, caller_id, form_endpoint("member", family_id))
    if isinstance(reservation, Replayed):
        member = await _get_member(session, family_id, reservation.resource_id)
        await _attach_link_info(session, family_id, [member])
        return _member_out(member, caller_id)
    await ensure_member_seat(session, await get_family(session, family_id))
    # A new person spends the caller's daily allowance (20/UTC day, all families);
    # the replay above returned first, so a retry never spends it twice.
    await admit_person_creation(session, actor_user_id=caller_id, incoming=1)
    rel = req.relationship
    if rel is not None:
        # Lock the unit BEFORE the INSERT: on Postgres the new row's foreign-key check holds
        # KEY SHARE on the family row, so locking only in _add_relationship would be an
        # upgrade that deadlocks two concurrent adds. Re-entrant: that later call is a no-op.
        await lock_family(session, family_id)
    member_id = uuid.uuid4()
    tno_v3 = await is_tno_v3_family(session, family_id)
    clean_name = req.display_name.strip() if tno_v3 else req.display_name
    display_name_ct: bytes | None = None
    member = FamilyMember(
        id=member_id,
        family_id=family_id,
        display_name="" if tno_v3 else req.display_name,
        relationship_label=req.relationship_label,
        sex=req.sex,
        birth_year=req.birth_year,
        birth_date=req.birth_date,
        is_deceased=req.is_deceased,
        deceased_on=req.deceased_on,
        deceased_on_approximate=req.deceased_on_approximate,
        blood_type=req.blood_type,
    )
    if tno_v3:
        tc = await open_tno_grant_cipher(session, family_id)
        try:
            if tc.strict_versioned:
                display_name_ct = tc.encrypt_str(
                    clean_name, context=member.aad_context("display_name_ciphertext")
                )
                member.display_name_ciphertext = display_name_ct
            else:
                member.display_name = clean_name
        finally:
            tc.close()
    session.add(member)
    await session.flush()
    if display_name_ct is not None:
        from sqlalchemy.orm.attributes import set_committed_value

        set_committed_value(member, "display_name", clean_name)
    if reservation is not None:
        reservation.resource_id = member.id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.member_create,
        family_id=family_id,
        resource=str(member.id),
    )
    # The chosen relationship is made in THIS transaction: a failure (e.g. a person not in
    # this unit -> 404) rolls the whole create back, so no unlinked person is left behind.
    if rel is not None:
        new_is_child = rel.relation_type == RelationType.parent and not rel.new_is_parent
        await _add_relationship(
            session,
            family_id,
            RelationshipCreate(
                from_member_id=rel.other_member_id if new_is_child else member.id,
                to_member_id=member.id if new_is_child else rel.other_member_id,
                relation_type=rel.relation_type,
                note=None,
                link_shared_parents=rel.link_shared_parents,
                half=rel.half,
                biological=rel.biological,
            ),
            current,
        )
    # After the edge: propagation (auto-share, first-degree nudges) must see how this
    # person is related, and nothing is enqueued before a failure that could roll it back.
    created_record = await _maybe_record_cause_of_death(
        session,
        family_id=family_id,
        member=member,
        cause=req.cause_of_death,
        hereditary=req.cause_of_death_hereditary,
        current=current,
        dispatcher=dispatcher,
    )
    # Commit then broadcast so other views/devices (people list, tree) refetch live.
    await commit_and_run_followups(session)
    await publish_change(redis, family_id, "members")
    await publish_change(redis, family_id, "tree")
    if rel is not None:
        await publish_change(redis, family_id, "relationships")
    if created_record:
        await publish_change(redis, family_id, "records")
    return _member_out(member, current.user.id)


@router.get("/members", response_model=list[FamilyMemberOut])
async def list_members(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[FamilyMemberOut]:
    rows = await session.execute(
        select(FamilyMember).where(
            FamilyMember.family_id == family_id,
            FamilyMember.erasure_requested_at.is_(None),
        )
    )
    members = list(rows.scalars())
    await hydrate_member_display_names(session, family_id, members)
    await _attach_link_info(session, family_id, members)
    return [_member_out(m, current.user.id) for m in members]


@router.get("/members/{member_id}", response_model=FamilyMemberOut)
async def get_member(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> FamilyMemberOut:
    member = await _get_member(session, family_id, member_id)
    await _attach_link_info(session, family_id, [member])
    return _member_out(member, current.user.id)


@router.get("/members/{member_id}/hereditary-risk", response_model=list[HereditaryRiskItem])
async def member_hereditary_risk(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[HereditaryRiskItem]:
    """Hereditary conditions present in this person's blood relatives — what they may be
    predisposed to. Rooted at this member, over consanguineous paths (degree ≥ 1)."""
    await _get_member(session, family_id, member_id)
    async with open_family_cipher(
        session, family_id, current.principal, reason="hereditary risk", for_write=False
    ) as cipher:
        # Authenticated owner viewing their own family — may see Tier-2 conditions
        # (the user can already read these records directly).
        return await compute_hereditary_risk(
            session, family_id, member_id, cipher, include_excluded=True
        )


def _report_link_out(
    link: ProfileShareLink, raw_token: str | None = None, *, can_revoke: bool = True
) -> ReportShareLinkOut:
    # token/url only at creation — the token is stored hashed, so listed links can't
    # reproduce the URL (copy it when you create the link).
    return ReportShareLinkOut(
        id=link.id,
        token=raw_token,
        url=capability_link("report", raw_token) if raw_token else None,
        password_protected=link.password_hash is not None or link.auth_verifier is not None,
        sections=[] if link.hub_ref else link_sections(link),
        hub_ref=link.hub_ref,
        member_id=link.member_id,
        expires_at=link.expires_at,
        created_at=link.created_at,
        revoked_at=link.revoked_at,
        last_accessed_at=link.last_accessed_at,
        access_count=link.access_count,
        selection_policy_version=link.selection_policy_version,
        label=link.label,
        review_required=link_review_required(link),
        can_revoke=can_revoke,
    )


@router.post(
    "/members/{member_id}/report-links",
    responses={
        **FOREGROUND_KDF_RESPONSES,
        **SHARING_RESPONSES,
        404: {
            "description": (
                "Feature not available, or the person's report is unavailable "
                "(fixed copy; never an identity or erasure explanation)."
            )
        },
        409: {
            "description": (
                "Private source or current sharing policy refusal (private_source includes a "
                "fixed message), or a review refusal: detail.code report_review_required "
                "(no current receipt) or report_changed (the report differs from the review). "
                "Nothing is created, hashed or sent."
            )
        },
        429: {"description": "The family's report-work budget is spent; see Retry-After."},
        422: {
            "description": (
                "Invalid request, or a report selection refusal: the machine code is "
                "report_sections_empty, report_section_unknown, report_sections_null or "
                "report_sections_hub_only."
            ),
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                            {"$ref": "#/components/schemas/ReportSelectionErrorResponse"},
                        ]
                    }
                }
            },
        },
    },
    response_model=ReportShareLinkOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_member_report_link(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: ReportShareCreate,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> ReportShareLinkOut:
    """Mint a temporary link a physician can open (no account) to view selected
    parts of this person's profile. Pick the sections; revoke anytime. Only with
    a current review receipt (POST …/report-preview) for exactly this scope."""
    from app.services.cost_admission import admit_report_work
    from app.services.private_egress import lock_source_egress_families
    from app.services.report_review import (
        request_format_preferences,
        require_review,
        resolve_report_scope,
        review_identity,
        review_now,
    )

    # The cheap mint-authority look precedes the family's report-work budget, so a stranger or a
    # viewer cannot spend it (and is refused as such); the locked recheck below decides.
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "reports",
            PolicyAction("mint", "report"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    if await is_tno_v3_family(session, family_id):
        # ADR-0061: a device-held family shares a sealed copy (…/report-links/prepare).
        raise sealed_mint_required()
    review_identity(current)  # an identity-less caller cannot hold a review: 409, no work
    format_preferences = request_format_preferences(
        current,
        request.headers.get("X-Display-Locale"),
        request.headers.get("X-Display-Timezone"),
    )
    # End the pre-check's read transaction first: it must not sit idle across the Redis await,
    # nor carry its snapshot into the locked recheck, which reads afresh.
    await session.rollback()
    await admit_report_work(redis, family_id)

    async def authorize() -> tuple[Any, ReviewedReport]:
        await lock_source_egress_families(session, family_id=family_id, sources=())
        await refresh_current_user(session, current)
        try:
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                "reports",
                PolicyAction("mint", "report"),
            )
        except HTTPException:
            await note_foreign_refusal(session, current.user_id, family_id)
            raise
        if req.hub_ref is not None:
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                "condition_hubs",
                PolicyAction("mint", "hub"),
            )
        # Pending erasure, hub/source privacy and section refusals precede the review, the
        # sharing proof and any password work; the review then reassembles under these locks.
        scope = await resolve_report_scope(
            session, current=current, family_id=family_id, member_id=member_id, request=req
        )
        member = await _get_member(session, family_id, member_id)
        reviewed = await require_review(
            session,
            current=current,
            family_id=family_id,
            member_id=member_id,
            scope=scope,
            review_token=req.review_token,
            format_preferences=format_preferences,
            now=review_now(),  # each pass, so the post-KDF recheck judges expiry afresh
        )
        return member, reviewed

    # Every check and the review, then for a protected link the admitted hash with no
    # domain lock held, then every check and the review AGAIN under fresh locks.
    (member, reviewed), password, password_hash = await preflight_then_prepare(
        session,
        family_id,
        protect=req.password_protect,
        authorize=authorize,
        prove=lambda: require_sharing_auth(request, current, session, redis, family_id),
    )
    try:
        link, raw_token = await create_report_link(
            session,
            family_id=family_id,
            member_id=member_id,
            sections=list(reviewed.scope.effective_sections),
            expires_in_days=reviewed.scope.expires_in_days,
            created_by_user_id=current.user.id,
            principal=current.principal,
            password_hash=password_hash,
            condition_ids=sorted(reviewed.scope.condition_ids, key=str),
            window_days=reviewed.scope.window_days,
            hub_ref=reviewed.scope.hub_ref,
            selection_policy_version=DOCTOR_SELECTION_POLICY,
            label=req.label,
            format_preferences=reviewed.format_preferences.model_dump(mode="json"),
        )
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None
    await commit_and_run_followups(session)
    await require_capability_release(session, link)
    out = _report_link_out(link, raw_token)
    out.password = password
    if req.recipient_email:
        from app.services.private_egress import capability_egress_guard

        guard = capability_egress_guard(
            kind="report",
            link_id=link.id,
            family_id=family_id,
            creator_id=current.user.id,
        )
        # The release preflight owns locks; end it before admission/spawning a fresh send.
        await session.commit()
        # Bounded: an awaited send held this response for as long as SMTP took, past
        # every client deadline, and the retry minted a second live link to the record. The
        # send carries on in the background; `emailed` stays true only if the relay took it.
        out.emailed = await send_link_email(
            to=req.recipient_email,
            subject=OUTWARD_SHARE_SUBJECT,
            intro=outward_share_intro(
                current.user.display_name, link.expires_at, password=bool(password)
            ),
            url=out.url or "",
            user_id=current.user_id,
            family_id=family_id,
            dedupe_id=str(link.id),
            password_protected=bool(password),
            wait_s=EMAIL_WAIT_S,
            egress_guard=guard,
            raise_on_policy_denial=True,
        )
    return out


@router.get("/members/{member_id}/report-links", response_model=list[ReportShareLinkOut])
async def list_member_report_links(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ReportShareLinkOut]:
    await resolve_member(session, family_id, member_id, allow_missing=True)
    links = await list_report_links(session, family_id, member_id)
    can_write, is_admin = await link_revoke_rights(session, family_id, current.user_id)
    return [
        _report_link_out(
            link,
            can_revoke=may_revoke_link(
                link.created_by_user_id, current.user_id, can_write=can_write, is_admin=is_admin
            ),
        )
        for link in links
    ]


@router.delete("/report-links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_member_report_link(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> None:
    link = await session.get(ProfileShareLink, link_id)
    if link is None or link.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "link not found")
    # Only the link's creator or an owner/admin may cut off its recipient.
    await require_link_revoker(session, family_id, current.user_id, link.created_by_user_id)
    if link.revoked_at is None:
        link.revoked_at = datetime.datetime.now(tz=datetime.UTC)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.report_link_revoke,
            family_id=family_id,
            resource=str(link.member_id),
            reason=str(link.id),
        )
        # A sealed copy goes with its link (ADR-0061).
        await retire_link_blobs(session, link, reason="revoke")
        await session.commit()


@router.patch("/members/{member_id}", response_model=FamilyMemberOut)
async def update_member(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: FamilyMemberUpdate,
    current: CurrentUser = Depends(require_locked_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> FamilyMemberOut:
    member = await _get_member(session, family_id, member_id)
    previous_age = (member.birth_date, member.birth_year)
    was_deceased = member.is_deceased
    data = req.model_dump(exclude_unset=True)
    # cause_of_death / _hereditary are write-only virtuals, not member columns — pull them
    # out before the setattr loop, then handle them on the deceased transition.
    cause = data.pop("cause_of_death", None)
    cause_hereditary = data.pop("cause_of_death_hereditary", True)
    if data.get("sleep_target_min") == 0:
        data["sleep_target_min"] = None  # 0 = back to the 8-hour default
    new_display_name = data.pop("display_name", None)
    for field, value in data.items():
        setattr(member, field, value)
    if new_display_name is not None:
        if await is_tno_v3_family(session, family_id):
            tc = await open_tno_grant_cipher(session, family_id)
            try:
                await persist_and_mask_member_name(session, tc, member, str(new_display_name))
            finally:
                tc.close()
        else:
            member.display_name = str(new_display_name)
    # Validate the MERGED dates (what the row will hold), and only when a date field was
    # sent: a legacy row with an impossible date stays renameable. A raise rolls back.
    if _LIFE_DATE_FIELDS & data.keys():
        errors = _life_date_errors(
            birth_year=member.birth_year,
            birth_date=member.birth_date,
            is_deceased=member.is_deceased,
            deceased_on=member.deceased_on,
            deceased_on_approximate=member.deceased_on_approximate,
            changed=set(data.keys()),
        )
        if errors:
            raise HTTPException(422, detail=errors)  # int literal: the constant was renamed
    from app.services.claim_grants import revoke_claim_grants_after_age_change

    await revoke_claim_grants_after_age_change(session, member, previous_age)
    # Marking someone deceased silences their standing self-log reminders (the
    # supplement-deactivate pattern) — no "BP reading due" nudges after death — and
    # captures an optional cause of death as a hereditary condition record.
    silenced = 0
    created_record = False
    if member.is_deceased and not was_deceased:
        silenced = await silence_member_reminders(session, family_id, member.id)
        created_record = await _maybe_record_cause_of_death(
            session,
            family_id=family_id,
            member=member,
            cause=cause,
            hereditary=cause_hereditary,
            current=current,
            dispatcher=dispatcher,
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.member_update,
        family_id=family_id,
        resource=str(member.id),
    )
    await commit_and_run_followups(session)
    await publish_change(redis, family_id, "members")
    await publish_change(redis, family_id, "tree")
    if created_record:
        await publish_change(redis, family_id, "records")
    if silenced:
        await publish_change(redis, family_id, "events")
        await publish_change(redis, family_id, "notifications")
    return _member_out(member, current.user.id)


@router.delete(
    "/members/{member_id}",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ErasureAcceptedOut,
    responses=AUTH_RESPONSES,
)
async def delete_member(
    request: Request,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: MemberDeleteRequest | None = None,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> ErasureAcceptedOut:
    """Erase a person (queued, replayed after any restore). Irreversible, so the caller
    re-authenticates like leave: password + enrolled factor in the JSON body."""
    req = req or MemberDeleteRequest()
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "family_erase",
        req.password,
        req.totp_code,
        family_id=family_id,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    # Family → credential, then recheck the role and the proof under those locks.
    await require_locked_family_access(family_id, current, session)
    await require_family_admin(family_id, current, session)
    current.user = await lock_credential_user(
        session, current.user_id, token_version=current.token_version
    )
    await recheck_owner_session(session, current, proof)
    link_epoch = auth_links.auth_credential_epoch(current.user)
    await recheck_reauth(session, current.user, proof)
    member = await _get_member(session, family_id, member_id)
    require_person_departure_authority(member, current.user_id)
    if member.is_self:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "cannot delete the unit owner's own person record"
        )
    # A person shared in from a connected account can't be deleted here — they live in
    # the other unit. Removing them means unlinking the two accounts on Connections.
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
            "This person is shared from a connected account. To remove them, unlink the "
            "accounts on the Connections page.",
        )
    try:
        erasure = await cut_person(
            session,
            family_id,
            member_id=member_id,
            stays="nothing",
            new_owner_user_id=None,
            via="owner",
            actor_id=str(current.user.id),
            detach=False,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "family member not found") from exc
    assert erasure is not None  # noqa: S101 — member-id requests always resolve a person
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.member_delete,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    await wake_erasure_safely(dispatcher)
    await publish_change(redis, family_id, "members")
    await publish_change(redis, family_id, "tree")
    return ErasureAcceptedOut(request_id=erasure.id)


# --- Profile photo ---------------------------------------------------------


async def _lock_member_for_photo(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    """The family-scoped lookup first (the IDOR guard), then the row re-read under a lock.

    A photo write must see the row as it is NOW: a scan job holds this lock while it decides
    on the previous photo, and SQLAlchemy writes only the columns that differ from what it
    loaded. Without the re-read, a replacement loaded while photo A was pending re-wrote
    `pending`/`has_photo` as unchanged, so A's verdict stood over B's bytes and B was never
    scanned. FOR NO KEY UPDATE, as in ``file_scan._load``: FK inserts keep working."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await _get_member(session, family_id, member_id)
    return (
        await session.execute(
            select(FamilyMember)
            .where(FamilyMember.id == member_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


@router.put(
    "/members/{member_id}/photo",
    response_model=FamilyMemberOut,
    responses=quota_responses("storage_limit_reached"),
)
async def upload_member_photo(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    file: UploadFile = File(...),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    scanner: MalwareScanner = Depends(get_scanner),
    redis=Depends(get_redis),
) -> FamilyMemberOut:
    await _get_member(session, family_id, member_id)
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(415, "photo must be a PNG, JPEG, WebP, or GIF image")
    # Cap the read at the photo limit so an oversized body is rejected without buffering it.
    data = await read_capped(file, MAX_PHOTO_BYTES)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "empty file")
    # Android/iOS send original bytes and MIME under "photo.jpg". Photos never retain
    # that filename; use the same server-owned name as set_member_photo for validation.
    content_type = classify_file(
        "photo." + content_type.removeprefix("image/"), content_type, data[:SIGNATURE_BYTES]
    ).content_type
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(415, "photo must be a PNG, JPEG, WebP, or GIF image")
    # Locked only once the body is read: a slow upload never holds the member row. The
    # family row comes before the person row (storage admission inside).
    await lock_family(session, family_id)
    member = await _lock_member_for_photo(session, family_id, member_id)
    await set_member_photo(
        session, member, content_type=content_type, data=data, principal=current.principal
    )
    # Photos are stored + served back like any upload (an image can be a malware polyglot,
    # and profile photos also flow into the portable archive's photos/): a pending photo goes
    # to the background scan, and is not served until it has a verdict.
    if member.photo_scan_status is ScanStatus.pending:
        await dispatcher.scan_file(session, "member_photo", member.id, scanner=scanner)
    await commit_and_purge(session)
    await publish_change(redis, family_id, "members")
    return _member_out(member, current.user.id)


@router.get("/members/{member_id}/photo")
async def get_member_photo(
    request: Request,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> Response:
    from app.services.file_safety import file_response_headers
    from app.services.file_snapshot import capture_servable_file, decrypt_file_snapshot

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await _get_member(session, family_id, member_id)
    snapshot = await capture_servable_file(
        session, family_id=family_id, file_id=member_id, kind="member_photo"
    )
    served = await decrypt_file_snapshot(session, snapshot, current.principal)
    if served.safety.preview_kind != "image":
        from app.services.file_safety import FILE_SECURITY_HEADERS

        raise HTTPException(404, "file unavailable", headers=FILE_SECURITY_HEADERS)
    headers = file_response_headers(member_id, served.safety, download=False)
    headers["etag"] = served.etag
    await commit_and_run_followups(session)
    not_modified = conditional_image_response(request, snapshot.updated_at, headers=headers)
    if not_modified is not None:
        return not_modified
    return Response(content=served.data, media_type=served.safety.content_type, headers=headers)


@router.delete("/members/{member_id}/photo", status_code=status.HTTP_204_NO_CONTENT)
async def delete_member_photo(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    member = await _lock_member_for_photo(session, family_id, member_id)
    # A blocked photo's tombstone has no photo left, but clearing it ends the 410.
    if not member.has_photo and member.photo_scan_status is not ScanStatus.blocked:
        return
    await clear_member_photo(session, member, current.principal)
    await commit_and_purge(session)
    await publish_change(redis, family_id, "members")


# --- Relationships ---------------------------------------------------------


async def _add_relationship(
    session: AsyncSession,
    family_id: uuid.UUID,
    req: RelationshipCreate,
    current: CurrentUser,
) -> MemberRelationship:
    """Validate and persist one relationship (plus its implied shared-parent edges) in the
    caller's transaction — no commit, no publish. Shared by POST /relationships and the
    atomic person + relationship create in POST /members."""
    if req.from_member_id == req.to_member_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "a member cannot relate to itself")
    # Both endpoints must be people in this unit (the PATH family — one 404 for a foreign
    # or a nonexistent id, so this is never an existence oracle).
    await _get_member(session, family_id, req.from_member_id)
    await _get_member(session, family_id, req.to_member_id)
    # Serialise edge writes per unit so two concurrent requests (A->B and B->A) can't both
    # pass the duplicate/cycle checks below (Postgres; a no-op on SQLite).
    await lock_family(session, family_id)
    existing = list(
        (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == family_id)
            )
        ).scalars()
    )

    # Treat symmetric edges (sibling/partner) as direction-insensitive for
    # duplicate detection so A-B and B-A don't both get stored.
    pair = {req.from_member_id, req.to_member_id}
    for other in existing:
        if other.relation_type != req.relation_type:
            continue
        same = (other.from_member_id, other.to_member_id) == (req.from_member_id, req.to_member_id)
        symmetric_dup = (
            req.relation_type.is_symmetric
            and {
                other.from_member_id,
                other.to_member_id,
            }
            == pair
        )
        if same or symmetric_dup:
            raise HTTPException(status.HTTP_409_CONFLICT, "relationship already exists")

    # Only siblings can be half-/step-; ignore the flag for parent/partner.
    half = req.half and req.relation_type == RelationType.sibling
    # Adoptive/step applies to genetic edge types (parent/sibling); a partner is
    # already non-genetic, so keep it biological=True there to avoid confusion.
    biological = req.biological or not req.relation_type.is_genetic

    # Maintain shared parentage so full siblings sit under the same parents (and a
    # parent added later reaches existing siblings). Gated by link_shared_parents
    # so half-/step-siblings can opt out; the extra edges stay removable. Computed
    # BEFORE anything is stored so the cycle check below covers them too: a sibling edge
    # can close an ancestry loop through the parent edge it implies.
    implied: list[tuple[uuid.UUID, uuid.UUID]] = []
    if req.link_shared_parents and req.relation_type in (
        RelationType.sibling,
        RelationType.parent,
    ):
        implied = shared_parent_edges(
            existing,
            new_from=req.from_member_id,
            new_to=req.to_member_id,
            relation_type=req.relation_type,
            new_is_half=half,
            new_is_biological=biological,
        )
    explicit = (
        [(req.from_member_id, req.to_member_id)] if req.relation_type == RelationType.parent else []
    )
    # Per unit only: checking across connected units would reveal another family's edges.
    if creates_ancestry_cycle(existing, explicit + implied):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "That would make someone their own ancestor — check which person is the parent "
            "and which is the child.",
        )

    rel = MemberRelationship(
        family_id=family_id,
        from_member_id=req.from_member_id,
        to_member_id=req.to_member_id,
        relation_type=req.relation_type,
        note=req.note,
        half=half,
        biological=biological,
    )
    session.add(rel)
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.relationship_create,
        family_id=family_id,
        resource=str(rel.id),
        reason=req.relation_type.value,
    )
    for parent_id, child_id in implied:
        extra = MemberRelationship(
            family_id=family_id,
            from_member_id=parent_id,
            to_member_id=child_id,
            relation_type=RelationType.parent,
        )
        session.add(extra)
        await session.flush()
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.relationship_create,
            family_id=family_id,
            resource=str(extra.id),
            reason="auto:shared_parent",
        )
    return rel


@router.post(
    "/relationships",
    response_description="Original create result or previously committed acknowledgement",
    response_model=RelationshipOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_relationship(
    family_id: uuid.UUID,
    req: RelationshipCreate,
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
) -> MemberRelationship:
    # A form's retry after a lost response answers with the edge the first attempt
    # created, where it would otherwise meet the duplicate check: "relationship already
    # exists" for a save that worked. A 404/409 from the create rolls the reservation back
    # with everything else, so the key is not spent.
    # The receipt INSERT takes a user FK lock. Take the family lock first.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("relationship", family_id),
        resource=MemberRelationship,
    )
    if isinstance(reservation, Replayed):
        replayed = await session.get(MemberRelationship, reservation.resource_id)
        if replayed is None or replayed.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "relationship not found")
        return replayed
    rel = await _add_relationship(session, family_id, req, current)
    if reservation is not None:
        reservation.resource_id = rel.id
    await session.commit()
    await publish_change(redis, family_id, "tree")
    await publish_change(redis, family_id, "relationships")
    return rel


@router.get("/relationships", response_model=list[RelationshipOut])
async def list_relationships(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[MemberRelationship]:
    rows = await session.execute(
        select(MemberRelationship).where(MemberRelationship.family_id == family_id)
    )
    return list(rows.scalars())


@router.delete("/relationships/{relationship_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_relationship(
    family_id: uuid.UUID,
    relationship_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    rel = await session.get(MemberRelationship, relationship_id)
    if rel is None or rel.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "relationship not found")
    await session.delete(rel)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.relationship_delete,
        family_id=family_id,
        resource=str(relationship_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "tree")
    await publish_change(redis, family_id, "relationships")


# --- Tree ------------------------------------------------------------------


@router.get("/tree", response_model=TreeResponse)
async def get_tree(
    family_id: uuid.UUID,
    root_member_id: uuid.UUID | None = Query(
        default=None, description="Perspective root; defaults to the caller's 'self' member."
    ),
    max_degree: int = Query(default=DEFAULT_MAX_DEGREE, ge=1, le=10),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> TreeResponse:
    """The unit's own biological tree with degree-of-relatedness from a root
    person. For the multi-family tree spanning connected units, use
    ``/tree/connected``.
    """
    members = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )
    if members:
        await hydrate_member_display_names(session, family_id, members)
    if root_member_id is None:
        mine = [m for m in members if m.user_id == current.user.id]
        root = next((m for m in mine if m.is_self), None) or (mine[0] if mine else None)
        if root is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "no person record for caller in this unit; pass root_member_id explicitly",
            )
        root_member_id = root.id
    elif not any(m.id == root_member_id for m in members):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "root member not in this unit")
    else:
        await _get_member(session, family_id, root_member_id)

    relationships = list(
        (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == family_id)
            )
        ).scalars()
    )
    graph = compute_tree(relationships, root_member_id, max_degree=max_degree)
    # Kinship label relative to the root (e.g. "Father", "Father-in-law"), derived
    # from the edges + sex so it's correct regardless of the static relationship_label.
    kinds = classify_relations(relationships, root_member_id)

    nodes = [
        TreeNode(
            id=m.id,
            display_name=m.display_name,
            relationship_label=m.relationship_label,
            sex=m.sex,
            birth_year=m.birth_year,
            is_deceased=m.is_deceased,
            # "you" in the tree = the CALLER's own node (by login), not the family root.
            is_self=m.user_id == current.user.id,
            user_id=m.user_id,
            has_photo=m.has_photo,
            photo_scan_status=m.photo_scan_status,
            degree=graph.degrees.get(m.id),
            generation=graph.generations.get(m.id),
            relation=relation_label(kinds.get(m.id), m.sex.value if m.sex else None),
        )
        for m in members
    ]
    edges = [TreeEdge(from_member_id=a, to_member_id=b, relation_type=t) for a, b, t in graph.edges]
    return TreeResponse(root_member_id=root_member_id, nodes=nodes, edges=edges)


@dataclass
class _Merged:
    display_name: str
    sex: object | None
    birth_year: int | None
    is_deceased: bool


def _merge_demographics(reps: list[FamilyMember], root_family_id: uuid.UUID) -> _Merged:
    """Combine a logical person's per-unit rows into one view WITHOUT mutating the
    ORM objects (mutating them would persist cross-unit data into a unit's rows).
    Identity/name prefers the viewer's own unit; missing demographics are borrowed
    from any unit that has them."""
    primary = next((m for m in reps if m.family_id == root_family_id), reps[0])
    return _Merged(
        display_name=primary.display_name,
        sex=primary.sex or next((m.sex for m in reps if m.sex is not None), None),
        birth_year=primary.birth_year
        or next((m.birth_year for m in reps if m.birth_year is not None), None),
        is_deceased=any(m.is_deceased for m in reps),
    )


@router.get("/tree/connected", response_model=ConnectedTreeResponse)
async def get_connected_tree(
    family_id: uuid.UUID,
    root_member_id: uuid.UUID | None = Query(default=None),
    max_degree: int = Query(default=DEFAULT_MAX_DEGREE, ge=1, le=10),
    max_units: int = Query(default=DEFAULT_MAX_UNITS, ge=1, le=200),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> ConnectedTreeResponse:
    """The multi-family tree: this unit merged with the units reachable via confirmed
    member links over accepted connections (at most ``max_units``, nearest first;
    ``truncated`` says when more were reachable). People linked across units collapse into
    one node. Shown: everyone in this unit and in units it is itself linked with, plus blood
    relatives from farther units — whose units are never named and whose family ids
    never appear, so such a person's ``representations`` is empty."""
    if root_member_id is None:
        mine = list(
            (
                await session.execute(
                    select(FamilyMember).where(
                        FamilyMember.family_id == family_id,
                        FamilyMember.user_id == current.user.id,
                    )
                )
            ).scalars()
        )
        root = next((m for m in mine if m.is_self), None) or (mine[0] if mine else None)
        if root is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "no person record for caller; pass root_member_id"
            )
        root_member_id = root.id
    else:
        await _get_member(session, family_id, root_member_id)

    tree = await assemble_connected_tree(
        session, family_id, root_member_id, max_degree=max_degree, max_units=max_units
    )

    visible = visible_logical_ids(tree)
    grouped = group_representations(tree)
    by_unit: dict[uuid.UUID, list[FamilyMember]] = {}
    for logical_id, reps in grouped.items():
        if logical_id not in visible:
            continue
        for m in reps:
            by_unit.setdefault(m.family_id, []).append(m)
    if family_id in by_unit:
        await hydrate_member_display_names(session, family_id, by_unit[family_id])
    for fid, unit_members in by_unit.items():
        if fid == family_id:
            continue
        with contextlib.suppress(HTTPException):
            await hydrate_member_display_names(session, fid, unit_members)
    nodes: list[ConnectedTreeNode] = []
    for logical_id, reps in grouped.items():
        if logical_id not in visible:
            continue
        rep = _merge_demographics(reps, family_id)
        nodes.append(
            ConnectedTreeNode(
                logical_id=logical_id,
                display_name=rep.display_name,
                sex=rep.sex,
                birth_year=rep.birth_year,
                is_deceased=rep.is_deceased,
                degree=tree.degrees.get(logical_id),
                generation=tree.generations.get(logical_id),
                relation=relation_label(
                    tree.relations.get(logical_id), rep.sex.value if rep.sex else None
                ),
                representations=[
                    TreeRepresentation(
                        family_id=m.family_id,
                        member_id=m.id,
                        is_self=m.user_id == current.user.id,
                        has_photo=m.has_photo,
                    )
                    for m in reps
                    # Farther households remain unnamed: their family ids are never sent.
                    if m.family_id in tree.direct_units
                ],
            )
        )
    return ConnectedTreeResponse(
        root_logical_id=tree.root_logical_id,
        units=[
            ConnectedUnitRef(family_id=fid, name=name)
            for fid, name in tree.units.items()
            if fid in tree.direct_units
        ],
        nodes=nodes,
        edges=[
            ConnectedTreeEdge(from_logical_id=a, to_logical_id=b, relation_type=t)
            for a, b, t in tree.edges
            if a in visible and b in visible
        ],
        truncated=tree.truncated,
    )
