"""Patient AI-assistant connector (MCP) credentials: clients, grants and tokens.

``mcp_clients`` are OAuth client registrations (dynamic registration or a client ID metadata
document). ``mcp_grants`` are one patient × family × client (or a manual connector token when
``client_id`` is null) with scope ``read`` or ``write`` (read + write). ``mcp_tokens`` holds the
connector tokens (``dmc_``) and the OAuth access (``dma_``) and refresh (``dmr_``) tokens, stored
as SHA-256 digests like personal access tokens; ``family_id`` sits on the token so the erasure
family cut finds it (``app/services/erasure/sweep.py capability_tables``). All Tier-0
credentials: excluded from backups and portable archives, deleted with the login (grants cascade
on ``users``) or the family. Revocation follows the PAT rule, never ``User.token_version``.
Created by the baseline migration.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey

MCP_CLIENT_KINDS = ("dcr", "cimd")
MCP_GRANT_SCOPES = ("read", "write")
MCP_TOKEN_KINDS = ("connector", "access", "refresh")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class McpClient(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "mcp_clients"

    # Opaque for dynamic registration; the metadata document URL for CIMD.
    client_id: Mapped[str] = mapped_column(String(255), unique=True)
    kind: Mapped[str] = mapped_column(String(8))
    # Self-declared by the client; the consent page shows redirect_host beside it.
    client_name: Mapped[str] = mapped_column(String(120))
    redirect_uris: Mapped[list[str]] = mapped_column(JSON, default=list)
    redirect_host: Mapped[str] = mapped_column(String(255))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    __table_args__ = (CheckConstraint(_in("kind", MCP_CLIENT_KINDS), name="ck_mcp_clients_kind"),)


class McpGrant(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "mcp_grants"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Null: a manual connector token minted in Settings → AI assistants.
    client_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("mcp_clients.id", ondelete="CASCADE"), default=None
    )
    name: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(8))
    # The host of the redirect URI this grant was consented for: where its codes and tokens
    # go. A client may register several hosts, so the client row's first one says nothing
    # about this grant. Null for a manual connector token.
    redirect_host: Mapped[str | None] = mapped_column(String(255), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    __table_args__ = (CheckConstraint(_in("scope", MCP_GRANT_SCOPES), name="ck_mcp_grants_scope"),)


class McpToken(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "mcp_tokens"

    grant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("mcp_grants.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(8))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    last_four: Mapped[str] = mapped_column(String(4))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # The sign-in an access or refresh token descends from: a code exchange starts a chain and
    # every rotation stays on it. Null for a connector token.
    chain_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    # Refresh rotation: the token that replaced this one (no FK: deleting either never touches
    # the other).
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(default=None)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # TNO v3 HKDF wrap of DK_Standard under this token's raw secret (never DK_Private).
    wrapped_dk_standard: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    __table_args__ = (CheckConstraint(_in("kind", MCP_TOKEN_KINDS), name="ck_mcp_tokens_kind"),)
