"""Personal access tokens for the public developer API.

A token is a capability, like a document share link: only its SHA-256 hash is
stored (the raw value is shown once, at creation). All-Tier-0 — a credential +
metadata, no PHI — so these tables are excluded from the health-data backup
(app/backup/archive.py BACKUP_EXCLUDED_TABLES) and never ride the portable
archive.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class PersonalAccessToken(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "personal_access_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # The one family this token can act on — the /api/v1 surface
    # resolves scope from the token, never from a caller-supplied family id.
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # SHA-256 hex digest of the raw token — high-entropy (256-bit), so unlike the
    # human-typed share-link password this doesn't need a slow KDF (see share_link.py).
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Last 4 chars of the raw token, for "…a1b2" display in the mint UI's key list.
    last_four: Mapped[str] = mapped_column(String(4))
    # Granted scope strings (see app/services/api_scopes.py), e.g. ["measurements:read"].
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    # Downscopes any granted write scope to read-only regardless of the owner's role —
    # the safe default recommended for "pull my data into a dashboard" integrations.
    read_only: Mapped[bool] = mapped_column(Boolean, default=False)
    # Blind-ingest write-only token (no vault read key; enforced by column, never token prefix).
    write_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_used_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # TNO v3 single-token HKDF wrap of DK_Standard (NULL on write-only dmk_wo_; never DK_Private).
    wrapped_dk_standard: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)


class ApiUsageDaily(UUIDPrimaryKey, Timestamps, Base):
    """One row per (token, day): durable usage rollup for the Developer-page charts
    and the operator's instance-wide API panel. Fed by a nightly cron that flushes
    the day's Redis counters (app/services/api_key.py); never touches PHI."""

    __tablename__ = "api_usage_daily"

    key_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("personal_access_tokens.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[datetime.date] = mapped_column(index=True)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
