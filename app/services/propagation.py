"""Hereditary propagation engine.

When a hereditary record is logged, auto-share it with every *directly connected*
unit that contains a blood relative within the owner policy's degree bound. All
the family-tree safety rails are enforced here:

1. owner unit's ``SharingPolicy`` is enabled,
2. the record is hereditary (and not Tier-2 / excluded),
3. an **accepted connection** links owner ↔ recipient,
4. a **confirmed member link** places a relative of the record's subject in the
   recipient unit within ``max_degree`` (this is what the assembled tree proves). Someone
   whose waiting deletion removes them completely proves nothing any more.

Each auto-created share is an ordinary audited ``SharedRecord`` (per-share CEK),
so it inherits revocation and the existing access trail. Sharing is idempotent —
a record already actively shared with a unit is not shared again.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.policy import SharingPolicy
from app.models.record import MedicalRecord
from app.models.schedule import Notification
from app.models.share import SharedRecord
from app.security.principal import Principal
from app.services.family_tree import assemble_connected_tree
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
from app.services.first_read import get_or_create_row
from app.services.private_egress import SourceRef, lock_source_egress_families, sources_eligible
from app.services.sharing import share_record


async def get_or_create_policy(session: AsyncSession, family_id: uuid.UUID) -> SharingPolicy:
    return await get_or_create_row(session, SharingPolicy, "family_id", family_id=family_id)


async def _connected_units(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    conns = (
        await session.execute(
            select(UnitConnection).where(
                UnitConnection.status == ConnectionStatus.accepted,
                or_(
                    UnitConnection.requester_family_id == family_id,
                    UnitConnection.addressee_family_id == family_id,
                ),
            )
        )
    ).scalars()
    return {c.other_family(family_id) for c in conns}


async def _current_source(
    session: AsyncSession, record: MedicalRecord, actor_id: uuid.UUID | None
) -> MedicalRecord | None:
    family_id, record_id, member_id = record.family_id, record.id, record.member_id
    ref = SourceRef("medical_records", record_id, member_id)
    await lock_source_egress_families(session, family_id=family_id, sources=(ref,))
    if (
        actor_id is None
        or not (
            await evaluate_target_policy(
                session, PolicyActor(actor_id), family_id, "connections", PolicyAction("write")
            )
        ).allowed
    ):
        return None
    if not await sources_eligible(
        session, family_id=family_id, sources=(ref,), member_ids=frozenset({member_id})
    ):
        return None
    return await session.get(MedicalRecord, record_id, populate_existing=True)


async def notify_first_degree_relatives(
    session: AsyncSession,
    record: MedicalRecord,
    principal: Principal,
    *,
    shared_by_user_id: uuid.UUID | None = None,
) -> int:
    """Nudge **first-degree** relatives in connected units when a hereditary
    condition is logged: a gentle "consider discussing your family history with
    your doctor". Generic by default — the notification stores no condition text;
    if the record was also auto-shared, specifics show in the recipient's Family
    History. Gated by accepted connection + confirmed link + the recipient's
    ``receive_history_alerts`` opt-out, and de-duplicated per source record.
    """
    from app.models.audit import ActorType

    actor_id = shared_by_user_id
    if actor_id is None and principal.actor_type == ActorType.user:
        actor_id = uuid.UUID(principal.actor_id)
    current = await _current_source(session, record, actor_id)
    if current is None or not current.is_hereditary:
        return 0
    record = current
    connected = await _connected_units(session, record.family_id)
    if not connected:
        return 0
    # Degree 1 only — parents/children/siblings of the record's subject.
    tree = await assemble_connected_tree(
        session, record.family_id, record.member_id, max_degree=1, after_deletions=True
    )
    today = datetime.datetime.now(tz=datetime.UTC).date()
    notified: set[uuid.UUID] = set()
    # Someone being deleted comes last: the nudge goes with the person it is addressed to.
    for member_id, member in sorted(tree.members.items(), key=lambda row: row[0] in tree.leaving):
        if member.family_id == record.family_id or member.family_id not in connected:
            continue
        if member.family_id in notified:
            continue
        logical_id = tree.logical_of.get(member_id)
        if logical_id is None or tree.degrees.get(logical_id) != 1:
            continue
        recipient_policy = await get_or_create_policy(session, member.family_id)
        if not recipient_policy.receive_history_alerts:
            continue
        existing = (
            await session.execute(
                select(Notification.id).where(
                    Notification.family_id == member.family_id,
                    Notification.source_record_id == record.id,
                    Notification.kind == "family_history",
                )
            )
        ).first()
        notified.add(member.family_id)
        if existing is not None:
            continue
        session.add(
            Notification(
                family_id=member.family_id,
                member_id=member_id,
                kind="family_history",
                source_record_id=record.id,
                due_on=today,
            )
        )
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.family_history_alert,
            family_id=member.family_id,
            resource=str(record.id),
            reason="first-degree hereditary nudge",
        )
    return len(notified)


async def family_history_alerted(session: AsyncSession, record_id: uuid.UUID) -> set[uuid.UUID]:
    """Families holding a first-degree nudge for this record. Read before the commit, so the
    targets of the live update come from stored rows."""
    return set(
        await session.scalars(
            select(Notification.family_id).where(
                Notification.source_record_id == record_id,
                Notification.kind == "family_history",
            )
        )
    )


async def propagate_record(
    session: AsyncSession,
    record: MedicalRecord,
    principal: Principal,
    *,
    shared_by_user_id: uuid.UUID,
) -> list[SharedRecord]:
    """Auto-share ``record`` with connected units holding an in-range relative."""
    current = await _current_source(session, record, shared_by_user_id)
    if current is None:
        return []
    record = current
    # Nudge first-degree relatives regardless of the sender's share policy — the
    # alert is about awareness, the policy governs whether the data itself flows.
    await notify_first_degree_relatives(
        session, record, principal, shared_by_user_id=shared_by_user_id
    )
    policy = await get_or_create_policy(session, record.family_id)
    if not policy.enabled:
        return []
    if policy.only_hereditary and not record.is_hereditary:
        return []

    connected = await _connected_units(session, record.family_id)
    if not connected:
        return []

    # Degrees of every reachable person from the record's subject.
    tree = await assemble_connected_tree(
        session,
        record.family_id,
        record.member_id,
        max_degree=policy.max_degree,
        after_deletions=True,
    )
    recipients: set[uuid.UUID] = set()
    for member_id, member in tree.members.items():
        if member.family_id not in connected:
            continue
        degree = tree.degrees.get(tree.logical_of[member_id])
        if degree is not None and 1 <= degree <= policy.max_degree:
            recipients.add(member.family_id)

    created: list[SharedRecord] = []
    for recipient_family_id in recipients:
        already = (
            await session.execute(
                select(SharedRecord.id).where(
                    SharedRecord.source_record_id == record.id,
                    SharedRecord.recipient_family_id == recipient_family_id,
                )
            )
        ).first()
        if already is not None:
            continue
        created.append(
            await share_record(
                session,
                record=record,
                recipient_family_id=recipient_family_id,
                principal=principal,
                shared_by_user_id=shared_by_user_id,
            )
        )
    return created
