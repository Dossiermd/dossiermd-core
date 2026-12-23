"""Login accounts."""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class User(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "date_style IS NULL OR date_style IN ('auto', 'dmy', 'mdy', 'ymd', 'long')",
            name="ck_users_date_style",
        ),
        CheckConstraint(
            "time_style IS NULL OR time_style IN ('auto', 'h12', 'h24')",
            name="ck_users_time_style",
        ),
    )

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    # When the current `email` was proven (code or link), or grandfathered by an earlier migration.
    # NULL = never proven: invite-created accounts until verified, or verification is off.
    # Every write to `email` sets this in the same transaction.
    email_verified_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    password_hash: Mapped[str] = mapped_column(String(255), default="", server_default="")
    # TNO OPAQUE (RFC 9807) registration record + per-user X-Wing & Ed25519 keys.
    opaque_record: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    opaque_cred_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    has_secret_key: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    pub_user_kem: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    pub_user_sign: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    wrapped_user_keys: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    wrapped_vk_journal: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # A zero-knowledge reset waiting out its 72-hour hold, or the one-time grant a released
    # recovery escrow leaves (hashed). Either the next credential in full (record, public keys,
    # wrapped private keys, family-key wraps), bound to its ``password_reset_holds`` row, or
    # ``{"kind": "grant", ...}``. Nothing above changes until the hold releases; cancelling the
    # hold clears this and leaves the current credential and wraps untouched. Never serialized.
    staged_credential: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), default=None
    )
    # Recovery-service holds the api has let go of whose end the recovery service has not
    # acknowledged yet: ``[{hold_id, op: "cancel"|"complete", reason}]``, sent after the
    # commit and retried by a minute cron (``app/services/recovery_hold_cancels.py``). Hold
    # ids and fixed reasons only. Never serialized.
    pending_hsm_cancels: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True), default=None
    )
    # Family-key wraps this login still has from BEFORE its last zero-knowledge reset: sealed to
    # the replaced public key, so the current credential cannot open them. A reset never
    # deletes a wrap it does not replace; it lists the ones it kept here as
    # ``{family_id, key_epoch, digest, at}`` (``at``: the day of the reset) so reads report
    # those families as waiting for a member to share the key. An entry stops applying once
    # its row is rewritten.
    rekeyed_family_wraps: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True), default=None
    )
    display_name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Bumped on password change / reset / account close so all previously-issued
    # access & refresh JWTs (which carry the value as a `tv` claim) stop validating —
    # the stateless-JWT revocation signal (see app/security/tokens.py + app/deps.py).
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Site-level operator (the admin panel), distinct from per-family Role.
    # Bootstrapped from DM_SUPERUSER_EMAILS or the `grant-admin` CLI.
    # NOTE: kept for legacy/data, but the admin console now authenticates against the
    # separate ``admin_users`` realm (see app/models/admin_user.py), not this flag.
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False)
    # The shared read-only demo login: every non-GET/HEAD/OPTIONS
    # request is denied at the auth choke point (app/deps.py), and login/request-reset
    # reject it — tokens are minted only via the public POST /auth/demo-session.
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Self-declared country (ISO-3166 alpha-2, e.g. "DE"). Optional, set in profile
    # settings. Drives geolocation-based feature-flag targeting — no IP inspection.
    country: Mapped[str | None] = mapped_column(String(2), default=None)
    # Signup-only attestations: existing accounts remain NULL, never backfilled or gated.
    # Save the exact wording as well as policy versions so later copy changes cannot alter
    # what this account holder agreed to. These are account records, not health records.
    age_confirmed_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    age_confirmed_minimum_age: Mapped[int | None] = mapped_column(Integer, default=None)
    age_statement: Mapped[str | None] = mapped_column(Text, default=None)
    terms_accepted_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    terms_version: Mapped[str | None] = mapped_column(String(20), default=None)
    privacy_version: Mapped[str | None] = mapped_column(String(20), default=None)
    terms_statement: Mapped[str | None] = mapped_column(Text, default=None)
    health_data_consent_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    health_consent_version: Mapped[str | None] = mapped_column(String(20), default=None)
    health_consent_statement: Mapped[str | None] = mapped_column(Text, default=None)
    # Preferred IANA timezone (e.g. "Europe/London"). Optional account default the clients
    # use to display dates/times consistently across devices; null = device-local.
    timezone: Mapped[str | None] = mapped_column(String(64), default=None)
    # Account presentation preferences; NULL is legacy Automatic. New signups set auto.
    date_style: Mapped[str | None] = mapped_column(String(4), default=None)
    time_style: Mapped[str | None] = mapped_column(String(4), default=None)
    # Preferred temperature unit for display/entry ("c" or "f"). Drives basal body
    # temperature (cycle) + the default temperature-metric unit. Null = default to °C.
    temperature_unit: Mapped[str | None] = mapped_column(String(1), default=None)
    # Preferred measurement unit system ("metric" or "imperial") — the default unit shown
    # when logging body measurements (weight/height/glucose/…). Synced across the user's
    # devices. Null = default to metric.
    unit_system: Mapped[str | None] = mapped_column(String(10), default=None)
    # Coarse location cell ("lat,lon" rounded to ~0.5° / ~55 km) for weather-based trigger
    # analysis. Deliberately NOT a precise home coordinate (that re-identifies home). Opt-in;
    # empty = no weather features. Fetched-for shared weather is non-PHI (see models/weather.py).
    location_cell: Mapped[str | None] = mapped_column(String(32), default=None)
    # Feature keys the user has chosen to hide from their own nav (a personal
    # preference, e.g. hiding the "cycle" page). Synced across the user's devices.
    # Distinct from operator feature flags: the client shows a feature iff the
    # operator flag resolves on AND the key is not in this list — hiding never
    # gates the backend (the data/endpoints stay reachable), only the UI.
    hidden_features: Mapped[list] = mapped_column(JSON, default=list)
    # Starred condition hubs (MedicalRecord ids) — per-user quick-access list surfaced in
    # the nav (synced across devices like hidden_features).
    favorite_hubs: Mapped[list] = mapped_column(JSON, default=list)
    # First-run onboarding progress, synced across the user's devices. A dict of
    # {key: "done" | "skipped"} where key is "welcome" (the app-level wizard) or a
    # page key (e.g. "nutrition", "medications", "measurements", "people", "records").
    # Absent key = not started. Distinguishing "skipped" from absent is why this is
    # server-synced rather than device-local. PATCH /me merges keys (never replaces).
    onboarding: Mapped[dict] = mapped_column(JSON, default=dict)
    # What the user said they want from the app, picked at the end of the welcome wizard:
    # a list from the closed set condition / family / documents / everyday, deduped, in that
    # fixed order. Distinct from ``onboarding`` (done/skipped keys). PATCH /me replaces the
    # whole list; unknown ids are dropped.
    goals: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    # --- Optional TOTP two-factor auth ---
    # The base32 secret, KMS-wrapped + base64 at rest (AAD-bound to the user). Set while
    # enrolling; only enforced once `totp_enabled` is true.
    totp_secret: Mapped[str | None] = mapped_column(String(255), default=None)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # When TOTP went on; NULL for accounts enrolled before this column. An account rescue
    # turns off a factor enabled in the last 24 hours.
    totp_enabled_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # A setup in progress, kept apart from the active factor: KMS-wrapped like
    # totp_secret, valid for 10 minutes from totp_pending_created_at and never silently
    # reset on read. 0201 adds the columns empty.
    totp_pending_secret: Mapped[str | None] = mapped_column(String(255), default=None)
    totp_pending_created_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # JSON list of SHA-256-hashed one-time recovery codes (consumed as used).
    totp_recovery: Mapped[str | None] = mapped_column(String(2000), default=None)
    totp_recovery_generation: Mapped[uuid.UUID | None] = mapped_column(default=None)
    totp_recovery_acknowledged_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # When the user acknowledged the one-time "informational only, not medical advice / not a
    # medical device" notice. Null = not yet acknowledged → clients show a blocking notice on
    # first authenticated load. Set via PATCH /me {acknowledge_disclaimer: true}.
    disclaimer_acknowledged_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # When this user consented to meal photos being sent to an EXTERNAL AI provider for
    # nutrition estimation, and the consent-copy version they saw. Null = not consented →
    # the photo estimate 409s while the effective provider is external. Recorded per acting
    # USER, not per unit: a family-scoped grant would let one member authorise transmitting
    # photographs of every other member (including managed children) to a third party.
    # Withdrawable (both columns clear). The general
    # consent record should eventually absorb this.
    ai_photo_consent_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    ai_photo_consent_version: Mapped[str | None] = mapped_column(String(20), default=None)
