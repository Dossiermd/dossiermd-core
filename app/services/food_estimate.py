"""Estimate a meal's nutrients from a typed description or a photograph.

Two tiers, with a hard boundary between them:

**Tier 1 — the description parser.** Deterministic, offline, and the DEFAULT experience:
it needs no model, no configuration and no network, so it works on every self-host. The
grammar half (:func:`split_food_description`) is pure and unit-tested like
``voice_intent.parse_intent``; the resolution half (:func:`resolve_fragments`) matches each
fragment against the local food catalog (including the bulk-imported Open Food Facts / USDA
rows) and the family's saved meals. This is also what the future voice ``food`` intent will
call — it deliberately has no HTTP or API dependency.

**Tier 2 — the vision tier** (``estimate_from_photo``). Operator-enabled: it forwards the
sanitised photo to the ``ai/`` sidecar, which asks a vision-capable model what is on the
plate. The model proposes *what the food is*; **our catalog decides what its nutrients are**
(names are re-matched locally, exactly as the voice assistant re-matches supplement names),
and a model-supplied nutrient block is used only when nothing matches.

Privacy, stated as the key negative: **no member name, no age or sex, no diary
history, no goal and no other record context ever accompanies the image or the description.**
The provider sees the user's own photo or sentence and nothing else. The photo only leaves
the deployment when the egress guard and the uploader's consent both allow it
(``app/api/nutrition_estimate.py``).

Everything here is a *proposal*. Nothing is written until the user confirms an edited card —
that confirm step is a compliance control, not just UX: what persists
is user-entered data the model pre-filled.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.nutrition import NUTRIENTS, FoodCatalogItem, FoodEntrySource
from app.services.ai_egress import ai_service_client
from app.services.nutrition import list_meal_presets, search_catalog

logger = logging.getLogger(__name__)

#: Confidence is RULE-BASED, never model-reported (models are poor judges of their own
#: certainty). One definition, pinned by tests, so the number means the same thing forever.
CONFIDENCE_EXACT = 0.9  # catalog match + an explicit quantity and unit in the input
CONFIDENCE_FUZZY = 0.6  # fuzzy name match, or a household/inferred portion
CONFIDENCE_MODEL = 0.4  # vision-proposed item with no catalog match (model's own nutrients)

#: Fragments are user-controlled, and each one costs a bounded catalog query. Excess
#: fragments are returned unresolved rather than silently dropped.
MAX_FRAGMENTS = 20
#: Ceiling on how many items one vision call may propose. Matches ``FoodEntryBatch.entries``'s
#: own cap, so nothing the user could actually confirm is ever cut — but a model answering a
#: photo of a menu with hundreds of "foods" cannot inflate the proposal payload without bound.
#: Only the first ``MAX_FRAGMENTS`` are resolved against the catalog either way.
MAX_VISION_ITEMS = 50
#: Catalog candidates fetched per fragment. Small: we only need the best match.
CATALOG_LIMIT = 5

#: Spelled numbers a person actually says about food. Digits are the primary path.
_WORD_NUMBERS: dict[str, float] = {
    "a": 1.0,
    "an": 1.0,
    "one": 1.0,
    "two": 2.0,
    "three": 3.0,
    "four": 4.0,
    "five": 5.0,
    "six": 6.0,
    "seven": 7.0,
    "eight": 8.0,
    "nine": 9.0,
    "ten": 10.0,
    "twelve": 12.0,
    "half": 0.5,
    "quarter": 0.25,
    "couple": 2.0,
}

#: Units we understand on input. Mass/volume are canonicalised to grams/millilitres; the
#: household portions are recorded as-is and resolved against the catalog's own serving.
#: Imperial input is accepted regardless of the family's `nutrition_units` display setting.
_MASS_UNITS: dict[str, float] = {  # → grams
    "g": 1.0,
    "gram": 1.0,
    "grams": 1.0,
    "gm": 1.0,
    "kg": 1000.0,
    "kilo": 1000.0,
    "kilos": 1000.0,
    "kilogram": 1000.0,
    "kilograms": 1000.0,
    "oz": 28.3495,
    "ounce": 28.3495,
    "ounces": 28.3495,
    "lb": 453.592,
    "lbs": 453.592,
    "pound": 453.592,
    "pounds": 453.592,
}
_VOLUME_UNITS: dict[str, float] = {  # → millilitres
    "ml": 1.0,
    "millilitre": 1.0,
    "millilitres": 1.0,
    "milliliter": 1.0,
    "milliliters": 1.0,
    "l": 1000.0,
    "litre": 1000.0,
    "litres": 1000.0,
    "liter": 1000.0,
    "liters": 1000.0,
    "floz": 29.5735,
    "fl oz": 29.5735,
}
#: Household portions — no fixed size, so they mean "one catalog serving" and cap confidence.
_PORTION_UNITS = frozenset(
    {
        "serving",
        "servings",
        "slice",
        "slices",
        "piece",
        "pieces",
        "cup",
        "cups",
        "bowl",
        "bowls",
        "plate",
        "plates",
        "handful",
        "handfuls",
        "scoop",
        "scoops",
        "tbsp",
        "tablespoon",
        "tablespoons",
        "tsp",
        "teaspoon",
        "teaspoons",
        "glass",
        "glasses",
        "can",
        "cans",
        "bottle",
        "bottles",
        "packet",
        "packets",
        "small",
        "medium",
        "large",
    }
)

#: Fragment separators: commas, semicolons, newlines, "and", "plus", "with", "&".
_SPLIT_RE = re.compile(r",|;|\n|\band\b|\bplus\b|\bwith\b|&", re.IGNORECASE)
#: Leading "2", "2.5", "1/2" or a spelled number, then an optional unit, then the food name.
_QTY_RE = re.compile(
    r"^\s*(?P<qty>\d+\s*/\s*\d+|\d+(?:\.\d+)?|[a-z]+)\s*(?P<unit>[a-z]+)?\s*(?:of\s+)?(?P<rest>.*)$",
    re.IGNORECASE,
)
#: Noise words that are never part of a food name.
_STOP_PREFIXES = (
    "i had",
    "i ate",
    "i drank",
    "for breakfast",
    "for lunch",
    "for dinner",
    "breakfast",
    "lunch",
    "dinner",
    "snack",
    "today",
    "this morning",
)


@dataclass(frozen=True)
class Fragment:
    """One food-shaped piece of a description. Pure output of the grammar."""

    raw_text: str
    quantity: float | None
    unit: str | None
    name: str


@dataclass(frozen=True)
class EstimatedItem:
    """A PROPOSED diary row. ``nutrients is None`` means we could not resolve the food and
    the user must say what it was — the fragment is surfaced, never dropped."""

    name: str
    quantity: float
    serving_unit: str
    nutrients: dict[str, float] | None
    confidence: float | None
    source: FoodEntrySource
    matched_catalog_id: uuid.UUID | None
    raw_text: str


def _parse_quantity(token: str) -> float | None:
    """'2' | '2.5' | '1/2' | 'two' | 'half' → a number, or None if it isn't one."""
    token = token.strip().lower()
    if not token:
        return None
    if "/" in token:
        left, _, right = token.partition("/")
        try:
            denominator = float(right.strip())
            return float(left.strip()) / denominator if denominator else None
        except ValueError:
            return None
    try:
        return float(token)
    except ValueError:
        return _WORD_NUMBERS.get(token)


