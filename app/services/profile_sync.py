"""Profile mirroring across the units one person belongs to.

When a user co-owns more than one unit they have a "self" ``FamilyMember`` in each
(same ``user_id``). So their profile is identical everywhere, a reading logged in
one unit is **mirrored** into their selves in the others — re-encrypted under each
unit's own DEK. No key is shared: each copy is a fresh encryption under the target
family's key (the per-family boundary holds; the write is audited there).

Mechanics: a mirror carries ``Measurement.origin_id`` = its primary's id. Only primaries are
mirrored (loop guard); deleting a primary cascades its mirrors away (FK), except in a unit this
person may not write to (``leave_copies``). Mirroring is idempotent (skips a target that already
holds this primary's copy), so the live write-hook and the one-off backfill share one path. A phone
reading that the destination's own cloud connection supplies is not copied there. Connecting a
cloud account never deletes: a copy made earlier survives a re-sync of its reading, and a phone
reading stays beside the cloud reading that is mirrored in.

Scope today: **measurements** (the append-only series). Records / documents / labs
/ events follow the same shape and are a documented follow-up. Managed duplicates
(a non-login person tracked separately in two units) aren't linked by ``user_id``
and so aren't mirrored — that needs an explicit cross-unit identity link.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from collections.abc import Iterable
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.deps import note_foreign_refusal
from app.models.audit import ActorType
from app.models.family import FamilyMember, Membership
from app.models.measurement import Measurement, MetricType, ObservationSource
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import _HELD, FamilyAccessChanged, FamilyBusy, acquire_family_crypto_locks
from app.security.principal import Principal
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.integration_authority import family_actor_allowed, subject_live
from app.services.measurement import (
    MeasurementDraft,
    MeasurementValue,
    _utc_us,
    create_measurements_bulk,
    decrypt_measurement,
    derive_canonical,
    listed_once,
    lock_rollup_families,
    mark_rollups_stale,
    retire_sealed_series,
    stored_custom_name,
)


async def _mirror_family_ids(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID | None
) -> set[uuid.UUID]:
    source = select(FamilyMember.user_id).where(FamilyMember.family_id == family_id)
    if member_id is not None:
        source = source.where(FamilyMember.id == member_id)
    destinations = (
        select(FamilyMember.family_id)
        .join(
            Membership,
            (Membership.family_id == FamilyMember.family_id)
            & (Membership.user_id == FamilyMember.user_id),
        )
        .where(FamilyMember.user_id.in_(source))
    )
    primary = aliased(Measurement)
    existing = (
        select(Measurement.family_id)
        .join(primary, Measurement.origin_id == primary.id)
        .where(
            primary.family_id == family_id,
        )
    )
    if member_id is not None:
        existing = existing.where(primary.member_id == member_id)
    with session.no_autoflush:
        return {
            family_id,
            *(await session.scalars(destinations)),
            *(await session.scalars(existing)),
        }


async def acquire_member_mirror_crypto_locks(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
) -> set[uuid.UUID]:
    """Freeze the whole source/mirror set before any dedup or target-row mutation."""
    for _attempt in range(3):
        families = await _mirror_family_ids(session, family_id, member_id)
        held = set(session.info.get(_HELD, {}))
        if families <= held:
            return families
        if held or session.new or session.dirty or session.deleted:
            raise HTTPException(409, "Your family access changed. Please try again.")
        # Clean metadata discovery has no pending producer work to preserve.
        await session.commit()
        await acquire_family_crypto_locks(session, families)
        if await _mirror_family_ids(session, family_id, member_id) == families:
            return families
        await session.rollback()
    raise HTTPException(409, "Your family access changed. Please try again.")


async def _profile_family_ids(
    session: AsyncSession, sources: set[uuid.UUID], actor: uuid.UUID | None
) -> set[uuid.UUID]:
    with session.no_autoflush:
        users = select(FamilyMember.user_id).where(
            FamilyMember.family_id.in_(sources), FamilyMember.user_id.is_not(None)
        )
        families = set(
            await session.scalars(
                select(FamilyMember.family_id).where(FamilyMember.user_id.in_(users))
            )
        )
        # `|=`, not set.update(): the measurement writer gate reads any update() call over
        # Measurement as DML (tests/test_measurement_write_callsites.py).
        families |= set(
            await session.scalars(
                select(Measurement.family_id).where(
                    Measurement.origin_id.in_(
                        select(Measurement.id).where(
                            Measurement.family_id.in_(sources), Measurement.origin_id.is_(None)
                        )
                    )
                )
            )
        )
        if actor is not None:
            families.update(
                await session.scalars(
                    select(FamilyMember.family_id).where(FamilyMember.user_id == actor)
                )
            )
    return families | sources


async def lock_profile_families(
    session: AsyncSession, *, source_family_ids: set[uuid.UUID], acting_user_id: uuid.UUID | None
) -> tuple[uuid.UUID, ...]:
    """Freeze the complete sorted set before any resource row, cipher or mutation."""
    discovered = await _profile_family_ids(session, source_family_ids, acting_user_id)
    try:
        await lock_user_inbound_families(session, acting_user_id, additional_family_ids=discovered)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        await session.rollback()
        raise FamilyBusy() from None
    except LookupError:
        raise HTTPException(404, "profile not found") from None
    frozen = session.info["login_family_locks"][1]
    if not await _profile_family_ids(session, source_family_ids, acting_user_id) <= frozen:
        raise FamilyAccessChanged()
    return tuple(sorted(frozen))


async def mirror_destination_allowed(
    session: AsyncSession,
    *,
    source_family_id: uuid.UUID,
    source_member_id: uuid.UUID,
    destination_family_id: uuid.UUID,
    destination_member_id: uuid.UUID,
    acting_user_id: uuid.UUID | None,
    feature: str = "measurements",
) -> bool:
    if acting_user_id is None:
        return False
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    for family_id, action in (
        (source_family_id, PolicyAction("read")),
        (destination_family_id, PolicyAction("execute")),
    ):
        for key in dict.fromkeys(("measurements", feature)):
            if not (
                await evaluate_target_policy(
                    session, PolicyActor(acting_user_id), family_id, key, action
                )
            ).allowed:
                return False
    return await subject_live(
        session, family_id=source_family_id, member_id=source_member_id, user_id=acting_user_id
    ) and await subject_live(
        session,
        family_id=destination_family_id,
        member_id=destination_member_id,
        user_id=acting_user_id,
    )


async def require_profile_source_write(
    session: AsyncSession, *, family_id: uuid.UUID, acting_user_id: uuid.UUID
) -> None:
    if not await family_actor_allowed(
        session, user_id=acting_user_id, family_id=family_id, write=True
    ):
        await note_foreign_refusal(session, acting_user_id, family_id)
        raise HTTPException(404, "family not found")


async def unwritable_copies(
    session: AsyncSession,
    *,
    primaries: list[Measurement],
    acting_user_id: uuid.UUID | None,
    feature: str = "measurements",
) -> dict[uuid.UUID, uuid.UUID]:
    """The primaries' mirrors in a destination this person may not write to, each with its
    primary's id."""
    primary_by_id = {row.id: row for row in primaries}
    refused: dict[uuid.UUID, uuid.UUID] = {}
    if not primary_by_id:
        return refused
    mirrors = (
        await session.execute(
            select(
                Measurement.id,
                Measurement.family_id,
                Measurement.member_id,
                Measurement.origin_id,
            ).where(Measurement.origin_id.in_(primary_by_id))
        )
    ).all()
    for mirror in mirrors:
        source = primary_by_id[mirror.origin_id]
        if not await mirror_destination_allowed(
            session,
            source_family_id=source.family_id,
            source_member_id=source.member_id,
            destination_family_id=mirror.family_id,
            destination_member_id=mirror.member_id,
            acting_user_id=acting_user_id,
            feature=feature,
        ):
            refused[mirror.id] = source.id
    return refused


