"""Generational move-out: a grown/claimed member leaves with their own data.

A claimed person who has their own login (a co-member of a family — e.g. a teen
who grew up) can *move out*: we build a per-member portable archive of just their
slice, stand up a fresh personal family for their login, import the slice there
(re-encrypted under the new family's key), and detach their login from the old
family. Their person stays in the old family as a **managed** record (``user_id``
cleared) so the family's history is retained. Optionally we propose a pending
connection and person link; the other family
must independently accept and confirm before future sharing.

The same machinery serves **graduation** (``target_user=``): a *managed* person — one who
never had a login here — is invited to set up their own account, and accepting that invite
moves them out into it. Only the login bookkeeping differs (there is no membership here to
guard or detach); the archive → new family → import → bridge path is identical.

This service copies and detaches only. The caller queues any old-family retention
purge through the erasure engine in the same transaction; the purge is asynchronous.

Correctness over completeness: the whole handoff runs in ONE transaction (the
caller commits) so a failure can never leave the user in two families, and the
old-family detach happens **last**, after the new family is fully built.

Note: ``DM_ARCHIVE_IMPORT_ENABLED`` does NOT gate move-out. That flag guards the HTTP
archive-import endpoints in ``app/api/data.py``; move-out calls
:func:`import_portable_archive` directly on an archive the server just built for this
one member, so it keeps working with the gate at its default-off.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import exists, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import SessionTransaction

from app.audit.log import (
    AUDIT_FORMAT_VERSION,
    MAX_AUDIT_EVIDENCE_IDS,
    AuditDetails,
    AuditEvidenceOverflowError,
    audit_entry_fields,
    sanitize_audit_fields,
)
from app.db import RestoreGuardedSession, side_session
from app.export.portable import (
    ARCHIVE_TABLES,
    PreparedPortableImport,
    UnreadableDayError,
    apply_portable_import,
    build_portable_archive,
    prepare_portable_import,
)
from app.export.revision import source_revision as _source_revision
from app.models.audit import AuditLog
from app.models.family import FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.integration import ConnectorDeletion
from app.models.schedule import CalendarEvent
from app.models.user import User
from app.security.boundary import (
    RecoveryKdf,
    fold_pending_batches_for_read,
    recovery_preparation_engine,
)
from app.security.grant_context import with_vault_bundle
from app.security.locks import _HELD, acquire_family_crypto_lock, acquire_family_crypto_locks
from app.security.principal import Principal
from app.security.recovery import PreparedRecoveryWrap, prepare_recovery_wrap
from app.security.rotation import PRIVATE_HEADERS, build_tno_family_key, encrypted_models
from app.security.vault_grant import VaultKeyBundle
from app.services.archive_import import InvalidPeriodArchive
from app.services.cost_admission import family_kdf_engine
from app.services.erasure.guard import pending_login_erasure
from app.services.feature_flags import PolicyActor
from app.services.journal import (
    PERSON_RESERVED,
    has_journal,
    journal_claim_blocked,
    release_unused_journal,
)
from app.services.malware import get_scanner
from app.services.ratelimit import auth_work_slot
from app.services.units import (
    ACCESS_RANK_DENIED,
    UnitCreationPurpose,
    can_manage_membership,
    create_unit,
    detach_login,
    has_surviving_owner,
    remove_connectors,
)

if TYPE_CHECKING:
    from app.tasks import TaskDispatcher

# The per-member transport must carry the person's WHOLE record, their journal included,
# whoever starts the move — an owner/admin's own principal may not read another adult's
# private journal, so building under it left the diary behind (full_copy) or purged it with
# the old copy (placeholder modes). "moveout" is one of the worker principals the journal
# rules let read every journal (journal._UNFILTERED_TRANSPORTS). It is used ONLY to build the
# one-person archive consumed by the import below in the same transaction — the archive is
# never returned to a caller (its import counts are). The build's own audit rows (the key
# unwrap and data_export that cover the journal decrypts) name worker:moveout, NOT the person
# who ran the move (tracked as an issue). The human actor is attributed through the import
# (run under the caller's principal) and the member_moveout / connection_* / link_confirm /
# membership_revoke rows written below.
_TRANSPORT_PRINCIPAL = Principal.worker("moveout")
logger = logging.getLogger("dossiermd.moveout")


class MoveOutError(Exception):
    """Move-out cannot proceed. Carries the HTTP status the endpoint should raise."""

    def __init__(self, status_code: int, detail: str | dict[str, str]) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def scope_graduation_bundle(bundle: VaultKeyBundle) -> VaultKeyBundle:
    """Return a standard-only ``VaultKeyBundle`` for teen graduation handoff.

    NEVER includes the parent family's ``dk_private`` or ``priv_vault_private_seed``:
    a graduation invite only transfers the graduating member's standard records and must
    never expose the parent family's Tier-2 private slot keys. Nor ``priv_vault_seed``: it
    also opens what other families sealed to the parent family. The caller adds a seed
    of the link's own (``mint_graduation_key``), which opens only this person's entries stored
    without keys from then on.
    """
    return VaultKeyBundle(
        family_id=bundle.family_id,
        key_epoch=bundle.key_epoch,
        dk_standard=bytearray(bundle.dk_standard),
        dk_private=None,
        priv_vault_seed=None,
        priv_vault_private_seed=None,
    )


# What the inviter calls each kind of item that can be private. A row of another table (a dose, a
# stock change) is private only because one of these is.
_PRIVATE_KIND_LABELS = {
    "medical_records": "health records",
    "documents": "documents",
    "lab_panels": "lab results",
    "supplements": "medications and supplements",
    "calendar_events": "appointments and reminders",
    "treatment_cycles": "treatment cycles",
    "cycle_logs": "cycle days",
    "pregnancies": "pregnancies",
    "pregnancy_logs": "pregnancies",
    "genetic_variants": "genetic variants",
    "hubs": "hubs",
}
# An appointment that is private in its own right, not through the item it belongs to.
_OWN_PRIVATE_EVENTS = "own_private_events"
# What no Keep private switch makes public again: a journal always is private, a document stays so,
# a hub keeps what it took from its condition, and genetics has another switch with another meaning.
_NO_SWITCH = {"journal_entries", "documents", "hubs", "genetic_variants", _OWN_PRIVATE_EVENTS}


async def private_item_kinds(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> set[str]:
    """The archive tables where this person has something private, which a graduation link
    never carries. Reads the slot in each ciphertext's header, so it needs no key and also sees
    what the inviting device can't open."""
    checks = [
        select(literal(_OWN_PRIVATE_EVENTS)).where(
            exists().where(
                CalendarEvent.family_id == family_id,
                CalendarEvent.member_id == member_id,
                CalendarEvent.exclude_from_processing,
                CalendarEvent.treatment_cycle_id.is_(None),
            )
        )
    ]
    for spec in encrypted_models():
        table = spec.model.__tablename__  # type: ignore[attr-defined]
        if table not in ARCHIVE_TABLES or not hasattr(spec.model, "member_id"):
            continue
        checks.append(
            select(literal(table)).where(
                exists().where(
                    spec.model.family_id == family_id,  # type: ignore[attr-defined]
                    spec.model.member_id == member_id,
                    or_(
                        *(
                            func.substr(getattr(spec.model, f.attr), 1, 2).in_(PRIVATE_HEADERS)
                            for f in spec.fields
                        ),
                        # An item with nothing written in it is private all the same.
                        *(
                            getattr(spec.model, flag)
                            for flag in ("exclude_from_processing", "inherited_private")
                            if hasattr(spec.model, flag)
                        ),
                    ),
                )
            )
        )
    return set(await session.scalars(union_all(*checks)))


