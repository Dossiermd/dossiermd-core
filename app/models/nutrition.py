"""Nutrition / diet tracking — a food catalog, a per-person food diary, and goals.

The **diary** is health data: what a person ate and when. Like measurements, the
*when/which meal* is Tier-0 (so a day can be assembled without a key) and the food
name + nutrients are **Tier-1**, encrypted under the family DEK. The **catalog** is
reference data (common foods + a family's own custom foods) — Tier-0, searchable.

Provenance (``FoodEntry.source`` / ``confidence``) is Tier-0 so a day's data quality
can be summarised without a key. A **meal photo** (``MealPhoto``) is Tier-1 like the
diary payload: an image of someone's food is medical content and can incidentally
carry faces, a home or medication packaging.
"""

from __future__ import annotations

import datetime
import enum
import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class Meal(str, enum.Enum):
    breakfast = "breakfast"
    lunch = "lunch"
    dinner = "dinner"
    snack = "snack"


class FoodEntrySource(str, enum.Enum):
    """How a logged diary row's numbers were arrived at — Tier-0 provenance.

    Unrelated to ``FoodCatalogItem.source`` (custom|seed|off|usda) and to
    ``food_source_status.source``: those describe where a CATALOG row came from,
    this describes how a LOGGED entry was produced. Stored ``native_enum=False``
    (varchar) so new values never need a migration.
    """

    manual = "manual"  # typed by hand
    catalog = "catalog"  # picked from the food catalog
    barcode = "barcode"  # scanned / entered barcode
    preset = "preset"  # logged from a MealPreset
    text_estimate = "text_estimate"  # parsed from a typed/dictated description
    photo_estimate = "photo_estimate"  # estimated from a meal photo


# The nutrient fields a food carries (per serving for catalog, per logged amount for
# a diary entry). Kept in one place so the catalog columns and the diary payload agree.
NUTRIENTS = (
    # macros
    "calories",
    "protein_g",
    "carbs_g",
    "fat_g",
    "saturated_fat_g",
    "fiber_g",
    "sugar_g",
    "sodium_mg",
    "cholesterol_mg",
    "potassium_mg",
    # micros (vitamins + minerals) — food rows carry these only when the source DB has
    # them; supplements declare them directly. Units chosen to match common labels.
    "vitamin_a_ug",
    "vitamin_c_mg",
    "vitamin_d_iu",
    "vitamin_b12_ug",
    "folate_ug",
    "iron_mg",
    "calcium_mg",
    "magnesium_mg",
    "zinc_mg",
)

# The micronutrients added on top of the original macro set (migrations / forms).
MICRONUTRIENTS = (
    "vitamin_a_ug",
    "vitamin_c_mg",
    "vitamin_d_iu",
    "vitamin_b12_ug",
    "folate_ug",
    "iron_mg",
    "calcium_mg",
    "magnesium_mg",
    "zinc_mg",
)


class FoodCatalogItem(UUIDPrimaryKey, Timestamps, Base):
    """A food in the searchable catalog. ``family_id IS NULL`` = a global/common food
    (seeded); set = a family's own custom food. Tier-0 reference data."""

    __tablename__ = "food_catalog_items"
    # Bounded short-query suggestions walk curated rows in (name, id) order.
    __table_args__ = (
        Index(
            "ix_food_catalog_items_seed_suggest",
            "name",
            "id",
            sqlite_where=text("source = 'seed'"),
            postgresql_where=text("source = 'seed'"),
        ),
    )

    # NULL for global/common foods; a family id for that unit's custom foods.
    family_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), default=None, index=True
    )
    name: Mapped[str] = mapped_column(String(160), index=True)
    brand: Mapped[str | None] = mapped_column(String(120), default=None)
    # One serving: e.g. 1 "cup" / 100 "g" / 1 "medium". Imported foods use 100 g.
    serving_qty: Mapped[float] = mapped_column(Float, default=1.0)
    serving_unit: Mapped[str] = mapped_column(String(40), default="serving")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)  # curated/seed = trusted
    # Where this row came from: "custom" (family) | "seed" | "off" (Open Food Facts) |
    # "usda" (FoodData Central). Tier-0 reference data — all of it is public product info.
    source: Mapped[str] = mapped_column(String(20), default="custom", server_default="custom")
    # The source's own id (OFF code / USDA fdc_id) — dedups re-imports (upsert key).
    external_id: Mapped[str | None] = mapped_column(String(64), default=None)
    # Product barcode (EAN/UPC/GTIN) when known — drives barcode-scan lookup.
    barcode: Mapped[str | None] = mapped_column(String(32), default=None, index=True)
    # How many distinct people have scanned it on Open Food Facts (``unique_scans_n``); NULL
    # for every other source. Ranks search matches so a common word surfaces what people
    # actually buy, not whatever sorts first alphabetically.
    popularity: Mapped[int | None] = mapped_column(Integer, default=None)

    # Nutrients per serving.
    calories: Mapped[float] = mapped_column(Float, default=0.0)
    protein_g: Mapped[float] = mapped_column(Float, default=0.0)
    carbs_g: Mapped[float] = mapped_column(Float, default=0.0)
    fat_g: Mapped[float] = mapped_column(Float, default=0.0)
    saturated_fat_g: Mapped[float] = mapped_column(Float, default=0.0)
    fiber_g: Mapped[float] = mapped_column(Float, default=0.0)
    sugar_g: Mapped[float] = mapped_column(Float, default=0.0)
    sodium_mg: Mapped[float] = mapped_column(Float, default=0.0)
    cholesterol_mg: Mapped[float] = mapped_column(Float, default=0.0)
    potassium_mg: Mapped[float] = mapped_column(Float, default=0.0)
    # micronutrients (0 when the source DB doesn't carry them)
    vitamin_a_ug: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    vitamin_c_mg: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    vitamin_d_iu: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    vitamin_b12_ug: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    folate_ug: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    iron_mg: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    calcium_mg: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    magnesium_mg: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    zinc_mg: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")


