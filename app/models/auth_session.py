"""Dormant rotating-auth state; credentials and operation IDs persist only as digests."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    column,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from app.models.base import Base, UUIDPrimaryKey


class _AcceptedHashesValid(FunctionElement[bool]):
    type = Boolean()
    inherit_cache = True


@compiles(_AcceptedHashesValid)
def _accepted_hashes_valid(element: _AcceptedHashesValid, compiler: SQLCompiler, **kw: Any) -> str:
    value = compiler.process(element.clauses, **kw)
    return (
        f"CASE WHEN json_type({value}) = 'array' "
        f"THEN json_array_length({value}) <= 32 ELSE false END"
    )


@compiles(_AcceptedHashesValid, "postgresql")
def _pg_accepted_hashes_valid(
    element: _AcceptedHashesValid, compiler: SQLCompiler, **kw: Any
) -> str:
    value = compiler.process(element.clauses, **kw)
    return (
        f"CASE WHEN jsonb_typeof({value}) = 'array' "
        f"THEN jsonb_array_length({value}) <= 32 ELSE false END"
    )


class BrowserAuthContext(UUIDPrimaryKey, Base):
    __tablename__ = "browser_auth_contexts"

    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    epoch: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String)
    last_operation_id_hash: Mapped[str | None] = mapped_column(String(64))
    last_operation_kind: Mapped[str | None] = mapped_column(String)
    last_operation_result_epoch: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("epoch >= 0", name="ck_browser_context_epoch"),
        CheckConstraint("last_operation_result_epoch >= 0", name="ck_browser_context_result_epoch"),
        CheckConstraint(
            "state IN ('reserved', 'active', 'signed_out')", name="ck_browser_context_state"
        ),
    )


class AuthSession(UUIDPrimaryKey, Base):
    __tablename__ = "auth_sessions"

    realm: Mapped[str] = mapped_column(String)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    admin_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_devices.id", ondelete="CASCADE"), index=True
    )
    device_epoch: Mapped[int | None] = mapped_column(BigInteger)
    admin_install_hash: Mapped[str | None] = mapped_column(String(64))
    token_version: Mapped[int] = mapped_column(Integer)
    issuer: Mapped[str] = mapped_column(String)
    audience: Mapped[str] = mapped_column(String)
    deployment_epoch: Mapped[uuid.UUID] = mapped_column()
    transport: Mapped[str] = mapped_column(String)
    browser_context_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("browser_auth_contexts.id", ondelete="CASCADE")
    )
    browser_epoch: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    current_generation: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revocation_reason: Mapped[str | None] = mapped_column(String)
    reuse_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A change that ends every session and whose answer may be lost (ADR-0074, ADR-0076), on the
    # chain that asked for it. The hash alone: the client gave that change up. With a replacement:
    # it committed, and the envelope holds the replacement's first refresh credential, sealed
    # under the change ID.
    change_id_hash: Mapped[str | None] = mapped_column(String(64))
    replacement_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="SET NULL"), index=True
    )
    change_envelope: Mapped[bytes | None] = mapped_column(LargeBinary)

    __table_args__ = (
        CheckConstraint("realm IN ('user', 'admin')", name="ck_auth_session_realm"),
        CheckConstraint(
            "(realm = 'user' AND user_id IS NOT NULL AND admin_user_id IS NULL) OR "
            "(realm = 'admin' AND admin_user_id IS NOT NULL AND user_id IS NULL)",
            name="ck_auth_session_principal",
        ),
        CheckConstraint(
            "(realm = 'user' AND device_id IS NOT NULL AND device_epoch IS NOT NULL "
            "AND admin_install_hash IS NULL) OR (realm = 'admin' AND device_id IS NULL "
            "AND device_epoch IS NULL AND admin_install_hash IS NOT NULL)",
            name="ck_auth_session_device",
        ),
        CheckConstraint("transport IN ('native', 'browser')", name="ck_auth_session_transport"),
        CheckConstraint(
            "(transport = 'browser' AND browser_context_id IS NOT NULL "
            "AND browser_epoch IS NOT NULL) "
            "OR (transport = 'native' AND browser_context_id IS NULL AND browser_epoch IS NULL)",
            name="ck_auth_session_browser",
        ),
        CheckConstraint("device_epoch >= 0", name="ck_auth_session_device_epoch"),
        CheckConstraint("browser_epoch >= 0", name="ck_auth_session_browser_epoch"),
        CheckConstraint("current_generation >= 0", name="ck_auth_session_generation"),
        CheckConstraint("idle_expires_at <= absolute_expires_at", name="ck_auth_session_idle"),
        CheckConstraint("absolute_expires_at >= created_at", name="ck_auth_session_absolute"),
        UniqueConstraint("device_id", "device_epoch", name="uq_auth_session_device_epoch"),
    )


class RefreshCredential(UUIDPrimaryKey, Base):
    __tablename__ = "refresh_credentials"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="CASCADE"), index=True
    )
    generation: Mapped[int] = mapped_column(BigInteger)
    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id_hash: Mapped[str | None] = mapped_column(String(64))
    successor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("refresh_credentials.id", ondelete="SET NULL")
    )
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_envelope: Mapped[bytes | None] = mapped_column(LargeBinary)
    accepted_request_id_hashes: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )

    __table_args__ = (
        CheckConstraint("generation >= 0", name="ck_refresh_credential_generation"),
        CheckConstraint(
            _AcceptedHashesValid(column("accepted_request_id_hashes")),
            name="ck_refresh_credential_accepted_limit",
        ),
        UniqueConstraint("session_id", "generation", name="uq_refresh_credential_generation"),
    )


class LegacyRefreshExchange(UUIDPrimaryKey, Base):
    __tablename__ = "legacy_refresh_exchanges"

    secret_hash: Mapped[str] = mapped_column(String(64), unique=True)
    realm: Mapped[str] = mapped_column(String)
    issuer: Mapped[str] = mapped_column(String)
    source_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("auth_sessions.id", ondelete="SET NULL")
    )
    exchanged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_devices.id", ondelete="SET NULL")
    )
    device_epoch: Mapped[int | None] = mapped_column(BigInteger)
    token_version: Mapped[int] = mapped_column(Integer)
    transport: Mapped[str] = mapped_column(String)
    browser_context_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("browser_auth_contexts.id", ondelete="SET NULL")
    )
    browser_epoch: Mapped[int | None] = mapped_column(BigInteger)
    admin_install_hash: Mapped[str | None] = mapped_column(String(64))
    accepted_request_id_hashes: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_envelope: Mapped[bytes | None] = mapped_column(LargeBinary)

    __table_args__ = (
        CheckConstraint("realm IN ('user', 'admin')", name="ck_legacy_exchange_realm"),
        CheckConstraint("transport IN ('native', 'browser')", name="ck_legacy_exchange_transport"),
        CheckConstraint("device_epoch >= 0", name="ck_legacy_exchange_device_epoch"),
        CheckConstraint("browser_epoch >= 0", name="ck_legacy_exchange_browser_epoch"),
        CheckConstraint(
            _AcceptedHashesValid(column("accepted_request_id_hashes")),
            name="ck_legacy_exchange_accepted_limit",
        ),
    )


class TotpUsedStep(Base):
    __tablename__ = "totp_used_steps"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    factor_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    timestep: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    consumed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