def _clean(text: str) -> str:
    out = text.strip().strip(".").strip()
    lowered = out.lower()
    for prefix in _STOP_PREFIXES:
        if lowered.startswith(prefix):
            out = out[len(prefix) :].strip()
            lowered = out.lower()
    return out.strip(" .,-")


def split_food_description(text: str) -> list[Fragment]:
    """Split a spoken/typed meal into food-shaped fragments. **Pure — no I/O, no model.**

    "2 eggs, wholemeal toast and a black coffee" →
    [(2, None, "eggs"), (None, None, "wholemeal toast"), (1, None, "black coffee")]
    """
    fragments: list[Fragment] = []
    for piece in _SPLIT_RE.split(text or ""):
        raw = _clean(piece)
        if not raw:
            continue
        quantity: float | None = None
        unit: str | None = None
        name = raw
        match = _QTY_RE.match(raw)
        if match:
            quantity = _parse_quantity(match.group("qty") or "")
            if quantity is not None:
                rest = (match.group("rest") or "").strip()
                candidate_unit = (match.group("unit") or "").lower()
                if candidate_unit in _MASS_UNITS or candidate_unit in _VOLUME_UNITS:
                    unit = candidate_unit
                    name = rest
                elif candidate_unit in _PORTION_UNITS:
                    unit = candidate_unit
                    name = rest
                elif candidate_unit:
                    # Not a unit — it was the first word of the food name ("2 boiled eggs").
                    name = f"{candidate_unit} {rest}".strip()
                else:
                    name = rest
        name = _clean(name)
        if not name:
            # "200g" with no food is not a log; keep the fragment so the user can fix it.
            name = raw
        fragments.append(Fragment(raw_text=raw, quantity=quantity, unit=unit, name=name))
    return fragments


