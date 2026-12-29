"""Inbox retention. Callers commit."""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Awaitable, Callable, Collection

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import Membership
from app.models.inbound_mail import (
    OPEN_STATUSES,
    TERMINAL_STATUSES,
    InboundAddress,
    InboundMessage,
    InboundStatus,
)
from app.models.user import User
from app.security.locks import (
    FamilyAccessChanged,
    acquire_family_crypto_lock,
    acquire_family_crypto_read_lock,
)
from app.security.principal import Principal
from app.services.inbound_mail.actions import purge_payload
from app.services.inbound_mail.addresses import disable_address
from app.services.inbound_mail.constants import TOMBSTONE_DAYS

_BATCH = 500


async def clear_stale_staging(
    session: AsyncSession, *, now: datetime.datetime | None = None
) -> int:
    """Drop transient ``Pub_Worker_Epoch`` staging copies that can no longer be used.

    The terminal paths clear the envelope themselves; this is the sweep for whatever ended
    another way (a superseded claim, a crash between phases): an item no worker is reading
    any more, or an envelope past ``INBOUND_STAGING_TTL_SECONDS`` — its worker epoch key is
    gone, so it opens nothing. Its age counts from the item's last change, because an email
    accepted or retried days after it arrived is sealed again then. The durable copy
    (``raw_ciphertext`` under ``pub_vault``) is untouched. Caller commits.
    """
    from sqlalchemy import update

    from app.security.worker_ticket import INBOUND_STAGING_TTL_SECONDS

    now = now or datetime.datetime.now(tz=datetime.UTC)
    expired = now - datetime.timedelta(seconds=INBOUND_STAGING_TTL_SECONDS)
    result = await session.execute(
        update(InboundMessage)
        .where(
            InboundMessage.worker_staging_envelope.is_not(None),
            or_(
                InboundMessage.status.not_in((InboundStatus.received, InboundStatus.processing)),
                InboundMessage.updated_at < expired,
            ),
        )
        .values(worker_staging_envelope=None)
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def prune_inbound_messages(session: AsyncSession, *, now: datetime.datetime) -> int:
    """Expire overdue open mail and delete old dedup tombstones; return rows touched.

    Skip busy families until the next run. Re-read candidates under the same family
    crypto lock as receive, processing and rotation, then hold it through commit.
    """
    cutoff = now - datetime.timedelta(days=TOMBSTONE_DAYS)
    overdue = InboundMessage.status.in_(list(OPEN_STATUSES)) & (InboundMessage.expires_at < now)
    old_tombstone = InboundMessage.status.in_(list(TERMINAL_STATUSES)) & (
        InboundMessage.terminal_at < cutoff
    )
    families = (
        (
            await session.execute(
                select(InboundMessage.family_id)
                .where(or_(overdue, old_tombstone))
                .distinct()
                .order_by(InboundMessage.family_id)
            )
        )
        .scalars()
        .all()
    )
    touched = 0
    for family_id in families:
        if not await acquire_family_crypto_lock(session, family_id):
            continue
        for predicate, expire in ((overdue, True), (old_tombstone, False)):
            while True:
                rows = list(
                    (
                        await session.execute(
                            select(InboundMessage)
                            .where(InboundMessage.family_id == family_id, predicate)
                            .order_by(InboundMessage.id)
                            .limit(_BATCH)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalars()
                )
                for msg in rows:
                    # Also collect any residual refs on tombstones before SQL deletion.
                    await purge_payload(
                        session, msg, InboundStatus.expired if expire else msg.status, now=now
                    )
                    if not expire:
                        await session.delete(msg)
                await session.flush()
                touched += len(rows)
                if len(rows) < _BATCH:
                    break
    return touched


async def _user_family_ids(session: AsyncSession, user_id: uuid.UUID | None) -> set[uuid.UUID]:
    if user_id is None:
        return set()
    with session.no_autoflush:
        return set(
            await session.scalars(
                select(InboundMessage.family_id)
                .where(InboundMessage.owner_user_id == user_id)
                .union(
                    select(InboundAddress.family_id).where(InboundAddress.user_id == user_id),
                    select(Membership.family_id).where(Membership.user_id == user_id),
                )
            )
        )


async def _lock_login_user(session: AsyncSession, user_id: uuid.UUID, *, shared: bool) -> None:
    stmt = select(User).where(User.id == user_id)
    if not shared:
        stmt = stmt.with_for_update(key_share=True)
    # A read only loads the row again. PostgreSQL lets a new row SHARE lock pass a waiting
    # writer, so overlapping reads could hold off a password change or a token revocation.
    user = await session.scalar(stmt.execution_options(populate_existing=True))
    if user is None:
        raise LookupError("login no longer exists")


async def lock_user_inbound_families(
    session: AsyncSession,
    user_id: uuid.UUID | None,
    *,
    additional_family_ids: Collection[uuid.UUID] = (),
    shared: bool = False,
) -> set[uuid.UUID]:
    """Freeze one sorted family set before row locks or writes, through commit. Returns it.

    A concurrent join can commit while we wait for the login row. If that adds a
    family, release the entire transaction and restart rather than acquire a late
    advisory lock. Nested cuts/purges reuse this set; they never rediscover locks.
    A None login establishes the family set before a signup creates its user row.

    ``shared`` is for a read that changes no family content and no login afterwards: the
    same set, frozen with the SHARED family crypto lock, so it still serializes with a
    membership cut (which takes the set exclusively) but not with other readers. It doesn't
    lock the login row: a credential change never waits for a read. A later
    exclusive freeze in the same transaction is refused (a shared lock is never upgraded).
    """
    frozen = session.info.get("login_family_locks")
    transaction = session.sync_session.get_transaction()
    if shared and (frozen is None or frozen[0] is not transaction):
        # Reuse an exclusive freeze of this transaction (it already excludes everyone);
        # otherwise keep the shared freeze apart, so an exclusive request re-acquires and
        # hits the no-upgrade refusal instead of silently reusing a shared set.
        frozen = session.info.get("login_family_read_locks")
    if frozen is not None and frozen[0] is transaction:
        families: set[uuid.UUID] = frozen[1]
        logins: set[uuid.UUID] = frozen[2]
        if not set(additional_family_ids) <= families:
            raise FamilyAccessChanged()
        if user_id is not None and user_id not in logins:
            # Signup's new row is already owned by this transaction, after its
            # complete family set was acquired. No advisory lock is taken here.
            await _lock_login_user(session, user_id, shared=shared)
            if not await _user_family_ids(session, user_id) <= families:
                raise FamilyAccessChanged()
            logins.add(user_id)
        return families

    if session.new or session.dirty or session.deleted:
        # A restart may only discard reads, never an earlier caller's pending work.
        raise FamilyAccessChanged()
    for _attempt in range(3):
        families = await _user_family_ids(session, user_id) | set(additional_family_ids)
        for family_id in sorted(families):
            if shared:
                await acquire_family_crypto_read_lock(session, family_id)
            else:
                await acquire_family_crypto_lock(session, family_id, blocking=True)
        if user_id is not None:
            await _lock_login_user(session, user_id, shared=shared)
            if not await _user_family_ids(session, user_id) <= families:
                if session.new or session.dirty or session.deleted:
                    raise FamilyAccessChanged()
                await session.rollback()
                continue
        session.info["login_family_read_locks" if shared else "login_family_locks"] = (
            session.sync_session.get_transaction(),
            families,
            {user_id} if user_id is not None else set(),
        )
        return families
    raise FamilyAccessChanged()


async def purge_user_inbound(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    blob_receipt: Callable[[str, str], Awaitable[None]] | None = None,
) -> int:
    """Disable the closing login's address and discard its retained, unfiled mail.

    Sole-family erasure removes those rows separately; shared families retain dedup
    tombstones. Never commits or physically deletes blobs before the caller commits.
    Callers must take lock_user_inbound_families before other user-row writes.
    """
    await lock_user_inbound_families(session, user_id)
    await disable_address(session, user_id=user_id, principal=Principal.user(str(user_id)))
    rows = list(
        (
            await session.execute(
                select(InboundMessage)
                .where(
                    InboundMessage.owner_user_id == user_id,
                    InboundMessage.status.in_(list(OPEN_STATUSES)),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    for msg in rows:
        await purge_payload(session, msg, InboundStatus.discarded, blob_receipt=blob_receipt)
    return len(rows)
