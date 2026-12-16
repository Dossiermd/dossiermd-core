"""WebAuthn / passkey credentials.

One row per registered authenticator (phone, laptop, security key) for a patient `User`.
We store the credential's public key + a signature counter (replay defence); the private key
never leaves the user's device. `credential_id` is the base64url id the browser returns, used
to look the credential up during authentication.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class WebauthnCredential(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "webauthn_credentials"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # base64url credential id (what the browser sends on assertion) — unique lookup key.
    credential_id: Mapped[str] = mapped_column(String(512), unique=True, index=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # COSE public key
    sign_count: Mapped[int] = mapped_column(Integer, default=0)
    transports: Mapped[str | None] = mapped_column(String(128), default=None)  # CSV
    name: Mapped[str] = mapped_column(String(100), default="Passkey")
    last_used_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
