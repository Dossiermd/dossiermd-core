"""Security emails that wait to be sent.

A row is written in the transaction of the change it reports and deleted once the mail server
has answered, or once it is too old (``_drop_expired``). It holds a kind, an address and a few
display facts: never a code, a link, a token or a text. Texts live in
``app/services/security_mail.py``, and the secret of a "this wasn't me" link is made when the
email leaves.

Account authentication state: excluded from backup and the portable archive, cascaded by login
deletion.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKey


class QueuedEmail(UUIDPrimaryKey, Base):
    __tablename__ = "email_outbox"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(40))
    # The address at the time of the change: a takeover that then changes the account's address
    # must not receive the warning in the owner's place.
    recipient: Mapped[str] = mapped_column(String(320))
    # Which mail this is, for the mail budget and against a second copy.
    dedupe_id: Mapped[str] = mapped_column(String(200))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    first_tried_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    next_attempt_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)
