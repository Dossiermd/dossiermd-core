"""Signed-in devices (sessions) for patient logins.

One row per (user, install): the client mints a random install id once, keeps it
OUTSIDE token storage (it must survive logout), and presents it as ``X-Device-Id``
on every request. Login/refresh upsert the row; the device's row id rides the
access/refresh JWTs and SSE tickets as a ``did`` claim, giving immediate per-device
revocation on access requests, refresh and SSE authentication. Open streams re-check
on heartbeats and user-scoped ``devices`` events.

A login whose device row is NEW (or who sent no device id at all — old clients,
scripts, or an attacker stripping the header) triggers the new-sign-in alert email
plus a user-scoped ``security`` bell notification (app/services/security_alerts.py).

Tier-0, user-scoped (no family_id): a session registry is account metadata, not
family health data — like ``personal_access_tokens`` it stays out of the family
backup. ``last_ip`` is the last address seen at token issuance only (never
per-request), shown on the Settings → Security devices list and deleted with the
row. Audit rows carry their own request address (app/audit/context.py).
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class UserDevice(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "user_devices"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # The client-generated opaque install id (validated ``[A-Za-z0-9_-]{8,64}``).
    # Random, not derived from hardware — carries no fingerprinting surface.
    client_device_id: Mapped[str] = mapped_column(String(64))
    # Friendly display label: the client's optional X-Device-Name (e.g. "Pixel 8",
    # "Chrome on Linux"), else derived from platform/user-agent at first sight.
    label: Mapped[str] = mapped_column(String(120), default="Unknown device")
    # Platform hint from X-Client ("web" | "android" | "ios"), when sent.
    platform: Mapped[str | None] = mapped_column(String(10), default=None)
    last_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    last_ip: Mapped[str | None] = mapped_column(String(64), default=None)
    ip_source: Mapped[str | None] = mapped_column(String(16), default=None)
    os_name: Mapped[str | None] = mapped_column(String(32), default=None)
    browser_name: Mapped[str | None] = mapped_column(String(32), default=None)
    # Set = signed out (by the user from the devices list, or via sign-out-everywhere).
    # Access, refresh and SSE reject a revoked (or deleted) device immediately.
    # A later password login on the same install clears it.
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # A revoked row that signed in again: the new-device hold counts from here, while
    # ``created_at`` stays the first-seen date people read on the devices list.
    reactivated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    auth_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    legacy_refresh_allowed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )

    __table_args__ = (UniqueConstraint("user_id", "client_device_id", name="uq_user_device"),)