class FoodSourceStatus(Timestamps, Base):
    """Tracks ingestion of an external food database (Open Food Facts / USDA) for the
    admin panel: counts, last bulk import + last daily-delta run, live progress, errors,
    and the schedule. One row per ``source``. Updated by the importer (CLI) + delta cron."""

    __tablename__ = "food_source_status"

    source: Mapped[str] = mapped_column(String(20), primary_key=True)  # "off" | "usda"
    status: Mapped[str] = mapped_column(String(20), default="idle")  # idle|running|ok|error
    schedule: Mapped[str | None] = mapped_column(String(120), default=None)  # human description
    running_progress: Mapped[int] = mapped_column(Integer, default=0)  # live #imported this run
    last_import_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_import_seen: Mapped[int] = mapped_column(Integer, default=0)
    last_import_imported: Mapped[int] = mapped_column(Integer, default=0)
    last_import_skipped: Mapped[int] = mapped_column(Integer, default=0)
    last_delta_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_delta_imported: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500), default=None)
    # Release tracking (app/services/catalog_releases.py): which release the
    # last import loaded, and the newest one the daily check found published.
    imported_release: Mapped[str | None] = mapped_column(String(40), default=None)
    latest_release: Mapped[str | None] = mapped_column(String(40), default=None)
    latest_release_url: Mapped[str | None] = mapped_column(String(1000), default=None)
    release_checked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    release_check_error: Mapped[str | None] = mapped_column(String(500), default=None)


class MealPhoto(UUIDPrimaryKey, Timestamps, Base):
    """A photograph of a meal, kept so an estimated diary row stays reviewable.

    Tier-1: a picture of a person's food is medical content, and can incidentally
    carry faces, a home interior or medication packaging — so it is AES-GCM
    encrypted under the family DEK, AAD-bound to this row, and only ever read
    through ``open_family_cipher``. One photo, N ``FoodEntry`` rows (a plate becomes
    several diary lines), which is why it is its own table rather than columns on
    the entry.

    Stored bytes are always the sanitiser's output: EXIF-stripped, downscaled to
    <=1024px and re-encoded JPEG.
    """

    __tablename__ = "meal_photos"
    # Quota meters logical bytes; a size can never be credit.
    __table_args__ = (
        CheckConstraint("image_size_bytes >= 0", name="ck_meal_photos_image_size_nonnegative"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    logged_on: Mapped[datetime.date] = mapped_column(Date)
    meal: Mapped[Meal] = mapped_column(Enum(Meal, native_enum=False, length=20), default=Meal.snack)
    # Always "image/jpeg" — set from what the sandbox actually produced, NEVER from the
    # request header and NEVER from archive JSON. A column only so a future non-JPEG
    # re-encode path has somewhere to record itself.
    image_content_type: Mapped[str] = mapped_column(
        String(80), default="image/jpeg", server_default="image/jpeg"
    )
    # The image itself: encrypted, and ``deferred`` so it never loads on a normal query.
    image_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None, deferred=True)
    # Pluggable blob storage (app/services/blobstore.py): on a non-"db" backend the
    # ciphertext lives in the object store under image_storage_ref and the column is NULL.
    # image_size_bytes is the STORED (post-sanitise) size, so the quota meters what we keep
    # regardless of backend. The `image_`-prefixed names are essential: the DEK-rotation
    # drift guards in tests/test_scaling_crypto.py match on `_ciphertext` /
    # `_storage_backend` suffixes.
    image_storage_backend: Mapped[str] = mapped_column(
        String(20), default="db", server_default="db"
    )
    image_storage_ref: Mapped[str | None] = mapped_column(String(200), default=None)
    image_size_bytes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # The login that uploaded the photo: external estimation needs
    # THIS login's AI-photo consent. NULL = unknown (older rows, restores, imports, demo), and
    # an unknown uploader's photo never goes to an external provider. Tier-0, never exported.
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None, index=True
    )

    def aad_context(self, column: str) -> bytes:
        """Bind the encrypted image to this specific photo row."""
        return field_aad("meal-photo", self.id, column)


