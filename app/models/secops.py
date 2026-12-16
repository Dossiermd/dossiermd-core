from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    LargeBinary,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey

EVENT_CATEGORIES = ("account", "data", "operator", "platform")
ROUTE_CLASSES = ("auth", "public_link", "family_read", "family_write", "api_v1", "admin", "other")
THREAT_TAGS = ("feodo", "drop")
SEVERITIES = ("low", "medium", "high", "critical")
RULE_CATEGORIES = ("ato", "exfil", "database", "operator", "platform")
RULE_MODES = ("shadow", "live")
ALERT_STATES = ("open", "acknowledged", "suppressed", "resolved")
ENTITY_TYPES = (
    "account",
    "subject",
    "network",
    "coarse",
    "token",
    "family",
    "operator",
    "instance",
)
DISPOSITIONS = (
    "contained",
    "benign",
    "duplicate",
    "expected_change",
    "false_positive",
    "no_action",
)
ACTIONS_TAKEN = (
    "blocked_network",
    "secured_account",
    "revoked_token",
    "deactivated_account",
    "contacted_user",
    "rotated_secret",
    "escalated",
)
CHECKS_PERFORMED = (
    "reviewed_signins",
    "reviewed_devices",
    "reviewed_tokens",
    "reviewed_audit",
    "contacted_user",
    "checked_backups",
    "checked_provider",
)
BREACH_ASSESSMENTS = ("not_a_breach", "suspected", "confirmed")
NOTIFY_STATES = ("none", "pending", "sent", "uncertain", "undelivered")
MUTE_REASONS = ("known_test", "noisy_rule", "planned_maintenance", "false_positive_pattern")
MUTE_END_REASONS = ("lifted", "expired", "creator_removed")
BLOCK_LEVELS = ("network", "coarse")
BLOCK_VIA = ("console", "cli")
ACTOR_TYPES = ("user", "admin", "worker", "system")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


def _partial(condition: str) -> dict[str, Any]:
    return {"postgresql_where": text(condition), "sqlite_where": text(condition)}


class SecopsEvent(Base):
    """One coalesced signal. Bucket leads the key so inserts stay clustered."""

    __tablename__ = "secops_events"

    bucket: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    dedupe_key: Mapped[bytes] = mapped_column(LargeBinary(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(48))
    category: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    admin_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    subject_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32), default=None)
    network_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32), default=None)
    coarse_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32), default=None)
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32), default=None)
    target_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32), default=None)
    route_class: Mapped[str | None] = mapped_column(String(16), default=None)
    threat_tag: Mapped[str | None] = mapped_column(String(8), default=None)
    attrs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    count: Mapped[int] = mapped_column(BigInteger, default=1)
    first_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    key_id: Mapped[str] = mapped_column(String(16))
    source_audit_id: Mapped[uuid.UUID | None] = mapped_column(default=None)

    __table_args__ = (
        CheckConstraint(
            "user_id IS NULL OR subject_hash IS NULL", name="ck_secops_events_principal"
        ),
        CheckConstraint(_in("category", EVENT_CATEGORIES), name="ck_secops_events_category"),
        CheckConstraint(
            "route_class IS NULL OR " + _in("route_class", ROUTE_CLASSES),
            name="ck_secops_events_route_class",
        ),
        CheckConstraint(
            "threat_tag IS NULL OR " + _in("threat_tag", THREAT_TAGS),
            name="ck_secops_events_threat_tag",
        ),
        Index("ix_secops_events_kind_bucket", "kind", "bucket"),
        Index(
            "ix_secops_events_user_bucket", "user_id", "bucket", **_partial("user_id IS NOT NULL")
        ),
        Index(
            "ix_secops_events_admin_bucket",
            "admin_id",
            "bucket",
            **_partial("admin_id IS NOT NULL"),
        ),
        Index(
            "ix_secops_events_network_bucket",
            "network_hash",
            "bucket",
            **_partial("network_hash IS NOT NULL"),
        ),
        Index(
            "ix_secops_events_coarse_bucket",
            "coarse_hash",
            "bucket",
            **_partial("coarse_hash IS NOT NULL"),
        ),
        Index(
            "ix_secops_events_token_bucket",
            "token_hash",
            "bucket",
            **_partial("token_hash IS NOT NULL"),
        ),
        Index("ix_secops_events_subject", "subject_hash", **_partial("subject_hash IS NOT NULL")),
        Index(
            "uq_secops_events_source_audit",
            "source_audit_id",
            unique=True,
            **_partial("source_audit_id IS NOT NULL"),
        ),
        {"postgresql_with": {"fillfactor": 70, "autovacuum_vacuum_scale_factor": 0.01}},
    )


