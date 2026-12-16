"""Nutrition diary service — encrypted food entries, catalog search, goals.

Diary entries store the food name + nutrients (Tier-1) encrypted under the family
DEK; decrypted through the audited boundary so the client can total a day and chart
trends. The catalog (common + family-custom foods) is Tier-0 reference data.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid

from sqlalchemy import ColumnElement, case, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.nutrition import (
    NUTRIENTS,
    FoodCatalogItem,
    FoodEntry,
    FoodEntrySource,
    Meal,
    MealPreset,
    NutritionGoal,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.catalogue_budget import (
    LIKE_ESCAPE,
    catalogue_is_short,
    catalogue_statement_budget,
    literal_catalogue_query,
    suggestion_candidate_ids,
)
from app.services.history_pages import HistoryPage, history_scope, read_history_page
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT

# Default read window for the diary, mirroring the other Tier-1 lists (sleep 366, journal 90,
# triggers 180). Without it, omitting `start` decrypts the family's entire history.
DEFAULT_WINDOW_DAYS = 366


def _serialise(payload: dict) -> str:
    return json.dumps(payload)


def validate_provenance(source: FoodEntrySource, confidence: float | None) -> None:
    """One definition of the source/confidence rule, called by every write path.

    A confidence only means something for an estimate: rejecting it elsewhere keeps the
    "approx" analysis honest (a client cannot dress a hand-typed row up as a scored one).
    """
    estimate = source in (FoodEntrySource.text_estimate, FoodEntrySource.photo_estimate)
    if confidence is not None and not estimate:
        raise ValueError("confidence is only meaningful for an estimated entry")
    if confidence is not None and not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence must be between 0 and 1")


async def create_food_entry(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    meal: Meal,
    payload: dict,
    principal: Principal,
    source: FoodEntrySource = FoodEntrySource.manual,
    confidence: float | None = None,
    meal_photo_id: uuid.UUID | None = None,
) -> FoodEntry:
    # Next position within this person's meal that day (stable ordering).
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    pos = (
        await session.execute(
            select(func.coalesce(func.max(FoodEntry.position), -1) + 1).where(
                FoodEntry.member_id == member_id,
                FoodEntry.logged_on == logged_on,
                FoodEntry.meal == meal,
            )
        )
    ).scalar_one()
    validate_provenance(source, confidence)
    entry = FoodEntry(
        family_id=family_id,
        member_id=member_id,
        logged_on=logged_on,
        meal=meal,
        position=pos,
        # Tier-0 provenance: set on the row, outside the cipher block.
        source=source,
        confidence=confidence,
        meal_photo_id=meal_photo_id,
        payload_ciphertext=b"",
    )
    session.add(entry)
    await session.flush()
    async with open_family_cipher(session, family_id, principal, reason="log food") as cipher:
        entry.payload_ciphertext = cipher.encrypt_str(
            _serialise(payload), context=entry.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.food_create,
        family_id=family_id,
        resource=str(entry.id),
    )
    return entry


def decrypt_food(cipher: FamilyCipher, entry: FoodEntry) -> dict:
    if not entry.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(
            entry.payload_ciphertext, context=entry.aad_context("payload_ciphertext")
        )
    )


async def list_food_entries(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    start: datetime.date | None,
    end: datetime.date | None,
    principal: Principal,
    *,
    limit: int = HISTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
) -> HistoryPage[tuple[FoodEntry, dict]]:
    """One keyset page of the food diary, newest ``(logged_on, id)`` first; the
    page's rows are then presented in meal/position order within each day."""
    where = [FoodEntry.family_id == family_id]
    if member_id is not None:
        where.append(FoodEntry.member_id == member_id)
    if start is None:
        start = (end or datetime.date.today()) - datetime.timedelta(days=DEFAULT_WINDOW_DAYS)
    where.append(FoodEntry.logged_on >= start)
    if end is not None:
        where.append(FoodEntry.logged_on <= end)
    page = await read_history_page(
        session,
        model=FoodEntry,
        where=where,
        date_key=FoodEntry.logged_on,
        date_kind="date",
        scope=history_scope("food-entries", family_id, member=member_id, start=start, end=end),
        limit=limit,
        cursor=cursor,
        ciphertext=[FoodEntry.payload_ciphertext],
    )
    rows = sorted(
        page.items, key=lambda e: (-e.logged_on.toordinal(), str(e.meal), e.position or 0)
    )
    if not rows:
        return HistoryPage([], page.next_cursor)
    async with open_family_cipher(
        session, family_id, principal, reason="read food diary", for_write=False
    ) as cipher:
        # Decrypt off the event loop — a wide window is CPU-bound and would otherwise block
        # the API worker for the whole fetch (mirrors create_food_entries_bulk).
        payloads = await asyncio.to_thread(lambda: [decrypt_food(cipher, entry) for entry in rows])
    out = list(zip(rows, payloads, strict=True))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.food_read,
        family_id=family_id,
    )
    return HistoryPage(out, page.next_cursor)


