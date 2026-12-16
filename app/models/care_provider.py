"""Care team directory — doctors, clinics, pharmacies, dentists.

The privacy-critical field is NOT the phone number: a provider's *specialty*
("oncologist", "psychiatrist", "GUM clinic") — and often the practice *name* —
is a condition-class discriminator, and unlike other Tier-0 kinds it would
annotate a person's whole record set. So **everything except timestamps and the
family/member scoping is Tier-1**: `{name, specialty, phone, email, address,
notes}` ride one encrypted payload, and all grouping/filtering happens
client-side over the decrypted list.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, LargeBinary, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class CareProvider(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "care_providers"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_care_providers_history", "family_id", "created_at", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Optional: the person this provider mainly treats (NULL = the whole family —
    # a GP practice or pharmacy). Tier-0 scoping only.
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), index=True, default=None
    )

    # --- Tier 1: everything about the provider ------------------------------
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("care_provider", self.id, column)


class CareProviderRecordLink(UUIDPrimaryKey, Timestamps, Base):
    """Optionally ties a provider to the condition(s) they treat (the
    ``RecordDocumentLink`` shape). Tier-0: both sides are opaque ids — the
    association alone reveals nothing without the key, and it's what lets a
    future surface answer "who do I see about this condition?"."""

    __tablename__ = "care_provider_record_links"
    __table_args__ = (UniqueConstraint("provider_id", "record_id", name="uq_care_provider_record"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("care_providers.id", ondelete="CASCADE"), index=True
    )
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("medical_records.id", ondelete="CASCADE"), index=True
    )