class SecopsAlert(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "secops_alerts"

    rule_id: Mapped[str] = mapped_column(String(48))
    category: Mapped[str] = mapped_column(String(16))
    severity: Mapped[str] = mapped_column(String(8))
    mode: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(12), default="open")
    entity_type: Mapped[str] = mapped_column(String(12))
    entity_key: Mapped[str] = mapped_column(String(80))
    occurrences: Mapped[int] = mapped_column(BigInteger, default=1)
    first_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    # Closed keys only: observed, threshold, window_seconds.
    evidence: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    assignee_admin_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    disposition: Mapped[str | None] = mapped_column(String(16), default=None)
    actions_taken: Mapped[list[str]] = mapped_column(JSON, default=list)
    checks_performed: Mapped[list[str]] = mapped_column(JSON, default=list)
    external_ref: Mapped[str | None] = mapped_column(String(64), default=None)
    breach_assessment: Mapped[str | None] = mapped_column(String(16), default=None)
    breach_aware_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    notify_state: Mapped[str] = mapped_column(String(12), default="none")
    notified_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    notified_severity: Mapped[str | None] = mapped_column(String(8), default=None)
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    resolved_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    entity_cleared_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    key_id: Mapped[str] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(_in("severity", SEVERITIES), name="ck_secops_alerts_severity"),
        CheckConstraint(_in("category", RULE_CATEGORIES), name="ck_secops_alerts_category"),
        CheckConstraint(_in("mode", RULE_MODES), name="ck_secops_alerts_mode"),
        CheckConstraint(_in("state", ALERT_STATES), name="ck_secops_alerts_state"),
        CheckConstraint(_in("entity_type", ENTITY_TYPES), name="ck_secops_alerts_entity_type"),
        CheckConstraint(_in("notify_state", NOTIFY_STATES), name="ck_secops_alerts_notify_state"),
        CheckConstraint(
            "disposition IS NULL OR " + _in("disposition", DISPOSITIONS),
            name="ck_secops_alerts_disposition",
        ),
        CheckConstraint(
            "breach_assessment IS NULL OR " + _in("breach_assessment", BREACH_ASSESSMENTS),
            name="ck_secops_alerts_breach",
        ),
        CheckConstraint(
            "notified_severity IS NULL OR " + _in("notified_severity", SEVERITIES),
            name="ck_secops_alerts_notified_severity",
        ),
        Index(
            "uq_secops_alerts_active",
            "rule_id",
            "entity_type",
            "entity_key",
            unique=True,
            **_partial("state IN ('open', 'acknowledged', 'suppressed')"),
        ),
        Index("ix_secops_alerts_state_severity", "state", "severity", "last_seen_at"),
        Index("ix_secops_alerts_entity", "entity_type", "entity_key"),
        Index(
            "ix_secops_alerts_rule_resolved", "rule_id", "entity_type", "entity_key", "resolved_at"
        ),
        Index("ix_secops_alerts_notify", "notify_state", **_partial("notify_state = 'pending'")),
    )


class SecopsMute(UUIDPrimaryKey, Base):
    __tablename__ = "secops_mutes"

    rule_id: Mapped[str] = mapped_column(String(48))
    entity_type: Mapped[str | None] = mapped_column(String(12), default=None)
    entity_key: Mapped[str | None] = mapped_column(String(80), default=None)
    reason: Mapped[str] = mapped_column(String(24))
    created_by_admin_id: Mapped[uuid.UUID] = mapped_column()
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    end_reason: Mapped[str | None] = mapped_column(String(16), default=None)
    mac: Mapped[bytes] = mapped_column(LargeBinary(32))
    key_id: Mapped[str] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(_in("reason", MUTE_REASONS), name="ck_secops_mutes_reason"),
        CheckConstraint(
            "end_reason IS NULL OR " + _in("end_reason", MUTE_END_REASONS),
            name="ck_secops_mutes_end_reason",
        ),
        CheckConstraint(
            "(entity_type IS NULL) = (entity_key IS NULL)", name="ck_secops_mutes_entity"
        ),
        CheckConstraint(
            "entity_type IS NULL OR " + _in("entity_type", ENTITY_TYPES),
            name="ck_secops_mutes_entity_type",
        ),
        Index("ix_secops_mutes_active", "rule_id", "expires_at", **_partial("ended_at IS NULL")),
    )


class SecopsBlock(UUIDPrimaryKey, Base):
    __tablename__ = "secops_blocks"

    level: Mapped[str] = mapped_column(String(8))
    network_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    alert_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    created_via: Mapped[str] = mapped_column(String(8))
    created_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    lifted_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    lifted_by_admin_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    mac: Mapped[bytes] = mapped_column(LargeBinary(32))
    key_id: Mapped[str] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(_in("level", BLOCK_LEVELS), name="ck_secops_blocks_level"),
        CheckConstraint(_in("created_via", BLOCK_VIA), name="ck_secops_blocks_via"),
        Index("ix_secops_blocks_active", "expires_at", **_partial("lifted_at IS NULL")),
    )


class SecopsUnwrapHourly(Base):
    """Decrypting requests per actor per hour, as absolute values."""

    __tablename__ = "secops_unwrap_hourly"

    hour: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    actor_type: Mapped[str] = mapped_column(String(8), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    # A family UUID, or the literal "none".
    scope_ref: Mapped[str] = mapped_column(String(36), primary_key=True)
    requests: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_secops_unwrap_actor_type"),
        Index("ix_secops_unwrap_actor_hour", "actor_id", "hour"),
    )