def graduation_private_refusal(tables: set[str]) -> dict[str, str]:
    """Why no graduation link can be made, and what the inviter can do about it."""
    found = list(
        dict.fromkeys(label for table, label in _PRIVATE_KIND_LABELS.items() if table in tables)
    )
    reasons = []
    if "journal_entries" in tables:
        reasons.append("This person has journal entries, which are always private.")
    if found or not reasons:
        named = f" ({', '.join(found)})" if found else ""
        reasons.append(f"Some of this person's record is kept private{named}.")
    # Advice that would still end in a refusal is worse than none.
    fix = (
        "Turn off Keep private on those items and try again, or give"
        if tables & (_PRIVATE_KIND_LABELS.keys() - {"calendar_events"}) and not tables & _NO_SWITCH
        else "Give"
    )
    return {
        "code": "graduation_private_items",
        "message": (
            f"{' '.join(reasons)} A handover link can't move private items, so no link was made. "
            f"{fix} this person a login in your family: they can then leave with everything."
        ),
    }


@dataclass
class MoveOutOutcome:
    new_family_id: uuid.UUID
    recovery_phrase: str
    connection_id: uuid.UUID | None
    imported_counts: dict[str, int]
    purged_counts: dict[str, int] = field(default_factory=dict)


@dataclass
class PreparedMoveOut:
    archive: PreparedPortableImport
    wrapping: PreparedRecoveryWrap
    source_revision: bytes
    scans: list[tuple[str, uuid.UUID]] = field(default_factory=list)
    source_transaction: SessionTransaction | None = None


