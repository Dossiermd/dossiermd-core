"""Daily journal — a private diary entry per person per day.

Distinct from the structured diaries (condition check-ins, episodes, the sleep
journal field): this is the general "how was today" record. Tiering mirrors
``Assessment``: Tier-0 is identity + ``entry_date`` (so streaks/heatmaps and the
"write your journal" reminder's doneness compute without a key); the content —
text, mood, tags — is Tier-1 JSON, AAD-bound to the row. **Journal entries never
appear in physician reports or shares** (the drug-use-notes privacy stance).
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Date, ForeignKey, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class JournalEntry(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "journal_entries"
    # One entry per person per day — the editor upserts today's entry in place.
    __table_args__ = (UniqueConstraint("member_id", "entry_date"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    entry_date: Mapped[datetime.date] = mapped_column(Date, index=True)
    # Tier-1 JSON: {text, mood (1-5 | null), tags: [str], record_ids: [uuid-str]}.
    # record_ids (linked conditions) live INSIDE the encrypted payload — not a cleartext
    # join table — because the association is as sensitive as the diary text itself.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("journal_entry", self.id, column)
