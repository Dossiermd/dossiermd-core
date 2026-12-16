"""Typed access to the secops rows in instance_settings.

Never read through `get_setting`: it turns every failure into None, and a transient error must
not read as "no tick ever". Each key has one writer, because a JSON row is last-writer-wins.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance_setting import InstanceSetting
from app.services.instance_settings import set_setting

_VERSION = 1
_UPDATED_BY = "secops"
_TICK = "secops_tick"
_NOTIFY = "secops_notify"
_DEADMAN = "secops_deadman"
_BASELINE = "secops_db_baseline"
_RESTORE = "secops_restore"
_KMS = "secops_kms_baseline"


async def _read(session: AsyncSession, key: str) -> dict[str, Any]:
    row = await session.get(InstanceSetting, key)
    return dict(row.value) if row is not None else {}


async def _write(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
    await set_setting(session, key, {**value, "version": _VERSION}, updated_by=_UPDATED_BY)


async def read_tick(session: AsyncSession) -> dict[str, Any]:
    return await _read(session, _TICK)


async def write_tick(session: AsyncSession, value: dict[str, Any]) -> None:
    await _write(session, _TICK, value)


async def read_notify(session: AsyncSession) -> dict[str, Any]:
    return await _read(session, _NOTIFY)


async def write_notify(session: AsyncSession, value: dict[str, Any]) -> None:
    await _write(session, _NOTIFY, value)


async def read_deadman(session: AsyncSession) -> dict[str, Any]:
    return await _read(session, _DEADMAN)


async def write_deadman(session: AsyncSession, value: dict[str, Any]) -> None:
    await _write(session, _DEADMAN, value)


async def read_baseline(session: AsyncSession) -> dict[str, Any]:
    return await _read(session, _BASELINE)


async def write_baseline(session: AsyncSession, value: dict[str, Any]) -> None:
    await _write(session, _BASELINE, value)


async def read_restore(session: AsyncSession) -> dict[str, Any]:
    return await _read(session, _RESTORE)


async def write_restore(session: AsyncSession, value: dict[str, Any]) -> None:
    await _write(session, _RESTORE, value)


async def read_kms(session: AsyncSession) -> dict[str, Any]:
    # Database write is the attacker this row's alarm exists for, so a value that is no object
    # reads as no row and re-alerts. It must never stop the tick.
    row = await session.get(InstanceSetting, _KMS)
    return dict(row.value) if row is not None and isinstance(row.value, Mapping) else {}


async def write_kms(session: AsyncSession, value: dict[str, Any]) -> None:
    await _write(session, _KMS, value)


async def read_feed(session: AsyncSession, name: str) -> dict[str, Any]:
    return await _read(session, f"secops_feed_{name}")


async def write_feed(session: AsyncSession, name: str, value: dict[str, Any]) -> None:
    await _write(session, f"secops_feed_{name}", value)
