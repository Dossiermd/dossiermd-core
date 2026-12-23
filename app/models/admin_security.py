"""Operator-only factor, ceremony and session-assurance state.

Separate from the patient realm by construction: every row keys on ``admin_users`` and
none references a patient login, family or patient ``webauthn_credentials`` row. Secrets
(enrollment capabilities, step-up receipts) persist only as purpose-prefixed SHA-256
digests. Excluded from family backups and portable archives
(``app/backup/archive.py`` / ``app/export/portable.py``).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey

CHALLENGE_PURPOSES = (
    "signin",
    "enrollment",
    "step_up",
    "passkey_add",
    "phone_add",
    "phone_signin",
)
# A "phone" is the operator app's own device key (ADR-0084). It opens sessions without a password
# while its last password proof is recent, so nothing that asks for a passkey may accept one.
CREDENTIAL_KINDS = ("passkey", "phone")
# The purposes the stored CHECK constraints admit: the core's own (``STEP_UP_MIN_ROLE`` in
# ``app/services/admin_factors.py``) plus "agent_key", which only the hosted extension asks for
# (``Extension.step_up_purposes``). The value stays in the baseline constraint so that edition
# needs no migration of these core tables; a core server never issues or accepts it.
STEP_UP_PURPOSES = (
    "operator_manage",
    "operator_factor_reset",
    "retention_change",
    "audit_prune",
    "destructive",
    "security_response",
    "patient_erase",
    "agent_key",
    "own_password",
    "own_passkey_add",
    "own_passkey_remove",
    "own_phone_add",
)
_STEP_UP_SQL = ", ".join(f"'{value}'" for value in STEP_UP_PURPOSES)
_LIVE_CAPABILITY = "consumed_at IS NULL AND revoked_at IS NULL"


class AdminWebauthnCredential(UUIDPrimaryKey, Base):
    __tablename__ = "admin_webauthn_credentials"

    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    # The operator's own name for the passkey; the CLI enrollment keeps the default.
    label: Mapped[str] = mapped_column(String(64), default="Passkey", server_default="Passkey")
    # base64url credential id, unique within the operator realm only.
    credential_id: Mapped[str] = mapped_column(String(512), unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # COSE public key
    sign_count: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(8), default="passkey", server_default="passkey")
    # A phone's last password proof: the digest of the stored hash it was proven against, and when.
    password_fingerprint: Mapped[str | None] = mapped_column(String(64))
    password_proved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("sign_count >= 0", name="ck_admin_credential_count"),
        CheckConstraint(
            "(kind = 'passkey' AND password_fingerprint IS NULL AND password_proved_at IS NULL) OR "
            "(kind = 'phone' AND password_fingerprint IS NOT NULL "
            "AND password_proved_at IS NOT NULL)",
            name="ck_admin_credential_kind",
        ),
    )


class AdminEnrollmentCapability(UUIDPrimaryKey, Base):
    __tablename__ = "admin_enrollment_capabilities"

    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    # What the code adds: the first passkey ("enrollment", from the CLI) or a "phone".
    kind: Mapped[str] = mapped_column(String(16), default="enrollment", server_default="enrollment")
    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_version: Mapped[int] = mapped_column(Integer)
    deployment_epoch: Mapped[uuid.UUID] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("kind IN ('enrollment', 'phone')", name="ck_admin_capability_kind"),
        # One outstanding code per operator.
        Index(
            "uq_admin_enrollment_capability_live",
            "admin_user_id",
            unique=True,
            postgresql_where=text(_LIVE_CAPABILITY),
            sqlite_where=text(_LIVE_CAPABILITY),
        ),
    )


class AdminWebauthnChallenge(UUIDPrimaryKey, Base):
    __tablename__ = "admin_webauthn_challenges"

    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(16))
    challenge: Mapped[bytes] = mapped_column(LargeBinary)
    token_version: Mapped[int] = mapped_column(Integer)
    deployment_epoch: Mapped[uuid.UUID] = mapped_column()
    browser_context_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("browser_auth_contexts.id", ondelete="CASCADE"), index=True
    )
    context_epoch: Mapped[int] = mapped_column(BigInteger)
    rp_id: Mapped[str] = mapped_column(String(253))
    origin: Mapped[str] = mapped_column(String(512))
    # Digest of the stored password hash at password proof; rechecked under lock.
    password_fingerprint: Mapped[str | None] = mapped_column(String(64))
    capability_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_enrollment_capabilities.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True
    )
    # The one phone that may answer a "phone_signin" challenge.
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_webauthn_credentials.id", ondelete="CASCADE"), index=True
    )
    step_up_purpose: Mapped[str | None] = mapped_column(String(32))
    step_up_target: Mapped[str | None] = mapped_column(String(36))
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "purpose IN ('signin', 'enrollment', 'step_up', 'passkey_add', 'phone_add', "
            "'phone_signin')",
            name="ck_admin_challenge_purpose",
        ),
        CheckConstraint(
            "(purpose IN ('enrollment', 'phone_add') AND capability_id IS NOT NULL "
            "AND session_id IS NULL "
            "AND password_fingerprint IS NOT NULL AND step_up_purpose IS NULL "
            "AND step_up_target IS NULL) OR "
            "(purpose = 'signin' AND capability_id IS NULL AND session_id IS NULL "
            "AND password_fingerprint IS NOT NULL AND step_up_purpose IS NULL "
            "AND step_up_target IS NULL) OR "
            "(purpose = 'step_up' AND capability_id IS NULL AND session_id IS NOT NULL "
            "AND password_fingerprint IS NULL AND step_up_target IS NOT NULL "
            f"AND step_up_purpose IN ({_STEP_UP_SQL})) OR "
            "(purpose = 'passkey_add' AND capability_id IS NULL AND session_id IS NOT NULL "
            "AND password_fingerprint IS NULL AND step_up_purpose IS NULL "
            "AND step_up_target IS NULL) OR "
            "(purpose = 'phone_signin' AND capability_id IS NULL AND session_id IS NULL "
            "AND password_fingerprint IS NULL AND step_up_purpose IS NULL "
            "AND step_up_target IS NULL)",
            name="ck_admin_challenge_binding",
        ),
        CheckConstraint(
            "(credential_id IS NOT NULL) = (purpose = 'phone_signin')",
            name="ck_admin_challenge_credential",
        ),
        CheckConstraint(
            "failed_attempts >= 0 AND failed_attempts <= 5", name="ck_admin_challenge_attempts"
        ),
        CheckConstraint("context_epoch >= 0", name="ck_admin_challenge_epoch"),
    )


class AdminSessionAssurance(Base):
    __tablename__ = "admin_session_assurance"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    credential_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_webauthn_credentials.id", ondelete="CASCADE"), index=True
    )
    token_version: Mapped[int] = mapped_column(Integer)
    # Immutable: refresh never raises assurance; only a fresh UV sign-in creates a row.
    uv_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AdminStepUpReceipt(UUIDPrimaryKey, Base):
    __tablename__ = "admin_step_up_receipts"

    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True
    )
    browser_context_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("browser_auth_contexts.id", ondelete="CASCADE"), index=True
    )
    context_epoch: Mapped[int] = mapped_column(BigInteger)
    token_version: Mapped[int] = mapped_column(Integer)
    deployment_epoch: Mapped[uuid.UUID] = mapped_column()
    purpose: Mapped[str] = mapped_column(String(32))
    # A target UUID or the fixed "instance".
    target: Mapped[str] = mapped_column(String(36))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(f"purpose IN ({_STEP_UP_SQL})", name="ck_admin_receipt_purpose"),
        CheckConstraint("context_epoch >= 0", name="ck_admin_receipt_epoch"),
    )


class AdminSecurityNotice(UUIDPrimaryKey, Base):
    __tablename__ = "admin_security_notices"

    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE")
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="SET NULL"), index=True
    )
    event_key: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    mail_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_admin_security_notices_admin_created", "admin_user_id", "created_at"),
    )