def scale_nutrients(per_serving: dict[str, float], quantity: float) -> dict[str, float]:
    """Multiply every nutrient by a number of servings, rounded to 2dp.

    Twin of ``web/src/lib/nutrition.ts`` ``scaleNutrients`` — keep the rounding identical.
    (Android ``NutritionScreen.kt`` ``scaleNutrients`` is currently un-rounded; tracked
    as an issue.)
    """
    return {k: round(float(per_serving.get(k, 0.0) or 0.0) * quantity, 2) for k in NUTRIENTS}


def _servings_for(item: FoodCatalogItem, fragment: Fragment) -> tuple[float, str, bool]:
    """How many catalog servings the fragment describes, its display unit, and whether the
    amount was explicit (which is what separates high from medium confidence)."""
    serving_qty = float(item.serving_qty or 1.0) or 1.0
    serving_unit = (item.serving_unit or "serving").lower()
    quantity = fragment.quantity

    if fragment.unit in _MASS_UNITS and quantity is not None:
        grams = quantity * _MASS_UNITS[fragment.unit]
        if serving_unit in _MASS_UNITS:
            base = serving_qty * _MASS_UNITS[serving_unit]
            return (grams / base if base else quantity), "g", True
        return quantity, fragment.unit, True
    if fragment.unit in _VOLUME_UNITS and quantity is not None:
        millilitres = quantity * _VOLUME_UNITS[fragment.unit]
        if serving_unit in _VOLUME_UNITS:
            base = serving_qty * _VOLUME_UNITS[serving_unit]
            return (millilitres / base if base else quantity), "ml", True
        return quantity, fragment.unit, True
    if quantity is not None:
        # A count or a household portion: "2 eggs", "a slice of toast".
        return quantity, fragment.unit or item.serving_unit or "serving", fragment.unit is None
    return 1.0, item.serving_unit or "serving", False


def _best_match(
    candidates: list[tuple[FoodCatalogItem, bool]], name: str
) -> tuple[FoodCatalogItem, bool] | None:
    """Prefer an exact (case-insensitive) name, else the first — search_catalog already
    orders family-custom → curated → imported, alphabetically."""
    wanted = name.strip().lower()
    for item, _is_custom in candidates:
        if (item.name or "").strip().lower() == wanted:
            return item, True
    return (candidates[0][0], False) if candidates else None


async def resolve_fragments(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    fragments: list[Fragment],
    *,
    source: FoodEntrySource = FoodEntrySource.text_estimate,
) -> list[EstimatedItem]:
    """Match each fragment against the family's saved meals and the food catalog.

    One bounded catalog query per fragment (``CATALOG_LIMIT``), capped at
    ``MAX_FRAGMENTS`` — the catalog holds millions of imported rows, so there is no
    whole-vocabulary shortcut and the query set cannot be known until the text is split.
    """
    presets = {
        (p.name or "").strip().lower(): p for p in await list_meal_presets(session, family_id)
    }

    items: list[EstimatedItem] = []
    for fragment in fragments[:MAX_FRAGMENTS]:
        preset = presets.get(fragment.name.strip().lower())
        if preset is not None:
            quantity = fragment.quantity or 1.0
            items.append(
                EstimatedItem(
                    name=preset.name,
                    quantity=quantity,
                    serving_unit="meal",
                    nutrients=scale_nutrients(dict(preset.nutrients or {}), quantity),
                    confidence=CONFIDENCE_EXACT,
                    source=source,
                    matched_catalog_id=None,
                    raw_text=fragment.raw_text,
                )
            )
            continue

        candidates = await search_catalog(session, family_id, fragment.name, limit=CATALOG_LIMIT)
        match = _best_match(candidates, fragment.name)
        if match is None:
            items.append(
                EstimatedItem(
                    name=fragment.name,
                    quantity=fragment.quantity or 1.0,
                    serving_unit=fragment.unit or "serving",
                    nutrients=None,
                    confidence=None,
                    source=source,
                    matched_catalog_id=None,
                    raw_text=fragment.raw_text,
                )
            )
            continue

        item, exact_name = match
        servings, display_unit, explicit_amount = _servings_for(item, fragment)
        per_serving = {k: float(getattr(item, k, 0.0) or 0.0) for k in NUTRIENTS}
        items.append(
            EstimatedItem(
                name=item.name,
                quantity=round(servings, 2),
                serving_unit=display_unit,
                nutrients=scale_nutrients(per_serving, servings),
                confidence=(
                    CONFIDENCE_EXACT if (exact_name and explicit_amount) else CONFIDENCE_FUZZY
                ),
                source=source,
                matched_catalog_id=item.id,
                raw_text=fragment.raw_text,
            )
        )
    # Anything past the cap is surfaced unresolved rather than silently dropped.
    for fragment in fragments[MAX_FRAGMENTS:]:
        items.append(
            EstimatedItem(
                name=fragment.name,
                quantity=fragment.quantity or 1.0,
                serving_unit=fragment.unit or "serving",
                nutrients=None,
                confidence=None,
                source=source,
                matched_catalog_id=None,
                raw_text=fragment.raw_text,
            )
        )
    return items