async def search_catalog(
    session: AsyncSession, family_id: uuid.UUID, query: str, limit: int = 30
) -> list[tuple[FoodCatalogItem, bool]]:
    """Search global (common) + this family's custom foods. Returns (item, is_custom).

    Below three characters only bounded suggestions are searched: at most 128 of
    the family's own foods and 128 curated ``source='seed'`` foods. Imported (OFF/USDA) rows
    are ranked only for a full query. Every LIKE is a literal (``catalogue_budget``)."""
    short = catalogue_is_short(query)
    q, body = literal_catalogue_query(query)
    name = func.lower(FoodCatalogItem.name)

    def like(pattern: str) -> ColumnElement[bool]:
        return name.like(pattern, escape=LIKE_ESCAPE)

    if short:
        candidates = suggestion_candidate_ids(
            FoodCatalogItem, family_id, like(f"%{body}%") if q else None
        )
        stmt = select(FoodCatalogItem).where(FoodCatalogItem.id.in_(candidates))
    else:
        stmt = select(FoodCatalogItem).where(
            or_(FoodCatalogItem.family_id.is_(None), FoodCatalogItem.family_id == family_id)
        )
        # lower(name) LIKE %q% — uses the pg_trgm GIN index, so this stays fast even
        # with millions of imported (OFF/USDA) rows in the catalog.
        stmt = stmt.where(like(f"%{body}%"))
    # How well the name matches: exact, then starting with the word, then the word anywhere,
    # then a bare substring. Without it, "milk" ranked "Milka galette" and milk chocolate
    # above milk — popularity alone rewards whatever popular product contains the letters.
    match: ColumnElement[int] = (
        case(
            (name == q, 0),
            (or_(like(f"{body} %"), like(f"{body},%")), 1),
            (or_(like(f"% {body}"), like(f"% {body} %"), like(f"% {body},%")), 2),
            else_=3,
        )
        if q
        else literal(0)
    )
    # Family-custom first, then curated/seed (verified), then imported by match quality and
    # how many people scan them on Open Food Facts (rows with no count — USDA, older imports
    # — after those), then alphabetical.
    stmt = stmt.order_by(
        FoodCatalogItem.family_id.is_(None),  # family-custom (NULL last) → False sorts first
        FoodCatalogItem.verified.desc(),  # curated common foods above raw imports
        match,
        FoodCatalogItem.popularity.desc().nulls_last(),
        FoodCatalogItem.name,
    ).limit(limit)
    async with catalogue_statement_budget(session):
        rows = list((await session.execute(stmt)).scalars())
    return [(item, item.family_id is not None) for item in rows]


