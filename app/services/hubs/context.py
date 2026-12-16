"""Per-request resolver state. Lives for ONE request — nothing here
is cached across requests (there is no server-side caching of resolver output)."""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.hubs import TileDetail, TileResult
from app.security.envelope import FamilyCipher
from app.security.principal import Principal

Mode = Literal["app", "egress", "archive"]


class TileError(Exception):
    """A tile-level outcome other than ok — becomes that tile's envelope, never a 500."""

    def __init__(
        self,
        status: str,
        reason: str | None = None,
        *,
        have: int | None = None,
        need: int | None = None,
        excluded: int | None = None,
    ) -> None:
        super().__init__(f"{status}:{reason}")
        self.status = status
        self.reason = reason
        self.detail = (
            TileDetail(have=have, need=need, excluded=excluded)
            if have is not None or need is not None or excluded is not None
            else None
        )


class DecryptBudget:
    """Rows one request may decrypt (Settings.hub_decrypt_budget). Charged BEFORE decrypting."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def charge(self, rows: int) -> None:
        if self.used + rows > self.limit:
            raise TileError("unavailable", "too_much_data")
        self.used += rows


@dataclass
class ResolveContext:
    session: AsyncSession
    family_id: uuid.UUID
    member_id: uuid.UUID
    cipher: FamilyCipher
    principal: Principal
    tz: ZoneInfo
    now: datetime.datetime
    mode: Mode
    journal_readable: bool
    budget: DecryptBudget
    record_id: uuid.UUID | None = None
    # The account whose Measurements-page units the tiles are SHOWN in (hubs/display.py);
    # None = canonical (egress: a share link and print).
    display: Any = None
    memo: dict[Any, Any] = field(default_factory=dict)

    @property
    def today(self) -> datetime.date:
        return self.now.astimezone(self.tz).date()

    def local_date(self, at: datetime.datetime) -> datetime.date:
        if at.tzinfo is None:
            at = at.replace(tzinfo=datetime.UTC)
        return at.astimezone(self.tz).date()

    def local_noon(self, day: datetime.date) -> datetime.datetime:
        return datetime.datetime.combine(day, datetime.time(12), tzinfo=self.tz).astimezone(
            datetime.UTC
        )


def envelope(
    tile: Any, win: Any, status: str, reason: str | None = None, detail: Any = None, **data: Any
) -> TileResult:
    return TileResult(
        tile_id=tile.id,
        kind=tile.kind,
        status=status,
        reason=reason,
        detail=detail,
        window=win.resolved(),
        **data,
    )