async def estimate_from_description(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, text: str
) -> list[EstimatedItem]:
    """Tier 1 end to end: split, then resolve. Works with no AI configured."""
    return await resolve_fragments(session, family_id, member_id, split_food_description(text))


# --------------------------------------------------------------------------------------
# Tier 2 — the vision tier
# --------------------------------------------------------------------------------------


async def vision_items(
    image: bytes, *, base_url: str | None, note: str | None, pinned: tuple[str, ...] = ()
) -> list[dict]:
    """Ask the sidecar what is on the plate. Returns raw `{name, quantity, unit, nutrients?}`.

    The caller has already checked the egress guard and consent, and passes the effective
    provider ``base_url`` so the value that was guarded is the value that is used. Raises on
    any failure — the endpoint maps that to a clean 503/422 and offers the describe-it path.
    """
    settings = get_settings()
    payload: dict = {"note": (note or "")[:200]}
    if base_url:
        payload["base_url"] = base_url
    if pinned:  # the addresses the egress gate checked; the sidecar connects only there
        payload["pinned_addresses"] = list(pinned)
    client = await ai_service_client(settings.ai_vision_timeout)
    if client is None:
        raise RuntimeError("the AI service may not be reached")
    async with client:
        resp = await client.post(
            f"{settings.ai_service_url.rstrip('/')}/food-estimate",
            data={"payload": json.dumps(payload)},
            files={"file": ("meal.jpg", image, "image/jpeg")},
        )
        resp.raise_for_status()
        data = resp.json()
    items = data.get("items") if isinstance(data, dict) else None
    return [i for i in (items or []) if isinstance(i, dict)][:MAX_VISION_ITEMS]


async def resolve_vision_items(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    raw_items: list[dict],
) -> list[EstimatedItem]:
    """Re-match model-proposed names against the LOCAL catalog.

    The model says *what the food is*; our catalog decides *what its nutrients are*. Only
    when nothing matches do we fall back to the model's own numbers, at low confidence.
    """
    fragments = [
        Fragment(
            raw_text=str(item.get("name") or "").strip() or "unknown",
            quantity=_parse_quantity(str(item.get("quantity") or "")) or None,
            unit=(str(item.get("unit") or "").strip().lower() or None),
            name=str(item.get("name") or "").strip() or "unknown",
        )
        for item in raw_items
    ]
    resolved = await resolve_fragments(
        session, family_id, member_id, fragments, source=FoodEntrySource.photo_estimate
    )
    # Where the catalog had nothing, use the model's nutrients if it offered any.
    out: list[EstimatedItem] = []
    for estimated, raw in zip(resolved, raw_items[: len(resolved)], strict=False):
        if estimated.nutrients is None and isinstance(raw.get("nutrients"), dict):
            supplied = {
                k: float(raw["nutrients"].get(k, 0.0) or 0.0)
                for k in NUTRIENTS
                if isinstance(raw["nutrients"].get(k, 0.0), (int, float))
            }
            if any(supplied.values()):
                out.append(
                    EstimatedItem(
                        name=estimated.name,
                        quantity=estimated.quantity,
                        serving_unit=estimated.serving_unit,
                        nutrients={k: round(supplied.get(k, 0.0), 2) for k in NUTRIENTS},
                        confidence=CONFIDENCE_MODEL,
                        source=FoodEntrySource.photo_estimate,
                        matched_catalog_id=None,
                        raw_text=estimated.raw_text,
                    )
                )
                continue
        out.append(estimated)
    return out
