"""Settings → AI assistants: connector tokens, hosted connections and the OAuth consent page.

The OAuth endpoints themselves answer raw JSON (RFC 6749 / 7591 / 8414 / 9728 shapes) and have no
response model here.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

McpScope = Literal["read", "write"]


class McpGrantOut(BaseModel):
    """One live connection: a connector token the patient minted, or one sign-in of a hosted
    assistant they approved (signing in again adds another). ``client_name`` is what the client
    declared about itself, so the clients show ``redirect_host`` beside it."""

    id: uuid.UUID
    family_id: uuid.UUID
    family_name: str
    name: str
    client_name: str | None
    redirect_host: str | None
    scope: McpScope
    kind: Literal["connector", "oauth"]
    created_at: datetime.datetime
    last_used_at: datetime.datetime | None
    # A connector token's own end; null for a hosted connection, which lives while it refreshes.
    expires_at: datetime.datetime | None


class McpOverviewOut(BaseModel):
    # The URL to paste into an assistant.
    endpoint_url: str
    grants: list[McpGrantOut]
    # False while the operator flag is off for every family of this login: the clients hide
    # the Settings entry.
    available: bool


class McpTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    scope: McpScope = "read"
    expires_in: Literal["30d", "90d", "365d"] = "90d"


class McpTokenCreatedOut(BaseModel):
    grant: McpGrantOut
    # Shown once; only its SHA-256 digest is stored.
    token: str


class McpAuthorizeFamilyOut(BaseModel):
    id: uuid.UUID
    name: str
    # False for a viewer: they can grant read only.
    can_write: bool
    # This login's live connections whose data already goes to ``redirect_host`` for this family.
    # Counted by host, because a client may register again for every sign-in. Approving adds one.
    existing_connections: int


class McpAuthorizeRequestOut(BaseModel):
    # Self-declared by the client: show it beside client_host / redirect_host, never alone.
    client_name: str
    # "registered": dynamic registration, an opaque id. "metadata_document": the client is
    # identified by an https URL, and client_host is who controls that identity.
    client_kind: Literal["registered", "metadata_document"]
    client_host: str | None
    redirect_host: str
    scope_requested: McpScope
    families: list[McpAuthorizeFamilyOut]


class McpAuthorizeDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: uuid.UUID
    scope: McpScope = "read"
    approve: bool


class McpAuthorizeRedirectOut(BaseModel):
    # Where the browser goes next: the client's verified redirect URI with ``code`` and
    # ``state``, or ``error=access_denied``.
    redirect_to: str