async def validate_move_out_source(
    session: AsyncSession, family_id: uuid.UUID, prepared: PreparedMoveOut
) -> None:
    """Fence the staged source after authorization and before departure mutations."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if await _source_revision(session, family_id) != prepared.source_revision:
        raise MoveOutError(409, "This person's history changed. Please try again.")
    prepared.source_transaction = (
        session.sync_session.get_nested_transaction() or session.sync_session.get_transaction()
    )


async def dispatch_move_out_scans(
    session: AsyncSession, prepared: PreparedMoveOut, dispatcher: TaskDispatcher
) -> None:
    """Run/enqueue quarantined-file scans after the departure commits, without its lock."""
    async with AsyncSession(
        bind=session.bind,
        expire_on_commit=False,
        sync_session_class=RestoreGuardedSession,
    ) as scanning:
        for kind, file_id in prepared.scans:
            try:
                await dispatcher.scan_file(scanning, kind, file_id, scanner=get_scanner())
                from app.tasks import commit_and_run_followups

                await commit_and_run_followups(scanning)
            except Exception as exc:  # noqa: BLE001 — pending-file sweep recovers missed scans
                await scanning.rollback()
                logger.warning(
                    "move-out scan dispatch failed (%s); sweep will retry", type(exc).__name__
                )


@asynccontextmanager
async def prepare_move_out(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    lock_families: Callable[[uuid.UUID], Awaitable[None]] | None,
    recovery_kdf: RecoveryKdf | None = None,
    allow_pending_person: bool = False,
) -> AsyncIterator[PreparedMoveOut]:
    """Prepare the copy and destination KDF before the final atomic departure."""
    from app.services.inbound_mail.retention import _user_family_ids, lock_user_inbound_families

    spool = None
    archive = None
    wrapping = None
    try:
        async with auth_work_slot(
            "family_leave",
            family_id=family_id if family_kdf_engine(session) else None,
            family_engine=family_kdf_engine(session),
        ):
            async with side_session(session) as staging:
                await acquire_family_crypto_lock(staging, family_id, blocking=True)
                # The copy's keyed read folds pending one-way batches: before the fence, and as
                # the person asking, since only a login may fold.
                await fold_pending_batches_for_read(
                    staging, family_id, principal, reason="move-out staging"
                )
                source_revision = await _source_revision(staging, family_id)
                member = await staging.get(FamilyMember, member_id)
                moving_user_id = member.user_id if member is not None else None
                await staging.commit()
                destination = uuid.uuid4()
                wrapping = await prepare_recovery_wrap(
                    destination,
                    family_engine=recovery_preparation_engine(session),
                    kdf=recovery_kdf,
                )
                try:
                    spool, _filename = await build_portable_archive(
                        staging,
                        family_id,
                        _TRANSPORT_PRINCIPAL,
                        member_ids={member_id},
                        include_pending=True,
                        export_actor=PolicyActor(
                            None,
                            export_mode="transport",
                            member_ids=frozenset({member_id}),
                            allow_pending_person=allow_pending_person,
                        ),
                    )
                except UnreadableDayError as exc:
                    # Not which day or person: whoever runs the move may not read their journal.
                    raise MoveOutError(
                        409,
                        {
                            "code": "unreadable_day",
                            "message": "A journal or cycle entry of this person is damaged and "
                            "can't be moved. Replace or delete that entry, then try again."
                            if exc.reason == "damaged"
                            else "A journal or cycle entry of this person can't be opened, because "
                            "its key is missing. This person can't be moved while it is here.",
                        },
                    ) from None
                await staging.commit()
            try:
                archive = await prepare_portable_import(spool, get_scanner(), family_id=family_id)
            except InvalidPeriodArchive as exc:
                raise MoveOutError(
                    409,
                    "We couldn't copy this person's regimen history. Try again, or contact support "
                    "if it keeps happening.",
                ) from exc
            except ValueError as exc:
                # Preserve the admission refusal when the canonical importer checks
                # expanded sizes before reading JSON, photos or other archive entries.
                if str(exc) != "archive is too large when decompressed":
                    raise
                raise MoveOutError(
                    413,
                    {
                        "code": "payload_too_large",
                        "message": "This person's archive is too large when decompressed.",
                    },
                ) from None
        families = {family_id, destination}
        if _is_uuid(principal.actor_id) and uuid.UUID(principal.actor_id) != moving_user_id:
            families.update(await _user_family_ids(session, uuid.UUID(principal.actor_id)))
        await session.rollback()
        if lock_families is None:
            yield PreparedMoveOut(archive, wrapping, source_revision)
            return
        if moving_user_id is None:
            await acquire_family_crypto_locks(session, families)
        else:
            # The retry owner must acquire the destination too: a restarted family
            # discovery must never add a lower-sorted lock after our manual set.
            try:
                await lock_user_inbound_families(
                    session, moving_user_id, additional_family_ids=families
                )
            except LookupError as exc:
                # Preserve the adapter's missing-login/authentication refusal.
                await lock_families(destination)
                raise MoveOutError(409, "Your family access changed. Please try again.") from exc
        await lock_families(destination)
        if not families <= set(session.info.get(_HELD, {})):
            raise MoveOutError(409, "Your family access changed. Please try again.")
        yield PreparedMoveOut(archive, wrapping, source_revision)
    finally:
        if wrapping is not None:
            wrapping.close()
        if archive is not None:
            archive.close()
        if spool is not None:
            spool.close()


def _copy_audit_row(row: AuditLog) -> AuditLog:
    evidence = row.evidence_ids if row.evidence_ids is not None else []
    if type(evidence) is not list:
        raise ValueError("Invalid audit evidence IDs.")
    related = []
    # An oversized legacy set is dropped whole, never truncated or scanned.
    for value in evidence if len(evidence) <= MAX_AUDIT_EVIDENCE_IDS else []:
        if type(value) is not str or len(value) != 36:
            raise ValueError("Invalid audit evidence IDs.")
        try:
            parsed = uuid.UUID(value)
        except ValueError:
            raise ValueError("Invalid audit evidence IDs.") from None
        if str(parsed) != value.lower():
            raise ValueError("Invalid audit evidence IDs.")
        related.append(parsed)
    if len(evidence) > MAX_AUDIT_EVIDENCE_IDS:
        fields = audit_entry_fields(row)
    else:
        try:
            fields = sanitize_audit_fields(
                row.action,
                row.resource,
                row.reason,
                legacy=row.format_version != AUDIT_FORMAT_VERSION,
                details=AuditDetails(related_ids=tuple(related)),
            )
        except AuditEvidenceOverflowError:
            fields = audit_entry_fields(row)
    values = {column.key: getattr(row, column.key) for column in AuditLog.__table__.columns}
    values.update(
        resource=fields.resource,
        reason=fields.reason,
        evidence_ids=list(fields.evidence_ids),
        format_version=fields.format_version,
    )
    return AuditLog(**values)


async def move_out_member(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    actor_id: str,
    dispatcher: TaskDispatcher,
    create_connection: bool = True,
    bridge_proposer_user_id: uuid.UUID | None = None,
    retention: str = "full_copy",
    target_user: User | None = None,
    prepared: PreparedMoveOut,
    allow_pending_person: bool = False,
    allow_ownerless: bool = False,
) -> MoveOutOutcome:
    """Move ``member_id`` out of ``family_id`` into a fresh personal family for their
    login. Does NOT commit — the caller owns the transaction so the whole handoff is
    atomic.

    Call with ``retention="full_copy"``; recorded data is retained, live connectors
    are removed. The caller queues any retention purge asynchronously through
    ``cut_person`` after this copy succeeds.

    ``target_user`` is the **graduation** path (``/auth/opaque/invitations/finish``): a
    MANAGED person — one who never had a login here — moves out to a brand-new account.
    The person's slice moves exactly as above, but there is no membership in this family
    to guard or detach, so the login-member requirement, the last-owner guard and the
    detach step are all skipped."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    member = await session.get(FamilyMember, member_id, populate_existing=True)
    if (
        member is None
        or member.family_id != family_id
        or (member.erasure_requested_at is not None and not allow_pending_person)
    ):
        raise MoveOutError(404, "person not found in this family")

    moving_membership: Membership | None = None
    if target_user is not None:
        user = target_user
    else:
        if member.user_id is None:
            raise MoveOutError(422, "member has no login to move out to")
        moving_user_id = member.user_id
        existing_user = await session.get(User, moving_user_id, populate_existing=True)
        if (
            existing_user is None
            or not existing_user.is_active
            or await session.scalar(select(pending_login_erasure(moving_user_id)))
        ):
            raise MoveOutError(422, "member has no login to move out to")
        user = existing_user

        # Ordinary move-out keeps an owner (mirrors remove_membership). Validated
        # self-service leave permits an ownerless family when no successor is selectable.
        memberships = list(
            (
                await session.execute(
                    select(Membership)
                    .where(Membership.family_id == family_id)
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        )
        moving_membership = next((m for m in memberships if m.user_id == moving_user_id), None)
        if actor_id != str(moving_user_id) and moving_membership is not None:
            actor = next((m for m in memberships if str(m.user_id) == actor_id), None)
            if not can_manage_membership(actor.role if actor else None, moving_membership.role):
                raise MoveOutError(403, ACCESS_RANK_DENIED)
        if (
            moving_membership is not None
            and moving_membership.role == Role.owner
            and not allow_ownerless
            and not await has_surviving_owner(session, family_id, moving_user_id)
        ):
            raise MoveOutError(
                409, "the family must keep at least one owner — transfer ownership first"
            )

    # A journal another login wrote (that login since removed) never goes to a different
    # account: graduating or moving the person to someone else would hand them the diary. The
    # 409 names nobody, and the caller's transaction then creates nothing.
    if await journal_claim_blocked(session, member, user.id):
        raise MoveOutError(409, PERSON_RESERVED)

    from app.security.tno_metadata import hydrate_member_display_names
    from app.services.claim_grants import revoke_person_claim_grants

    await revoke_person_claim_grants(session, family_id=family_id, member_id=member_id)
    if member.display_name_ciphertext:
        await hydrate_member_display_names(session, family_id, [member])
    display_name = member.display_name

    source_transaction = (
        session.sync_session.get_nested_transaction() or session.sync_session.get_transaction()
    )
    if prepared.source_transaction is not source_transaction:
        await validate_move_out_source(session, family_id, prepared)

    # The archive and the keys were prepared before the final family lock. With an external file
    # store the import still writes the person's files under it, several at a time.
    # The destination remains private until this same transaction commits.
    if not user.pub_user_kem:
        raise MoveOutError(422, "zero-knowledge vault keys are required to create a unit")
    tno_fk, tno_member_key, dest_bundle = await build_tno_family_key(
        prepared.wrapping, owner_user_id=user.id, owner_pub_kem=bytes(user.pub_user_kem)
    )
    try:
        new_family, recovery_phrase = await create_unit(
            session,
            owner=user,
            # Family.name is stored in clear: the login's own name (already plaintext), never
            # the person's, which a device-held family keeps only as ciphertext.
            name=user.display_name,
            is_personal=True,
            self_member_name=None,
            prepared_key=tno_fk,
            prepared=prepared.wrapping,
            # The authorized departure's destination (the caller validated the move-out under
            # the final locks); the person arrives by relocation.
            purpose=UnitCreationPurpose.move_out,
        )
        session.add(tno_member_key)
        await session.flush()
        try:
            # Relocation of the departing person's own record: seats and storage are
            # admitted on the destination, the daily new-person allowance is never spent.
            with with_vault_bundle(dest_bundle):
                imported = await apply_portable_import(
                    session,
                    new_family.id,
                    prepared.archive,
                    principal,
                    dispatcher=dispatcher,
                    deferred_scans=prepared.scans,
                    relocation=True,
                )
        except InvalidPeriodArchive as exc:
            raise MoveOutError(
                409,
                "We couldn't copy this person's regimen history. Try again, or contact support "
                "if it keeps happening.",
            ) from exc
    finally:
        dest_bundle.zeroize()
    imported_counts = imported.counts
    if target_user is None and actor_id != str(user.id):
        key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == new_family.id))
        assert key is not None  # noqa: S101 - create_unit just provisioned this key
        key.recovery_phrase_disclosed = True
        key.recovery_holder_user_id = None

    # A single-member archive imports exactly one FamilyMember; promote it to the
    # moving user's own "self" so their profile + history root there.
    new_self = (
        (await session.execute(select(FamilyMember).where(FamilyMember.family_id == new_family.id)))
        .scalars()
        .first()
    )
    if new_self is None:
        # Should never happen (the member is always exported), but never silently lose data.
        raise MoveOutError(500, "move-out failed to import the member's profile")
    new_self.user_id = user.id  # the model hook stamps them as the new copy's journal author
    new_self.is_self = True
    if new_self.display_name_ciphertext:
        from sqlalchemy.orm.attributes import set_committed_value

        set_committed_value(new_self, "display_name", display_name)
    else:
        new_self.display_name = display_name

    # The archive leaves these out: reconnecting in the new family must not bring back what the
    # person deleted here.
    for deleted in await session.scalars(
        select(ConnectorDeletion).where(
            ConnectorDeletion.family_id == family_id, ConnectorDeletion.member_id == member_id
        )
    ):
        session.add(
            ConnectorDeletion(
                family_id=new_family.id,
                member_id=new_self.id,
                provider=deleted.provider,
                item_key=deleted.item_key,
            )
        )

    # The journal has travelled, so the copy left behind becomes the departing person's too:
    # sealed, nobody in the old family can open it (a caregiver-kept
    # diary included). A login member's author is already stamped; with no entries there is
    # nothing to seal, and release_unused_journal below leaves the old copy to the caregivers.
    if member.journal_author_user_id is None and await has_journal(session, member.id):
        member.journal_author_user_id = user.id

    # A self departure proposes from its new family; graduation's inviter proposes
    # from the old one. Inbox proof never countersigns either absent side.
    connection_id: uuid.UUID | None = None
    if create_connection:
        from fastapi import HTTPException

        from app.services.connection_authority import request_bridge

        if bridge_proposer_user_id is None:
            raise MoveOutError(409, "Connection request unavailable. Please try again.")
        self_move = target_user is None
        if self_move and bridge_proposer_user_id != user.id:
            raise MoveOutError(409, "Connection request unavailable. Please try again.")
        try:
            conn, _link = await request_bridge(
                session,
                requester_family_id=new_family.id if self_move else family_id,
                addressee_family_id=family_id if self_move else new_family.id,
                proposer_user_id=bridge_proposer_user_id,
                proposer_member_id=new_self.id if self_move else member_id,
                suggested_member_id=member_id if self_move else new_self.id,
                proposer_member_name=display_name,
            )
        except HTTPException as exc:
            raise MoveOutError(409, "Connection request unavailable. Please try again.") from exc
        connection_id = conn.id

    # Retention controls recorded history, never an old-family live connector.
    # Portable import does not carry credentials; the new family reconnects.
    await remove_connectors(session, family_id, [member_id])
    # (iv) LAST — detach the login from the OLD family, so a failure above can never
    # leave the user in two families. Their person(s) become managed (history retained);
    # their membership is removed. Nothing to detach on the graduation path — the person
    # never had a login here, and the new account was born in the new family.
    if target_user is None:
        # The shared path releases every empty journal and revokes membership
        # through the erasure sweep. Keep the transferred journal's stricter sealing
        # above before clearing its login.
        await detach_login(
            session,
            family_id,
            moving_user_id,
            actor_id=actor_id,
            reason="moveout",
        )

    # Both paths, after the detach: an old copy with no journal
    # entries goes back to the caregivers
    # — sealing an empty journal protects nothing and would stop them ever keeping one. (The
    # login path's detach loop already did this for `member`; the graduation path has no loop.)
    await release_unused_journal(session, member)

    return MoveOutOutcome(
        new_family_id=new_family.id,
        recovery_phrase=recovery_phrase,
        connection_id=connection_id,
        imported_counts=imported_counts,
    )


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError):
        return False
