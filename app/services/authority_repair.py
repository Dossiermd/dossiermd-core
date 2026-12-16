"""Closed-ingress authority repair: bounded metadata batches with durable checkpoints."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.instance_setting import InstanceSetting
from app.models.integration import Integration
from app.security.locks import acquire_family_crypto_lock
from app.services.integration_authority import RECONNECT_MESSAGE
from app.services.profile_sync import _profile_family_ids

ACTOR_REPAIR_KEY = "authority_repair_actors_v1"
BRIDGE_REPAIR_KEY = "authority_repair_bridges_v1"
ASSISTANT_REPAIR_KEY = "authority_repair_assistant_v1"
RepairPhase = Literal["actors", "bridges", "assistant"]
RepairResult = dict[str, int | str | bool | None]
_REPAIR_KEYS = {
    "actors": ACTOR_REPAIR_KEY,
    "bridges": BRIDGE_REPAIR_KEY,
    "assistant": ASSISTANT_REPAIR_KEY,
}


def _pending_actors() -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return (
        Integration.connected_by_user_id.is_(None),
        or_(
            Integration.status != "disabled",
            Integration.last_error.is_(None),
            Integration.last_error != RECONNECT_MESSAGE,
        ),
    )


def _result(value: dict[str, Any], *, busy: bool = False) -> RepairResult:
    return {**value, "busy": busy}


async def assert_authority_repairs_complete(session: AsyncSession) -> None:
    for key in _REPAIR_KEYS.values():
        marker = await session.get(InstanceSetting, key, populate_existing=True)
        if marker is None or marker.value.get("state") != "complete":
            raise RuntimeError("Authority repair required before serving traffic")


async def startup_guard() -> None:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        await assert_authority_repairs_complete(session)


async def _committed_result(*, busy: bool, phase: RepairPhase = "actors") -> RepairResult:
    from app.db import SessionLocal

    async with SessionLocal() as session:
        marker = await session.get(InstanceSetting, _REPAIR_KEYS[phase])
        if marker is None:
            raise RuntimeError("Authority repair migration required")
        return _result(marker.value, busy=busy)


async def _repair_authority_batch(
    *, phase: RepairPhase, batch_size: int = 500
) -> tuple[RepairResult, int]:
    from app.db import SessionLocal

    if phase not in _REPAIR_KEYS or not 1 <= batch_size <= 500:
        raise ValueError("invalid authority repair phase or batch size")
    if phase == "bridges":
        return await _repair_bridges_batch(batch_size=batch_size)
    if phase == "assistant":
        return await _repair_assistant_batch(batch_size=batch_size)
    async with SessionLocal() as session:
        try:
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            checkpoint = await session.get(InstanceSetting, ACTOR_REPAIR_KEY)
            if checkpoint is None:
                raise RuntimeError("Authority repair migration required")
            discovered = dict(checkpoint.value)
            if discovered["state"] == "complete":
                return _result(discovered), 0
            query = select(Integration.id, Integration.family_id).where(*_pending_actors())
            if discovered["cursor"] is not None:
                query = query.where(Integration.id > uuid.UUID(discovered["cursor"]))
            candidates = (
                await session.execute(query.order_by(Integration.id).limit(batch_size))
            ).all()
            families = await _profile_family_ids(
                session, {row.family_id for row in candidates}, None
            )
            for family_id in sorted(families):
                if not await acquire_family_crypto_lock(session, family_id):
                    await session.rollback()
                    return await _committed_result(busy=True), 0
            rows = list(
                await session.scalars(
                    select(Integration)
                    .where(Integration.id.in_([row.id for row in candidates]))
                    .order_by(Integration.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if (
                not await _profile_family_ids(session, {row.family_id for row in rows}, None)
                <= families
            ):
                await session.rollback()
                return await _committed_result(busy=True), 0
            if session.get_bind().dialect.name == "postgresql":
                admitted = await session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                    {"key": ACTOR_REPAIR_KEY},
                )
                if not admitted:
                    await session.rollback()
                    return await _committed_result(busy=True), 0
            checkpoint = (
                await session.execute(
                    select(InstanceSetting)
                    .where(InstanceSetting.key == ACTOR_REPAIR_KEY)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            if checkpoint.value != discovered:
                await session.rollback()
                return await _committed_result(busy=True), 0
            invalidated = 0
            for row in rows:
                if row.connected_by_user_id is None and (
                    row.status != "disabled" or row.last_error != RECONNECT_MESSAGE
                ):
                    row.status = "disabled"
                    row.last_error = RECONNECT_MESSAGE
                    invalidated += 1
            await session.flush()
            value = {
                **discovered,
                "cursor": candidates[-1].id.hex if candidates else None,
                "scanned": discovered["scanned"] + len(rows),
                "invalidated": discovered["invalidated"] + invalidated,
            }
            # Cursor is an optimization, never evidence that earlier candidates are safe.
            remaining = await session.scalar(
                select(Integration.id).where(*_pending_actors()).limit(1)
            )
            if remaining is None:
                value.update(state="complete", stage="complete", cursor=None)
            elif not candidates:
                value["cursor"] = None
            checkpoint.value = value
            await session.commit()
            return _result(value), len(rows)
        except DBAPIError as exc:
            await session.rollback()
            if getattr(exc.orig, "sqlstate", None) == "55P03":
                return await _committed_result(busy=True), 0
            raise


async def repair_authority_batch(*, phase: RepairPhase, batch_size: int = 500) -> RepairResult:
    result, _ = await _repair_authority_batch(phase=phase, batch_size=batch_size)
    return result


async def repair_authority(*, phase: RepairPhase, batch_size: int = 500) -> RepairResult:
    while True:
        result = await repair_authority_batch(phase=phase, batch_size=batch_size)
        if result["state"] == "complete" or result["busy"]:
            return result


async def _repair_bridges_batch(*, batch_size: int) -> tuple[RepairResult, int]:
    from app.db import SessionLocal
    from app.models.connection import UnitConnection
    from app.models.member_link import MemberLink
    from app.services import connection_authority as authority

    async with SessionLocal() as session:
        try:
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            checkpoint = await session.get(InstanceSetting, BRIDGE_REPAIR_KEY)
            if checkpoint is None:
                raise RuntimeError("Authority repair migration required")
            discovered = dict(checkpoint.value)
            if discovered["state"] == "complete":
                return _result(discovered), 0
            connection_stage = discovered["stage"] == "connections"
            model: Any = UnitConnection if connection_stage else MemberLink
            predicate = (
                authority.unproved_connections() if connection_stage else authority.unproved_links()
            )
            query = select(model).where(predicate)
            if discovered["cursor"] is not None:
                query = query.where(model.id > uuid.UUID(discovered["cursor"]))
            candidates = list(await session.scalars(query.order_by(model.id).limit(batch_size)))
            connection_ids = [r.id if connection_stage else r.connection_id for r in candidates]
            connections = list(
                await session.scalars(
                    select(UnitConnection).where(UnitConnection.id.in_(connection_ids))
                )
            )
            families = {
                fid
                for conn in connections
                for fid in (conn.requester_family_id, conn.addressee_family_id)
            }
            for fid in sorted(families):
                if not await acquire_family_crypto_lock(session, fid):
                    await session.rollback()
                    return await _committed_result(busy=True, phase="bridges"), 0
            # All family locks precede any connection/link/phase row lock or mutation.
            connections = list(
                await session.scalars(
                    select(UnitConnection)
                    .where(UnitConnection.id.in_(connection_ids))
                    .order_by(UnitConnection.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if (
                not {
                    fid
                    for conn in connections
                    for fid in (conn.requester_family_id, conn.addressee_family_id)
                }
                <= families
            ):
                await session.rollback()
                return await _committed_result(busy=True, phase="bridges"), 0
            rows = list(
                await session.scalars(
                    select(model)
                    .where(model.id.in_([r.id for r in candidates]), predicate)
                    .order_by(model.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if session.get_bind().dialect.name == "postgresql":
                if not await session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                    {"key": BRIDGE_REPAIR_KEY},
                ):
                    await session.rollback()
                    return await _committed_result(busy=True, phase="bridges"), 0
            checkpoint = (
                await session.execute(
                    select(InstanceSetting)
                    .where(InstanceSetting.key == BRIDGE_REPAIR_KEY)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            if checkpoint.value != discovered:
                await session.rollback()
                return await _committed_result(busy=True, phase="bridges"), 0
            for row in rows:
                if connection_stage:
                    await authority.invalidate_connection(session, row)
                else:
                    conn = next(c for c in connections if c.id == row.connection_id)
                    await authority.invalidate_link(session, conn, row)
            await session.flush()
            value = {
                **discovered,
                "cursor": candidates[-1].id.hex if candidates else None,
                "scanned": discovered["scanned"] + len(rows),
                "invalidated": discovered["invalidated"] + len(rows),
            }
            # Final scans ignore the cursor and revisit the first stage too. UUID order
            # never proves an earlier inserted/changed row is safe.
            remaining_connections = await session.scalar(
                select(UnitConnection.id).where(authority.unproved_connections()).limit(1)
            )
            remaining_links = await session.scalar(
                select(MemberLink.id).where(authority.unproved_links()).limit(1)
            )
            if remaining_connections is None and remaining_links is None:
                value.update(state="complete", stage="complete", cursor=None)
            elif not candidates or (connection_stage and remaining_connections is None):
                value.update(
                    stage="connections" if remaining_connections is not None else "links",
                    cursor=None,
                )
            checkpoint.value = value
            await session.commit()
            return _result(value), len(rows)
        except DBAPIError as exc:
            await session.rollback()
            if getattr(exc.orig, "sqlstate", None) == "55P03":
                return await _committed_result(busy=True, phase="bridges"), 0
            raise


async def _repair_assistant_batch(*, batch_size: int) -> tuple[RepairResult, int]:
    from app.db import SessionLocal
    from app.models.assistant import AssistantThread, AssistantThreadSubject
    from app.models.family import FamilyMember

    async with SessionLocal() as session:
        try:
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            checkpoint = await session.get(InstanceSetting, ASSISTANT_REPAIR_KEY)
            if checkpoint is None:
                raise RuntimeError("Authority repair migration required")
            discovered = dict(checkpoint.value)
            if discovered["state"] == "complete":
                return _result(discovered), 0
            query = select(AssistantThread.id, AssistantThread.family_id)
            if discovered["cursor"] is not None:
                query = query.where(AssistantThread.id > uuid.UUID(discovered["cursor"]))
            candidates = (
                await session.execute(query.order_by(AssistantThread.id).limit(batch_size))
            ).all()
            families = {row.family_id for row in candidates}
            for fid in sorted(families):
                if not await acquire_family_crypto_lock(session, fid):
                    await session.rollback()
                    return await _committed_result(busy=True, phase="assistant"), 0
            # Family locks precede thread/person/checkpoint locks. Select metadata only.
            rows = (
                await session.execute(
                    select(
                        AssistantThread.id,
                        AssistantThread.family_id,
                        AssistantThread.member_id,
                        AssistantThread.provenance_complete,
                    )
                    .where(AssistantThread.id.in_([row.id for row in candidates]))
                    .order_by(AssistantThread.id)
                    .with_for_update()
                )
            ).all()
            if not {row.family_id for row in rows} <= families:
                await session.rollback()
                return await _committed_result(busy=True, phase="assistant"), 0
            members = dict(
                (
                    await session.execute(
                        select(FamilyMember.id, FamilyMember.family_id)
                        .where(
                            FamilyMember.id.in_([row.member_id for row in rows]),
                            FamilyMember.family_id.in_(families),
                        )
                        .order_by(FamilyMember.id)
                        .with_for_update()
                    )
                ).all()
            )
            if session.get_bind().dialect.name == "postgresql":
                if not await session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                    {"key": ASSISTANT_REPAIR_KEY},
                ):
                    await session.rollback()
                    return await _committed_result(busy=True, phase="assistant"), 0
            checkpoint = (
                await session.execute(
                    select(InstanceSetting)
                    .where(InstanceSetting.key == ASSISTANT_REPAIR_KEY)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            if checkpoint.value != discovered:
                await session.rollback()
                return await _committed_result(busy=True, phase="assistant"), 0
            invalidated = 0
            for row in rows:
                changed = row.provenance_complete
                if row.provenance_complete:
                    await session.execute(
                        update(AssistantThread)
                        .where(AssistantThread.id == row.id)
                        .values(provenance_complete=False)
                    )
                if row.member_id is not None and members.get(row.member_id) == row.family_id:
                    existing = await session.scalar(
                        select(AssistantThreadSubject.id).where(
                            AssistantThreadSubject.thread_id == row.id,
                            AssistantThreadSubject.member_id == row.member_id,
                        )
                    )
                    if existing is None:
                        session.add(
                            AssistantThreadSubject(
                                family_id=row.family_id,
                                thread_id=row.id,
                                member_id=row.member_id,
                            )
                        )
                        changed = True
                invalidated += int(changed)
            await session.flush()
            value = {
                **discovered,
                "cursor": candidates[-1].id.hex if candidates else None,
                "scanned": discovered["scanned"] + len(rows),
                "invalidated": discovered["invalidated"] + invalidated,
            }
            later = (
                await session.scalar(
                    select(AssistantThread.id)
                    .where(AssistantThread.id > candidates[-1].id)
                    .limit(1)
                )
                if candidates
                else None
            )
            if later is None:
                # Incomplete unscoped content is intentionally retained unavailable.
                # Final safety ignores the cursor: no row may be promoted, and every
                # family-valid selected person must retain a cleanup dependency.
                valid_member = (
                    select(FamilyMember.id)
                    .where(
                        FamilyMember.id == AssistantThread.member_id,
                        FamilyMember.family_id == AssistantThread.family_id,
                    )
                    .exists()
                )
                subject = (
                    select(AssistantThreadSubject.id)
                    .where(
                        AssistantThreadSubject.thread_id == AssistantThread.id,
                        AssistantThreadSubject.family_id == AssistantThread.family_id,
                        AssistantThreadSubject.member_id == AssistantThread.member_id,
                    )
                    .exists()
                )
                remaining = await session.scalar(
                    select(AssistantThread.id)
                    .where(
                        or_(
                            AssistantThread.provenance_complete.is_(True),
                            and_(valid_member, ~subject),
                        )
                    )
                    .limit(1)
                )
                if remaining is None:
                    value.update(state="complete", stage="complete", cursor=None)
                else:
                    value["cursor"] = None
            checkpoint.value = value
            await session.commit()
            return _result(value), len(rows)
        except DBAPIError as exc:
            await session.rollback()
            if getattr(exc.orig, "sqlstate", None) == "55P03":
                return await _committed_result(busy=True, phase="assistant"), 0
            raise
