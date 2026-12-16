"""DIY condition hubs — one user-built dashboard layout per row.

Tier-0 is only WHO (family/member), WHICH condition record (an id), ordering and flags.
Everything that could name a condition, metric, medication or analyte — the title, the
template key, every tile — lives in ``payload_ciphertext`` (Tier-1, AAD ``hub:<id>``).
A template hub nobody customised has NO row: it is virtual (``r:<record>:<n>``) and is
expanded from ``app/services/hubs/templates.py`` on read.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, LargeBinary, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Hub(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "hubs"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # The linked condition — an id only; SET NULL so deleting the record keeps the layout.
    record_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("medical_records.id", ondelete="SET NULL"), index=True, default=None
    )
    # Permanent ancestry of this saved layout; unlinking never clears it.
    inherited_private: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # A dismissed template hub (a row exists only to remember the dismissal).
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # True once the layout diverges from its template.
    customized: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # Bumped on every write — optimistic concurrency for PUT (409 on mismatch).
    version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )

    # --- Tier 1: the HubPayload JSON (title, template_key, default_window, tiles) -------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("hub", self.id, column)