async def unreplaceable_primaries(
    session: AsyncSession,
    *,
    primaries: list[Measurement],
    acting_user_id: uuid.UUID | None,
    feature: str = "measurements",
) -> set[uuid.UUID]:
    """The primaries with a mirror in a destination this person may not write to."""
    copies = await unwritable_copies(
        session, primaries=primaries, acting_user_id=acting_user_id, feature=feature
    )
    return set(copies.values())


async def undeletable_copies(
    session: AsyncSession, *, primaries: list[Measurement], acting_user_id: uuid.UUID
) -> list[uuid.UUID]:
    """The primaries' mirrors in units this person may not edit. Deleting needs no more than that:
    someone who edits both units may delete another person's reading in each."""
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    copies = (
        await session.execute(
            select(Measurement.id, Measurement.family_id).where(
                Measurement.origin_id.in_([m.id for m in primaries])
            )
        )
    ).all()
    editable = {
        family_id
        for family_id in {copy.family_id for copy in copies}
        if await family_actor_allowed(
            session, user_id=acting_user_id, family_id=family_id, write=True
        )
        and (
            await evaluate_target_policy(
                session,
                PolicyActor(acting_user_id),
                family_id,
                "measurements",
                PolicyAction("execute"),
            )
        ).allowed
    }
    return [copy.id for copy in copies if copy.family_id not in editable]


