"""Family unit (tenant), its members, and invitations.

A *family unit* is the unit of tenancy and the unit of encryption — each has its
own data-encryption key. A **single user is just a family unit of one**: there
is no separate "solo" entity. This uniformity is deliberate — single users and multi-person families
behave
identically and interconnect identically.

Two kinds of "together", kept distinct:

* **Co-membership** (this module): several login :class:`User` accounts manage
  the *same* unit via :class:`Membership` (e.g. spouses on one household). They
  share that unit's key. An :class:`Invitation` is how a new co-member is added.
* **Connection** (future module): *separate*
  units link into a graph to share hereditary information with consent. Connected
  units do NOT share keys.

A :class:`FamilyMember` is a tracked *person* (may have no login — e.g. a
child). The member whose ``user_id`` is set and ``is_self`` is true is the login
owner's own person record — their node in the health tree.
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.models.document import ScanStatus
from app.security.field_aad import field_aad


class Role(str, enum.Enum):
    owner = "owner"
    admin = "admin"
    member = "member"
    viewer = "viewer"


class JournalVisibility(str, enum.Enum):
    """Who may READ a person's daily journal.

    A diary is private to its author by default — not even the unit owner may open it.
    Only the author may share it, and sharing grants **read** only: nobody writes in
    someone else's journal.

    This is an *authorization* control layered on the existing family-DEK model, NOT
    per-user encryption — anyone holding the family recovery phrase can still read every
    entry by restoring a backup. Say that plainly in any UI copy.
    """

    private = "private"  # default — the linked login only (or a caregiver while unclaimed)
    family = "family"  # opt-in — any co-member with family access may read


class BiologicalSex(str, enum.Enum):
    """Sex at birth — medically relevant (e.g. X-linked inheritance). Optional."""

    female = "female"
    male = "male"
    intersex = "intersex"
    unknown = "unknown"


class InvitationStatus(str, enum.Enum):
    pending = "pending"
    accepted = "accepted"
    revoked = "revoked"


class Family(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "families"

    name: Mapped[str] = mapped_column(String(200))
    # True for the personal unit auto-created at registration (a unit of one).
    is_personal: Mapped[bool] = mapped_column(Boolean, default=False)

    # Set by the synchronous erasure access cut (app/services/erasure/cut.py); the worker
    # sweep deletes the row afterwards. Tier-0.
    erasure_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # --- Quotas / plan limits (NULL == unlimited) ---------------------------
    # Stamped from settings at creation; a hosted deployment sets per-plan limits,
    # self-hosting leaves them NULL (unlimited). See app/services/quota.py.
    member_seats: Mapped[int | None] = mapped_column(Integer, default=None)
    # Cap on login accounts (Memberships) that may join this family; NULL == unlimited.
    # Distinct from member_seats: a "user" is a login, a "member" is any tracked person.
    user_seats: Mapped[int | None] = mapped_column(Integer, default=None)
    storage_quota_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)

    # Preferred medical coding system for this unit's conditions/allergies
    # (icd10 | snomed | none). Tier-0; drives which catalog the picker uses.
    preferred_taxonomy: Mapped[str] = mapped_column(String(20), default="icd10")

    # Preferred unit system for *food/nutrition* measurements (metric | imperial),
    # separate from body-measurement units (height/weight, which are device-local).
    # Tier-0; affects how the nutrition UI shows/enters serving sizes (g↔oz, ml↔fl oz).
    nutrition_units: Mapped[str] = mapped_column(
        String(10), default="metric", server_default="metric"
    )

    # When true, new records/documents default to "Keep private" (Tier-2: never
    # processed by agents, never auto-shared). Just pre-fills the create forms;
    # the user can still flip it per item. Tier-0.
    default_private: Mapped[bool] = mapped_column(Boolean, default=False)

    # When true (the default), the calendar hides past reminder occurrences
    # (measurement / supplement nudges) so it stays forward-looking. A display
    # preference; Tier-0. Toggled in Settings → Calendar.
    hide_past_reminders: Mapped[bool] = mapped_column(Boolean, default=True)
    # When true, a weekly caregiver-digest email nudges the unit owner if anyone needs a
    # check-in (counts only, no PHI — a link back to the caregiver overview). Off by default;
    # toggled in Settings. Tier-0.
    caregiver_digest_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )

    # Weekly "what changed" digest email. `/digest` was in-app only, so it could never pull
    # anyone back — this is the outbound half. Counts only, no PHI, and a link to the page.
    # Off by default: unsolicited email is the wrong default for a privacy-first product,
    # so it is an explicit opt-in in Settings. Tier-0.
    digest_email_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )

    memberships: Mapped[list[Membership]] = relationship(
        back_populates="family", cascade="all, delete-orphan"
    )
    people: Mapped[list[FamilyMember]] = relationship(
        back_populates="family", cascade="all, delete-orphan"
    )


class Membership(UUIDPrimaryKey, Timestamps, Base):
    """Links a login account (User) to a Family with a role."""

    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "family_id", name="uq_user_family"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Indexed: "logins of this family" (user-seat counts, membership enumeration) filters
    # family_id, which the leading-user_id uq_user_family constraint doesn't cover.
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.member)
    pending_role: Mapped[Role | None] = mapped_column(Enum(Role), nullable=True)

    @validates("role")
    def _clear_pending_role(self, _key: str, value: Role) -> Role:
        # Explicit owner handoffs resolve the invitation's waiting role; automatic
        # closure promotions exclude pending invitations.
        if value != Role.viewer:
            self.pending_role = None
        return value

    family: Mapped[Family] = relationship(back_populates="memberships")


class FamilyMember(UUIDPrimaryKey, Timestamps, Base):
    """A person whose medical history is tracked (not necessarily a login user)."""

    __tablename__ = "family_members"
    __table_args__ = (
        # Quota meters logical bytes; a size can never be credit.
        CheckConstraint("photo_size_bytes >= 0", name="ck_family_members_photo_size_nonnegative"),
        # The malware-scan sweep reads only pending photos.
        Index(
            "ix_family_members_photo_scan_pending",
            "updated_at",
            sqlite_where=text("photo_scan_status = 'pending'"),
            postgresql_where=text("photo_scan_status = 'pending'"),
        ),
    )

    # Indexed: nearly every read filters family_id (member enumeration, dashboard, tree).
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Optional link to a login account. Set on the owner's own "self" record so a
    # user can be located in the health tree; null for tracked relatives/children.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None, index=True
    )
    is_self: Mapped[bool] = mapped_column(Boolean, default=False)

    # Set by the synchronous erasure access cut (app/services/erasure/cut.py); the worker
    # sweep deletes the row afterwards. Tier-0.
    erasure_requested_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    # Display name is Tier-0 operational metadata (plaintext) so members are
    # listable without unwrapping the family key. Sensitive details live in
    # encrypted MedicalRecord fields.
    display_name: Mapped[str] = mapped_column(String(200))
    display_name_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    relationship_label: Mapped[str | None] = mapped_column(String(100), default=None)

    # Optional demographics, useful for the health tree and inheritance reasoning.
    # A non-login relative (e.g. a grandparent) is recorded just like anyone else.
    sex: Mapped[BiologicalSex | None] = mapped_column(Enum(BiologicalSex), default=None)
    birth_year: Mapped[int | None] = mapped_column(Integer, default=None)
    # Full date of birth (optional) — drives age-in-months precision for pediatric growth
    # charts. birth_year remains for relatives where only the year is known.
    birth_date: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    is_deceased: Mapped[bool] = mapped_column(Boolean, default=False)
    # Date of passing (optional; meaningful with is_deceased). Drives the "1941–2025"
    # profile line and reminder silencing for deceased members.
    deceased_on: Mapped[datetime.date | None] = mapped_column(Date, default=None)
    # Whether deceased_on is a best guess (mirrors MedicalRecord.occurred_on_approximate);
    # the clients render a leading "~" on an approximate date of passing.
    deceased_on_approximate: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # ABO/Rh blood group ("O+", "AB−", …). Tier-0 like sex/birth_year — a
    # low-sensitivity demographic whose whole point (the emergency/ICE card)
    # is availability without a key.
    blood_type: Mapped[str | None] = mapped_column(String(8), default=None)
    # Preferred nightly sleep target in minutes (240-840). Tier-0 preference; NULL = the
    # 8-hour default every sleep screen falls back to.
    sleep_target_min: Mapped[int | None] = mapped_column(Integer, default=None)

    # Who may READ this person's journal. Tier-0 operational (a policy flag, not content).
    # Private by default; only the author — or, while the person is unclaimed, a caregiver
    # — may change it. Every journal read path MUST resolve access through the single
    # `app.services.journal.require_journal_access` chokepoint rather than re-checking
    # this inline.
    journal_visibility: Mapped[JournalVisibility] = mapped_column(
        Enum(JournalVisibility, native_enum=False, length=16),
        default=JournalVisibility.private,
        server_default=JournalVisibility.private.value,
    )
    # The login this person's JOURNAL belongs to. Stamped the first time a login is linked
    # (user_id NULL -> U) and NEVER cleared when that login is detached (membership removal,
    # move-out, account close+remove, or users' ON DELETE SET NULL) — except that a detached
    # person with NO journal entries is released (journal.release_unused_journal). Deliberately
    # NOT a ForeignKey: an FK would SET NULL on account deletion and silently hand the diary to
    # caregivers. Tier-0 policy metadata, like journal_visibility. Never serialized;
    # clients see only `journal_sealed`. Excluded from the encrypted backup (login links are
    # not part of a family backup).
    journal_author_user_id: Mapped[uuid.UUID | None] = mapped_column(default=None)

    # --- Profile photo -------------------------------------------------------
    # `has_photo` + `photo_content_type` are Tier-0 (so the UI knows to show an
    # avatar without unwrapping the key). The image itself is Tier-1: AES-GCM
    # encrypted under the family DEK and `deferred` so it never loads on normal
    # member queries — only when explicitly fetched through the crypto boundary.
    has_photo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Malware-scan state of the photo (NULL while there is no photo).
    photo_scan_status: Mapped[ScanStatus | None] = mapped_column(
        Enum(ScanStatus, native_enum=False, length=16), default=None
    )
    photo_content_type: Mapped[str | None] = mapped_column(String(80), default=None)
    photo_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None, deferred=True)
    # Pluggable blob storage (app/services/blobstore.py): on the "fs" backend the encrypted
    # photo lives in a file (photo_storage_ref) and photo_ciphertext stays NULL; "db" (default)
    # keeps it in the column above. photo_size_bytes is the plaintext image size, stored so the
    # photo counts toward the storage quota regardless of backend (the ciphertext column is empty
    # under "fs"). All Tier-0 (a location + a byte count, not content).
    photo_storage_backend: Mapped[str] = mapped_column(
        String(20), default="db", server_default="db"
    )
    photo_storage_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    photo_size_bytes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    family: Mapped[Family] = relationship(back_populates="people")

    @validates("user_id")
    def _stamp_journal_author(self, _key: str, value: uuid.UUID | None) -> uuid.UUID | None:
        # Correct by default: every present and future claim path (create_unit's self row,
        # invite accept, claim-self, move-out's new self, demo seed) stamps the author. An
        # explicit journal_author_user_id set earlier (claim_journal_for) is never overwritten.
        if value is not None and self.journal_author_user_id is None:
            self.journal_author_user_id = value
        return value

    @property
    def journal_sealed(self) -> bool:
        """The journal's author is not this person's current login — nobody may open it."""
        return (
            self.journal_author_user_id is not None and self.user_id != self.journal_author_user_id
        )

    def photo_aad(self, column: str) -> bytes:
        """Bind the encrypted photo to this specific person."""
        return field_aad("member-photo", self.id, column)

    def aad_context(self, column: str) -> bytes:
        """Bind encrypted member metadata (display_name) to this specific person."""
        return field_aad("member", self.id, column)


class Invitation(UUIDPrimaryKey, Timestamps, Base):
    """A pending invite to become a co-member of a unit.

    When ``member_id`` is set, accepting also *claims* that managed person record:
    the accepting user is linked to it (``FamilyMember.user_id``), turning a
    managed person (e.g. a spouse you added) into someone who logs in and manages
    their own data — without losing any history already recorded for them.

    ``kind`` distinguishes that from the *opposite* offer: a ``graduation`` invite
    lets a **managed** person (no login) set up their OWN independent account and
    take their health record with them — accepting runs a move-out into a fresh
    family rather than joining this one (see ``app/services/moveout.py``).
    """

    __tablename__ = "invitations"

    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"))
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    email: Mapped[str] = mapped_column(String(320), index=True)
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.member)
    # Optional person record this invite lets the invitee claim.
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), default=None
    )
    # "join" (co-membership, the default) | "graduation" (leave with your own account).
    # A plain string, not a PG enum — this list is expected to grow.
    kind: Mapped[str] = mapped_column(String(20), default="join", server_default="join")
    # Graduation only: the move-out options the initiator chose, carried on the invite so
    # accepting applies exactly what was offered. NULL / true == the move-out defaults.
    moveout_retention: Mapped[str | None] = mapped_column(String(20), default=None)
    moveout_connect: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # The link a resend replaced: it works until the relay accepts the new link's mail, and
    # never past its own original expiry. Every use still needs a pending ``status``.
    previous_token: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, default=None
    )
    previous_expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    status: Mapped[InvitationStatus] = mapped_column(
        Enum(InvitationStatus), default=InvitationStatus.pending
    )
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    # TNO v3 Teen Graduation: key bundle wrapped under HKDF(gk, "dm-grad-wrap-v1|" + id).
    wrapped_graduation_bundle: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # Graduation only: this link's own X-Wing public key (1,216 B) and the server MAC over it
    # (32 B). Entries stored for this person without the family's keys are sealed to it too, so
    # the link opens them (``vault_batches.graduation_wrap``). Its seed is only in the bundle.
    graduation_key: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
