"""Physician profile-report share links.

A time-boxed, unauthenticated capability to view selected parts of one person's
profile — e.g. a link you hand a clinician. Mirrors ``DocumentShareLink``: the
unguessable ``token`` is the credential; the link is inert once ``expires_at``
passes or it's revoked; every access is audited. ``sections`` is a CSV of which
parts to expose (``profile``/``records``/``measurements``/``labs``/``hereditary``/
``documents``); the report is assembled + decrypted through the crypto boundary.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class ProfileShareLink(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "profile_share_links"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Optional second factor: Argon2id hash of a short password (on by default). When set,
    # the public report viewer requires the password in addition to the token.
    # 255 fits the ~97-char Argon2 encoding (was 64 for SHA-256 hex).
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    # CSV of section keys to expose. Concrete since the doctor review (a migration materialized
    # the
    # old blank = "everything except cycle"); blank only on a hub-only link.
    sections: Mapped[str] = mapped_column(String(200), default="")
    # Server-owned selection provenance: "doctor-v1" only after a review; NULL = legacy.
    selection_policy_version: Mapped[str | None] = mapped_column(String(32), default=None)
    # Optional owner label for the link (management lists only; never in public meta).
    label: Mapped[str | None] = mapped_column(String(80), default=None)
    # Optional CSV of condition record ids — when set, the report is scoped to ONLY
    # those conditions: just those condition records + the documents linked to them.
    # The granular, more-private way to share ("show my doctor only my X").
    condition_ids: Mapped[str] = mapped_column(String(2000), default="", server_default="")
    # Tier-2 opt-in. Normal physician links leave this False, so Tier-2
    # (exclude_from_processing) records/documents are ALWAYS filtered out. Only a
    # break-glass release whose grant explicitly opted in mints a link with this True —
    # the single sanctioned path for private items to leave via a report link.
    include_tier2: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Lookback window (days) for the diary-style sections (nutrition/exercise/sleep).
    # NULL = each section's own default.
    window_days: Mapped[int | None] = mapped_column(Integer, default=None)
    # A shared hub: a hub UUID or a virtual "r:<record>:<n>" id —
    # never a condition key. NULL = an ordinary profile report.
    hub_ref: Mapped[str | None] = mapped_column(String(80), default=None)
    # Link-time presentation only; never grants authority or snapshots report contents.
    format_preferences: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), default=None
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    # SET NULL (not CASCADE) so closing/erasing the creator's account never destroys a
    # still-live link — the row just loses its provenance. Users are soft-deleted today, so
    # this only bites a future hard-delete / GDPR erasure path; the FK prevents a dangle then.
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_accessed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    # Device-sealed links (ADR-0061): ``sealing='v1'`` serves the envelope in ``blob_id``,
    # never a live assembly. A protected sealed link has no ``password_hash``: the recipient
    # proves the password with ``auth`` (``auth_verifier`` = SHA-256(auth), ``auth_salt`` is
    # the Argon2id salt). ``activated_at`` is set when the device activates the link; until
    # then its token is unusable and the link is not listed.
    sealing: Mapped[str | None] = mapped_column(String(8), default=None)
    blob_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    auth_salt: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    auth_verifier: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    activated_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class ReportTemplate(UUIDPrimaryKey, Timestamps, Base):
    """A SAVED report definition (person + sections + window) — the Reports builder's
    "save for reprinting" object, and what a ``ReportSchedule`` re-sends. Tier-0 like the
    other user templates (``MealPreset``/``WorkoutRoutine``): the definition reveals only
    which domains are tracked, never their content."""

    __tablename__ = "report_templates"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    # CSV of section keys — same encoding as ProfileShareLink; always concrete.
    sections: Mapped[str] = mapped_column(String(200), default="")
    window_days: Mapped[int | None] = mapped_column(Integer, default=None)
    # Server-owned: "doctor-v1" after a review, "legacy-safe-v1" for an older safe-only
    # definition, NULL otherwise (may not schedule without review).
    selection_policy_version: Mapped[str | None] = mapped_column(String(32), default=None)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )


class ReportSchedule(UUIDPrimaryKey, Timestamps, Base):
    """Automated re-send of a saved report on a cadence: each run mints a fresh
    password-protected ``ProfileShareLink`` from the template and EMAILS THE LINK (the
    report itself never rides the email) — see ``app/services/report_schedule.py`` and
    the ``send_report_schedules`` worker cron. The recipient address is Tier-0 plaintext
    (the ``Invitation.email`` precedent; the cron must know where to send without
    opening the crypto boundary)."""

    __tablename__ = "report_schedules"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("report_templates.id", ondelete="CASCADE"), index=True
    )
    recipient_email: Mapped[str] = mapped_column(String(320))
    # Validated device hints captured once, only for missing creator account fields.
    display_fallback: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), default=None
    )
    # One Argon2id password per schedule; legacy rows pause until the owner sets one.
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    cadence: Mapped[str] = mapped_column(String(16))  # weekly | fortnightly | monthly
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_run_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Observability for the schedules list: "sent" or a short error note from the last run.
    last_status: Mapped[str] = mapped_column(String(200), default="")
    # How many times the relay definitely refused the email of the run at next_run_at.
    delivery_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Device-sealed schedules (ADR-0061): the device's Argon2id salt and parameters, the
    # password verifier SHA-256(auth), and pw_root sealed under DK_Standard, which only
    # a member device can open. The server never sees the password.
    sealing: Mapped[str | None] = mapped_column(String(8), default=None)
    kdf_salt: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    kdf_params: Mapped[str | None] = mapped_column(String(32), default=None)
    auth_verifier: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    wrapped_schedule_key: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # When the current run first went unprepared (the 72-hour retry window).
    not_prepared_since: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