async def leave_copies(session: AsyncSession, copy_ids: Iterable[uuid.UUID]) -> None:
    """The originals of these copies are about to be deleted, by someone who may not edit the
    units the copies are in. Each becomes a reading of its own unit first, so it stays, unless
    that unit has another reading of the same moment (``listed_once``)."""
    ids = list(copy_ids)
    if not ids:
        return
    listed = set(
        await session.scalars(select(Measurement.id).where(Measurement.id.in_(ids), listed_once()))
    )
    original = aliased(Measurement)
    copies = await session.execute(
        select(Measurement, original.written_by_user_id)
        .join(original, original.id == Measurement.origin_id)
        .where(Measurement.id.in_(ids))
        .execution_options(populate_existing=True)
    )
    for copy, writer in copies:
        # The same login's later upload without keys still finds it (``find_keyless_duplicate``).
        copy.written_by_user_id = copy.written_by_user_id or writer
        copy.origin_id, copy.left_behind = None, True
    await session.flush()
    gone = (
        await session.execute(
            select(
                Measurement.id,
                Measurement.family_id,
                Measurement.member_id,
                Measurement.metric_type,
                Measurement.measured_at,
            ).where(Measurement.id.in_(ids), ~listed_once())
        )
    ).all()
    for row in gone:
        if row.id in listed:  # the unit lists its other reading from now on
            await retire_sealed_series(
                session, row.family_id, [(row.member_id, row.metric_type, row.measured_at)]
            )
            await mark_rollups_stale(session, row.family_id, since=row.measured_at.date())
    await session.execute(delete(Measurement).where(Measurement.id.in_([row.id for row in gone])))


