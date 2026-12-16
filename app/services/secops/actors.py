"""Who performed a response action, so one service layer serves the console and the CLI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.models.audit import ActorType


@dataclass(frozen=True)
class Actor:
    actor_type: ActorType
    actor_id: str
    admin_id: UUID | None
    # "rescue": the account's own mailed rescue link.
    via: Literal["console", "cli", "rescue"]


def console_actor(admin_id: UUID) -> Actor:
    return Actor(ActorType.admin, str(admin_id), admin_id, "console")


CLI_ACTOR = Actor(ActorType.worker, "cli", None, "cli")