class FoodEntry(UUIDPrimaryKey, Timestamps, Base):
    """One logged food in a person's diary, on a day, in a meal. Nutrients (already
    scaled to the logged amount) + the food name are Tier-1 in ``payload_ciphertext``."""

    __tablename__ = "food_entries"
    # History pages read (family_id, date, id) newest first.
    __table_args__ = (Index("ix_food_entries_history", "family_id", "logged_on", "id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    logged_on: Mapped[datetime.date] = mapped_column(Date, index=True)
    meal: Mapped[Meal] = mapped_column(Enum(Meal, native_enum=False, length=20), default=Meal.snack)
    # Sort within a meal.
    position: Mapped[int] = mapped_column(Integer, default=0)

    # How this row's numbers were arrived at, and (estimates only) how sure we are.
    # Tier-0 so a day's data quality can be summarised without unwrapping a key.
    source: Mapped[FoodEntrySource] = mapped_column(
        Enum(FoodEntrySource, native_enum=False, length=20),
        default=FoodEntrySource.manual,
        server_default="manual",
    )
    # NULL for every non-estimate source; rule-based (never model-reported) otherwise.
    confidence: Mapped[float | None] = mapped_column(Float, default=None)
    # The plate this row was estimated from, when there was one. SET NULL: deleting the
    # photo must not delete the diary.
    meal_photo_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("meal_photos.id", ondelete="SET NULL"), default=None, index=True
    )

    # JSON {name, brand, quantity, serving_unit, <NUTRIENTS...>} — already scaled to
    # the eaten amount, so daily totals are a plain sum after decryption.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    def aad_context(self, column: str) -> bytes:
        return field_aad("food_entry", self.id, column)


class NutritionGoal(UUIDPrimaryKey, Timestamps, Base):
    """A person's daily targets. Tier-0 (low-sensitivity targets). One per member."""

    __tablename__ = "nutrition_goals"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), unique=True, index=True
    )
    calorie_target: Mapped[int] = mapped_column(Integer, default=2000)
    protein_g: Mapped[int] = mapped_column(Integer, default=100)
    carbs_g: Mapped[int] = mapped_column(Integer, default=250)
    fat_g: Mapped[int] = mapped_column(Integer, default=67)
    # Daily hydration target in millilitres (unit-agnostic storage, like a water reading;
    # the client shows/enters it in ml or fl oz per the family's nutrition_units). 0 = no target.
    water_target_ml: Mapped[int] = mapped_column(Integer, default=2000, server_default="2000")
    # Daily-reference-intake preset id ("" = derive from the user's country) + per-person
    # overrides (nutrient key -> value). Resolution: override ?? preset ?? built-in default.
    dri_preset: Mapped[str] = mapped_column(String(20), default="", server_default="")
    nutrient_targets: Mapped[dict] = mapped_column(JSON, default=dict)
    # Custom meal slots for people who don't do the default 3 meals + snack (e.g. a baby's
    # feeds, intermittent fasting). NULL/empty = the default meals. An ordered list of names.
    meals: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)


class MealPreset(UUIDPrimaryKey, Timestamps, Base):
    """A reusable, user-defined meal with set macros — "save what I eat all the time and
    log it again in one tap". Tier-0, like a custom catalog food (it's a *template*, not a
    diary record); logging one creates an encrypted FoodEntry. Family-scoped (any member
    can log it); ``member_id`` notes who created it."""

    __tablename__ = "meal_presets"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None, index=True
    )
    name: Mapped[str] = mapped_column(String(160))
    meal: Mapped[Meal] = mapped_column(Enum(Meal, native_enum=False, length=20), default=Meal.snack)
    # Optional free text of what's in it ("2 eggs, toast, coffee") — a memory aid.
    items: Mapped[str | None] = mapped_column(String(500), default=None)
    # Defined macros keyed by NUTRIENTS (calories, protein_g, …). Tier-0 template data.
    nutrients: Mapped[dict] = mapped_column(JSON, default=dict)