async def sibling_self_members(session: AsyncSession, member: FamilyMember) -> list[FamilyMember]:
    """The SAME person (same login) in this user's OTHER units — mirror targets.
    Empty for a managed person (no ``user_id``)."""
    source_user = (
        select(FamilyMember.user_id)
        .where(FamilyMember.id == member.id, FamilyMember.family_id == member.family_id)
        .scalar_subquery()
    )
    rows = await session.scalars(
        select(FamilyMember)
        .where(FamilyMember.user_id == source_user, FamilyMember.family_id != member.family_id)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def lock_measurement_families(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID | None,
    extra_family_ids: Iterable[uuid.UUID] = (),
) -> None:
    """Prelock the primary and eligible mirror families as one ordered set.

    Callers supply the subject's user id only for their own writes (or connector
    sync), matching mirror_measurement's authorization rule. Existing correction
    mirrors can also need refresh after membership ends; include those explicitly.
    """
    families = {family_id, *extra_family_ids}
    if user_id is not None:
        families.update(
            (
                await session.scalars(
                    select(FamilyMember.family_id)
                    .join(Membership, Membership.family_id == FamilyMember.family_id)
                    .where(FamilyMember.user_id == user_id, Membership.user_id == user_id)
                )
            ).all()
        )
    await lock_rollup_families(session, families)


type CopiedInstants = set[tuple[uuid.UUID, MetricType, int | datetime.date]]


async def copied_instants(
    session: AsyncSession, primary_ids: Iterable[uuid.UUID]
) -> CopiedInstants:
    """The family each copy of these primaries is in, with its primary's metric and instant (UTC
    microseconds; also its day, for a day's total): the copy itself may have been moved there.
    An overwrite takes them BEFORE it deletes the primaries (the copies go with them), so that
    ``mirror_measurements_bulk`` gives every unit that had a copy the new one."""
    primary = aliased(Measurement)
    rows = await session.execute(
        select(Measurement.family_id, primary.metric_type, primary.measured_at, primary.total_day)
        .join(primary, Measurement.origin_id == primary.id)
        .where(primary.id.in_(primary_ids))
    )
    copied: CopiedInstants = set()
    for family_id, metric, at, day in rows:
        copied.add((family_id, metric, _utc_us(at)))
        if day is not None:
            copied.add((family_id, metric, day))
    return copied


async def mirror_measurement(
    session: AsyncSession,
    *,
    primary: Measurement,
    member: FamilyMember,
    principal: Principal,
    reading: MeasurementValue,
    acting_user_id: uuid.UUID | None,
    replaced: CopiedInstants | None = None,
) -> int:
    canonical = derive_canonical(primary, reading.value, reading.value2)
    return await mirror_measurements_bulk(
        session,
        primaries=[(primary, member, reading)],
        principal=principal,
        acting_user_id=acting_user_id,
        write_mode="archive"
        if canonical.canonical_status == "unconvertible"
        else "interactive"
        if primary.source in (ObservationSource.manual, ObservationSource.voice)
        else "ingest",
        replaced=replaced,
    )


async def mirror_measurements_bulk(
    session: AsyncSession,
    *,
    primaries: list[tuple[Measurement, FamilyMember, MeasurementValue]],
    principal: Principal,
    acting_user_id: uuid.UUID | None,
    write_mode: Literal["interactive", "ingest", "archive"] = "ingest",
    crypto_locked_families: set[uuid.UUID] | None = None,
    feature: str = "measurements",
    replaced: CopiedInstants | None = None,
) -> int:
    """Batch form of ``mirror_measurement`` for the bulk ingest paths (device batch /
    file import / backfill): the sibling-selves lookup runs ONCE per batch (the common
    one-account-one-family case exits immediately), and when mirrors are actually
    needed each target family's boundary opens once per batch, not per row. Same
    authorization gates as the single path. ``replaced``
    (``copied_instants``): the copies an overwrite just deleted, written again even where a
    cloud connection covers them. Returns the number of mirrors created."""
    if acting_user_id is None or not primaries:
        return 0
    # Imported here: device_precedence reaches this module through the connectors.
    from app.services.device_precedence import cloud_coverage, cloud_covered, measurement_kind

    await lock_profile_families(
        session,
        source_family_ids={m.family_id for m, _, _ in primaries},
        acting_user_id=acting_user_id,
    )
    eligible = []
    self_sources: dict[tuple[uuid.UUID, uuid.UUID], bool] = {}
    for m, member, reading in primaries:
        if m.family_id != member.family_id or m.member_id != member.id:
            raise HTTPException(409, "measurement subject changed")
        if m.origin_id is not None:
            continue
        pair = (m.family_id, m.member_id)
        if pair not in self_sources:
            self_sources[pair] = await subject_live(
                session, family_id=m.family_id, member_id=m.member_id, user_id=acting_user_id
            )
        if self_sources[pair]:
            eligible.append((m, member, reading))
    if not eligible:
        return 0
    # One source family/person per bulk call; never reuse authority for another pair.
    if len({(m.family_id, m.member_id) for m, _, _ in eligible}) != 1:
        raise HTTPException(409, "mixed measurement subjects")
    sibs = await sibling_self_members(session, eligible[0][1])
    primary_ids = [m.id for m, _, _ in eligible]
    made = 0
    for sib in sibs:
        primary = eligible[0][0]
        if not await mirror_destination_allowed(
            session,
            source_family_id=primary.family_id,
            source_member_id=primary.member_id,
            destination_family_id=sib.family_id,
            destination_member_id=sib.id,
            acting_user_id=acting_user_id,
            feature=feature,
        ):
            continue
        if crypto_locked_families is not None and sib.family_id not in crypto_locked_families:
            raise HTTPException(409, "import destinations changed; try the import again")
        already = set(
            (
                await session.execute(
                    select(Measurement.origin_id).where(
                        Measurement.family_id == sib.family_id,
                        Measurement.origin_id.in_(primary_ids),
                    )
                )
            ).scalars()
        )
        # As on the phone upload route: where the destination's own cloud connection supplies the
        # reading, the phone's copy would list it twice.
        coverage = (
            await cloud_coverage(session, family_id=sib.family_id, member_id=sib.id)
            if any(m.source == ObservationSource.health_app for m, _, _ in eligible)
            else {}
        )
        drafts = [
            MeasurementDraft(
                member_id=sib.id,
                metric_type=m.metric_type,
                unit=m.unit,
                original_unit=m.original_unit,
                measured_at=m.measured_at,
                reading=reading,
                source=m.source,
                source_app=m.source_app,
                custom_metric=m.custom_metric,
                origin_id=m.id,
                total_day=m.total_day,
            )
            for m, _, reading in eligible
            if m.id not in already
            and not (
                m.source == ObservationSource.health_app
                and (sib.family_id, m.metric_type, _utc_us(m.measured_at)) not in (replaced or ())
                and (sib.family_id, m.metric_type, m.total_day) not in (replaced or ())
                and cloud_covered(
                    coverage,
                    source_app=m.source_app,
                    kind=measurement_kind(m.metric_type, stored_custom_name(m)),
                    at=m.measured_at,
                )
            )
        ]
        if not drafts:
            continue
        await create_measurements_bulk(
            session,
            family_id=sib.family_id,
            drafts=drafts,
            principal=principal,
            reason=f"profile mirror {len(drafts)} measurements",
            write_mode=write_mode,
        )
        await drop_replaced_left_behind(session, sib.family_id)
        session.info.setdefault("profile_mirror_families", set()).add(sib.family_id)
        made += len(drafts)
    return made


async def drop_replaced_left_behind(session: AsyncSession, family_id: uuid.UUID) -> None:
    """A copy from another unit takes the place of one left behind at its moment, or of the total
    left behind for its day. One kept would be listed again once the new copy goes."""
    copy = aliased(Measurement)
    writer = (ObservationSource.device, ObservationSource.health_app)
    old = (
        await session.execute(
            select(
                Measurement.id,
                Measurement.member_id,
                Measurement.metric_type,
                Measurement.measured_at,
            ).where(
                Measurement.family_id == family_id,
                Measurement.left_behind,
                Measurement.source.in_(writer),
                select(1)
                .where(
                    copy.member_id == Measurement.member_id,
                    copy.metric_type == Measurement.metric_type,
                    copy.origin_id.is_not(None),
                    copy.source.in_(writer),
                    copy.source_app.is_not_distinct_from(Measurement.source_app),
                    copy.custom_metric.is_not_distinct_from(Measurement.custom_metric),
                    # Every sealed name without an index of its own shares this one.
                    copy.custom_metric.is_distinct_from("h1:v3blind"),
                    or_(
                        copy.measured_at == Measurement.measured_at,
                        copy.total_day == Measurement.total_day,
                    ),
                )
                .correlate(Measurement)
                .exists(),
            )
        )
    ).all()
    if old:
        await retire_sealed_series(
            session, family_id, [(r.member_id, r.metric_type, r.measured_at) for r in old]
        )
        await session.execute(delete(Measurement).where(Measurement.id.in_([r.id for r in old])))
        await mark_rollups_stale(session, family_id, since=min(r.measured_at for r in old).date())


def _decrypt_primaries(
    cipher: FamilyCipher, primaries: list[Measurement]
) -> dict[uuid.UUID, MeasurementValue]:
    return {p.id: decrypt_measurement(cipher, p) for p in primaries}


async def profile_source_family_ids(session: AsyncSession, user_id: uuid.UUID) -> set[uuid.UUID]:
    with session.no_autoflush:
        return set(
            await session.scalars(
                select(FamilyMember.family_id).where(FamilyMember.user_id == user_id)
            )
        )


async def backfill_user_measurements(
    session: AsyncSession, user_id: uuid.UUID, principal: Principal
) -> int:
    """Mirror all of a user's existing PRIMARY measurements into their other
    units' selves (one-off unify of history; idempotent). Returns mirrors made."""
    if principal.actor_type != ActorType.user or principal.actor_id != str(user_id):
        raise HTTPException(404, "profile not found")
    sources = await profile_source_family_ids(session, user_id)
    await lock_profile_families(session, source_family_ids=sources, acting_user_id=user_id)
    refreshed_sources = await profile_source_family_ids(session, user_id)
    if refreshed_sources != sources:
        await lock_profile_families(
            session, source_family_ids=refreshed_sources, acting_user_id=user_id
        )
    selves = list(
        (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.user_id == user_id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    if len({m.family_id for m in selves}) < 2:
        return 0  # only one unit — nothing to mirror
    await acquire_family_crypto_locks(session, {member.family_id for member in selves})
    await lock_rollup_families(session, {member.family_id for member in selves})
    total = 0
    mirror = aliased(Measurement)
    for member in selves:
        destinations = [
            dest.family_id
            for dest in selves
            if dest.family_id != member.family_id
            and await mirror_destination_allowed(
                session,
                source_family_id=member.family_id,
                source_member_id=member.id,
                destination_family_id=dest.family_id,
                destination_member_id=dest.id,
                acting_user_id=user_id,
            )
        ]
        if not destinations:
            continue
        missing = or_(
            *[
                ~select(mirror.id)
                .where(mirror.origin_id == Measurement.id, mirror.family_id == destination)
                .correlate(Measurement)
                .exists()
                for destination in destinations
            ]
        )
        primaries = list(
            (
                await session.execute(
                    select(Measurement)
                    .where(
                        Measurement.family_id == member.family_id,
                        Measurement.member_id == member.id,
                        Measurement.origin_id.is_(None),
                        Measurement.left_behind.is_(False),  # its original was deleted
                        missing,
                    )
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        )
        if not primaries:
            continue
        async with open_family_cipher(
            session, member.family_id, principal, reason="profile sync read"
        ) as cipher:
            # One thread hop for the whole decrypt loop (AES-GCM releases the GIL).
            readings = await asyncio.to_thread(_decrypt_primaries, cipher, primaries)
        total += await mirror_measurements_bulk(
            session,
            primaries=[(p, member, readings[p.id]) for p in primaries],
            write_mode="archive",
            principal=principal,
            acting_user_id=user_id,
        )
    return total
