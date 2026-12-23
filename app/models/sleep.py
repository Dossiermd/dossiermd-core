"""Sleep tracking — one entry per night per person.

Like measurements, the *when* is Tier-0 (``night_of`` is plaintext so a series can
be ordered/charted without a key) and the **details are Tier-1** — bedtime, wake
time, perceived quality, awakenings, nocturia, latency, and the free-text journal
are encrypted together as JSON under the family DEK. Sensor-derived sleep (e.g. a
Health Connect ``SleepSession``) and self-reported morning check-ins share this row.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Date, Enum, ForeignKey, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.measurement import ObservationSource
from app.security.field_aad import field_aad


class SleepEntry(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "sleep_entries"

    # One night per person. Without this a double-tapped Save — or a wearable syncing a
    # night the user had already typed in — produced two rows for one calendar night, and
    # every average on the page double-weighted it. Tier-0, so it can be a real index.
    # (Naps would make this ``(member_id, night_of, seq)``; tracked as an issue.)
    __table_args__ = (UniqueConstraint("member_id", "night_of", name="uq_sleep_member_night"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )

    # --- Tier 0: series metadata (plaintext, indexable) ---------------------
    # The night this sleep is attributed to (the date you woke up). Orderable +
    # filterable without a key; one check-in per night is the norm.
    night_of: Mapped[datetime.date] = mapped_column(Date, index=True)
    source: Mapped[ObservationSource] = mapped_column(
        Enum(ObservationSource, native_enum=False, length=20), default=ObservationSource.manual
    )
    source_app: Mapped[str | None] = mapped_column(String(120), default=None)
    # The vendor's own date of a cloud-synced night the person moved to another one. None for
    # every other night. A sync then leaves the row alone. Undo and the
    # portable archive carry it; a hub never shows it.
    synced_night_of: Mapped[datetime.date | None] = mapped_column(Date, default=None)

    # --- Tier 1: encrypted details ------------------------------------------
    # JSON: {sleep_start, sleep_end, duration_min, duration_basis, legacy_duration_min,
    #        quality, awakenings, nocturia, latency_min, journal, tz_offset_min, stages}.
    # quality is 1–5 (perceived); times are ISO strings. in_bed_min is derived on read.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("sleep", self.id, column)
