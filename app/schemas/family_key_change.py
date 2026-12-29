"""Bodies of ``/families/{family_id}/key-change``."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas import PasskeyReauthRequest


class KeyChangeMemberCopy(BaseModel):
    user_id: uuid.UUID
    sealed_to: str = Field(
        max_length=64, description="SHA-256 of the member's public key that the copy is sealed to."
    )
    wrapped_vk: str = Field(max_length=2048, repr=False)
    signature: str = Field(max_length=128, repr=False)


class FamilyKeyChangeIn(PasskeyReauthRequest):
    """What the owner's device made: new keys, and a copy of them for each member who holds the
    current ones. Binary values are base64url without padding."""

    password: str = Field(default="", max_length=1024, repr=False)
    totp_code: str | None = Field(default=None, min_length=4, max_length=64, repr=False)
    attempt_id: uuid.UUID = Field(
        description="Made by the device. Sending the same one again returns that attempt."
    )
    new_keys: str = Field(
        max_length=4096,
        repr=False,
        description=(
            "The full new key bundle for the next key epoch, sealed as an `X-Vault-Grant` "
            "value for this same request."
        ),
    )
    new_pub_vault_sig: str = Field(max_length=128, repr=False)
    new_pub_vault_private_sig: str = Field(max_length=128, repr=False)
    member_copies: list[KeyChangeMemberCopy] = Field(min_length=1, max_length=200)
    recovery_wrapped: str = Field(
        max_length=512, repr=False, description="The new keys under the new recovery phrase."
    )
    recovery_hsm_wrapped: str | None = Field(
        default=None,
        max_length=2048,
        repr=False,
        description="The new 72-hour recovery copy. Without it the family has none afterwards.",
    )


class FamilyKeyChangeAttempt(BaseModel):
    attempt_id: uuid.UUID
    status: Literal["pending", "running", "done", "failed"]
    status_at: datetime
    error: str | None = Field(
        default=None,
        description=(
            "Why it failed: `busy`, `expired`, `owner_changed`, `members_changed`, "
            "`keys_changed`, `entries_unreadable` or `failed`. The family keeps its old keys."
        ),
    )
    unreadable_days: int = Field(
        default=0,
        description=(
            "How many journal and cycle days were damaged and could not be opened, once the "
            "change is `done`. They are kept, still listed as damaged."
        ),
    )


class FamilyKeyChangeOut(BaseModel):
    recommended: bool = Field(
        description="Somebody who held the family's keys has left since the keys were made."
    )
    attempt: FamilyKeyChangeAttempt | None = Field(
        default=None, description="The latest attempt, by any owner."
    )