async def lookup_barcode(
    session: AsyncSession, family_id: uuid.UUID, barcode: str
) -> tuple[FoodCatalogItem, bool] | None:
    """Find a catalog food by product barcode (from a scan). Searches this family's
    custom foods + the global/imported catalog; prefers a verified/curated match."""
    code = barcode.strip()
    if not code:
        return None
    item = (
        await session.execute(
            select(FoodCatalogItem)
            .where(
                FoodCatalogItem.barcode == code,
                or_(FoodCatalogItem.family_id.is_(None), FoodCatalogItem.family_id == family_id),
            )
            .order_by(FoodCatalogItem.verified.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return (item, item.family_id is not None) if item is not None else None


# Columns the reverse lookup may rank by: every nutrient EXCEPT the four the page already
# shows at the top (calories/protein/carbs/fat), which nobody needs a food-source hint for.
# Derived from the canonical NUTRIENTS tuple in app/models/nutrition.py — whose own docstring
# says it is "kept in one place so the catalog columns and the diary payload agree" — rather
# than hand-listed, so a nutrient added there can never silently miss this map.
#
# A fixed allow-list is the security boundary: `nutrient` arrives from the client and must
# never reach a column lookup unvalidated.
_MACRO_HEADLINE = ("calories", "protein_g", "carbs_g", "fat_g")
_SOURCE_COLUMNS = {
    key: getattr(FoodCatalogItem, key) for key in NUTRIENTS if key not in _MACRO_HEADLINE
}


async def nutrient_sources(
    session: AsyncSession, nutrient: str, limit: int = 5
) -> list[FoodCatalogItem]:
    """Foods richest in one nutrient per 100 g.

    USDA only: Open Food Facts is branded-product data whose top rows for any micronutrient
    are powders and supplements, not foods anyone would suggest. USDA Foundation / SR Legacy
    is whole foods, which is what this is for. Returns [] when no USDA data is loaded, which
    is how the UI knows to hide the section entirely.
    """
    # The per_100g field name is only honest because of the source filter below: the importer
    # normalises off/usda rows to serving_qty=100, serving_unit="g", while `custom` and `seed`
    # rows carry per-SERVING amounts. Widening this filter without rescaling would mislabel.
    column = _SOURCE_COLUMNS.get(nutrient)
    if column is None:
        raise ValueError(f"unknown nutrient: {nutrient!r}")
    stmt = (
        select(FoodCatalogItem)
        .where(FoodCatalogItem.source == "usda", column > 0)
        .order_by(column.desc())
        .limit(max(1, min(limit, 10)))
    )
    return list((await session.execute(stmt)).scalars())


async def create_catalog_item(
    session: AsyncSession, family_id: uuid.UUID, fields: dict
) -> FoodCatalogItem:
    item = FoodCatalogItem(family_id=family_id, verified=False, **fields)
    session.add(item)
    await session.flush()
    return item


async def get_or_create_goal(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> NutritionGoal:
    # Scope by family_id too — never key a goal on member_id alone (cross-tenant IDOR).
    goal = (
        await session.execute(
            select(NutritionGoal).where(
                NutritionGoal.member_id == member_id,
                NutritionGoal.family_id == family_id,
            )
        )
    ).scalar_one_or_none()
    if goal is None:
        goal = NutritionGoal(family_id=family_id, member_id=member_id)
        session.add(goal)
        await session.flush()
    return goal


async def create_meal_preset(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    name: str,
    meal: Meal,
    items: str | None,
    nutrients: dict,
) -> MealPreset:
    """Save a reusable meal template (Tier-0, like a custom catalog food). Only the
    macros listed in NUTRIENTS are kept."""
    clean = {k: float(nutrients.get(k, 0) or 0) for k in NUTRIENTS}
    preset = MealPreset(
        family_id=family_id, member_id=member_id, name=name, meal=meal, items=items, nutrients=clean
    )
    session.add(preset)
    await session.flush()
    return preset


async def list_meal_presets(session: AsyncSession, family_id: uuid.UUID) -> list[MealPreset]:
    return list(
        (
            await session.execute(
                select(MealPreset)
                .where(MealPreset.family_id == family_id)
                .order_by(MealPreset.name)
            )
        ).scalars()
    )


async def create_food_entries_bulk(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    meal: Meal,
    drafts: list[dict],
    principal: Principal,
    meal_photo_id: uuid.UUID | None = None,
) -> list[FoodEntry]:
    """Confirm several rows at once (what an estimate produces).

    ONE boundary open for the whole batch — a loop over ``create_food_entry`` would cost N
    FamilyKey selects, N KMS unwraps, N ``key_unwrap`` audit rows, N position queries and N
    flushes for one plate of food. Ids are pre-assigned so AAD binding needs no per-row
    flush, encryption runs off the event loop, and one aggregated audit row carries the
    count. ``create_food_entry`` stays the single-log path.

    Each draft is ``{name, brand, quantity, serving_unit, nutrients, source, confidence}``.
    """
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if not drafts:
        return []
    # One position query for the batch, then count up in Python (the single-row path's
    # query is deliberately not reused: it is not scoped to family_id).
    start = (
        await session.execute(
            select(func.coalesce(func.max(FoodEntry.position), -1) + 1).where(
                FoodEntry.family_id == family_id,
                FoodEntry.member_id == member_id,
                FoodEntry.logged_on == logged_on,
                FoodEntry.meal == meal,
            )
        )
    ).scalar_one()

    rows: list[FoodEntry] = []
    payloads: list[dict] = []
    for offset, draft in enumerate(drafts):
        source = draft.get("source") or FoodEntrySource.manual
        confidence = draft.get("confidence")
        validate_provenance(source, confidence)
        rows.append(
            FoodEntry(
                id=uuid.uuid4(),  # pre-assigned so aad_context() works without a flush
                family_id=family_id,
                member_id=member_id,
                logged_on=logged_on,
                meal=meal,
                position=start + offset,
                source=source,
                confidence=confidence,
                meal_photo_id=meal_photo_id,
                payload_ciphertext=b"",
            )
        )
        payloads.append(
            {
                "name": draft["name"],
                "brand": draft.get("brand"),
                "quantity": draft.get("quantity", 1),
                "serving_unit": draft.get("serving_unit", "serving"),
                "nutrients": draft.get("nutrients") or {},
            }
        )

    async with open_family_cipher(session, family_id, principal, reason="log food") as cipher:

        def _encrypt_all() -> None:
            for row, payload in zip(rows, payloads, strict=True):
                row.payload_ciphertext = cipher.encrypt_str(
                    _serialise(payload), context=row.aad_context("payload_ciphertext")
                )

        # AES-GCM releases the GIL — one thread hop for the whole batch.
        await asyncio.to_thread(_encrypt_all)
        session.add_all(rows)
        await session.flush()
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.food_create,
        family_id=family_id,
        reason=f"bulk create {len(rows)} food entries",
    )
    return rows


async def log_preset(
    session: AsyncSession,
    *,
    preset: MealPreset,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    meal: Meal | None,
    principal: Principal,
) -> FoodEntry:
    """Log a preset to a person's diary — creates a normal (encrypted) food entry from
    the preset's name + defined macros. ``meal`` defaults to the preset's own slot."""
    payload = {
        "name": preset.name,
        "brand": None,
        "quantity": 1,
        "serving_unit": "meal",
        "nutrients": {k: float((preset.nutrients or {}).get(k, 0) or 0) for k in NUTRIENTS},
    }
    return await create_food_entry(
        session,
        family_id=preset.family_id,
        member_id=member_id,
        logged_on=logged_on,
        meal=meal or preset.meal,
        payload=payload,
        principal=principal,
        source=FoodEntrySource.preset,
    )


# Re-export for the API layer.
__all__ = [
    "NUTRIENTS",
    "create_food_entry",
    "create_food_entries_bulk",
    "decrypt_food",
    "list_food_entries",
    "search_catalog",
    "create_catalog_item",
    "get_or_create_goal",
    "create_meal_preset",
    "list_meal_presets",
    "log_preset",
]
