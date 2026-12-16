"""Bulk-import public food databases into the local catalog so food search and
barcode lookup never hit an external API at request time.

The operator downloads a dump from the source and runs ``dossiermd import-off`` /
``import-usda``; OFF deltas are also applied by a daily worker cron. Both sources
feed one normaliser into ``food_catalog_items`` (``family_id`` NULL, ``source``-tagged),
**upserted by (source, external_id)** so re-imports and deltas are idempotent.

Imported rows are normalised to a **per-100 g serving** (``serving_qty=100``,
``serving_unit="g"``) carrying the source's per-100 g nutrients; the client scales
by the number of servings eaten. This is public product data only — Tier-0, never PHI.
"""

from __future__ import annotations

import csv
import datetime
import json
import uuid
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import IO, Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.nutrition import NUTRIENTS, FoodCatalogItem, FoodSourceStatus
from app.services.import_fetch import (
    MAX_LINE_BYTES,
    bounded,
    open_bounded_text,
    public_get,
    split_lines,
    url_chunks,
)
from app.services.supplement_import import _download_to_temp, _rm


@dataclass
class ParsedFood:
    external_id: str
    name: str
    brand: str | None
    barcode: str | None
    nutrients: dict[str, float] = field(default_factory=dict)
    popularity: int | None = None


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")):  # NaN / inf guard
        return None
    return x


# --- Open Food Facts (JSONL export; nutriments are per 100 g) ----------------


# FoodCatalogItem column widths. OFF codes include GS1 DataMatrix strings far longer than
# any shop barcode; a row that overflows a column aborts the whole batch insert.
_EXTERNAL_ID_MAX = 64
_BARCODE_MAX = 32


def _barcode(code: str) -> str | None:
    return code if code and len(code) <= _BARCODE_MAX else None


def parse_off(obj: dict) -> ParsedFood | None:
    code = str(obj.get("code") or "").strip()
    name = (obj.get("product_name") or obj.get("product_name_en") or "").strip()
    if not code or not name or len(code) > _EXTERNAL_ID_MAX:
        return None
    n = obj.get("nutriments") or {}

    def g(*keys: str) -> float:
        for k in keys:
            v = _num(n.get(k))
            if v is not None:
                return v
        return 0.0

    kcal = g("energy-kcal_100g", "energy-kcal_value")
    if not kcal:
        kj = g("energy_100g", "energy-kj_100g")
        kcal = round(kj / 4.184, 1) if kj else 0.0
    brand = (obj.get("brands") or "").split(",")[0].strip() or None
    scans = _num(obj.get("unique_scans_n"))
    return ParsedFood(
        external_id=code,
        name=name[:160],
        brand=brand[:120] if brand else None,
        barcode=_barcode(code),
        popularity=int(scans) if scans is not None and scans > 0 else None,
        nutrients={
            "calories": kcal,
            "protein_g": g("proteins_100g"),
            "carbs_g": g("carbohydrates_100g"),
            "fat_g": g("fat_100g"),
            "saturated_fat_g": g("saturated-fat_100g"),
            "fiber_g": g("fiber_100g"),
            "sugar_g": g("sugars_100g"),
            # OFF stores minerals/vitamins in grams per 100 g → convert to our units.
            "sodium_mg": g("sodium_100g") * 1000.0,
            "cholesterol_mg": g("cholesterol_100g") * 1000.0,
            "potassium_mg": g("potassium_100g") * 1000.0,
            # micros: grams → mg (×1e3) or µg (×1e6); vitamin D µg → IU (×40).
            "vitamin_a_ug": g("vitamin-a_100g") * 1_000_000.0,
            "vitamin_c_mg": g("vitamin-c_100g") * 1000.0,
            "vitamin_d_iu": g("vitamin-d_100g") * 1_000_000.0 * 40.0,
            "vitamin_b12_ug": g("vitamin-b12_100g") * 1_000_000.0,
            "folate_ug": g("vitamin-b9_100g", "folates_100g") * 1_000_000.0,
            "iron_mg": g("iron_100g") * 1000.0,
            "calcium_mg": g("calcium_100g") * 1000.0,
            "magnesium_mg": g("magnesium_100g") * 1000.0,
            "zinc_mg": g("zinc_100g") * 1000.0,
        },
    )


# --- USDA FoodData Central (JSON export; foodNutrients are per 100 g) ---------

# USDA nutrient *number* -> our key. Sodium/cholesterol/potassium already report mg.
_USDA_NUM = {
    "208": "calories",
    "203": "protein_g",
    "204": "fat_g",
    "205": "carbs_g",
    "291": "fiber_g",
    "269": "sugar_g",
    "606": "saturated_fat_g",
    "307": "sodium_mg",
    "601": "cholesterol_mg",
    "306": "potassium_mg",
    # micros — USDA reports these per 100 g in the listed unit (Vit D in µg → IU below).
    "320": "vitamin_a_ug",  # Vitamin A, RAE (µg)
    "401": "vitamin_c_mg",  # Vitamin C (mg)
    "328": "vitamin_d_iu",  # Vitamin D (D2+D3) (µg) → converted to IU
    "418": "vitamin_b12_ug",  # Vitamin B12 (µg)
    "417": "folate_ug",  # Folate, total (µg)
    "303": "iron_mg",
    "301": "calcium_mg",
    "304": "magnesium_mg",
    "309": "zinc_mg",
}
# Recent Foundation Foods carry energy only as Atwater kcal (no 208): Specific (958)
# preferred, then General (957). Used only when 208 is absent.
_USDA_ATWATER_KCAL = ("958", "957")


def parse_usda(obj: dict) -> ParsedFood | None:
    fdc = str(obj.get("fdcId") or "").strip()
    name = (obj.get("description") or "").strip()
    if not fdc or not name or len(fdc) > _EXTERNAL_ID_MAX:
        return None
    nutrients = {k: 0.0 for k in NUTRIENTS}
    atwater: dict[str, float] = {}
    for fn in obj.get("foodNutrients") or []:
        nut = fn.get("nutrient") or {}
        number = str(nut.get("number") or "")
        if number in _USDA_ATWATER_KCAL:
            amt = _num(fn.get("amount"))
            if amt is not None:
                atwater[number] = amt
            continue
        key = _USDA_NUM.get(number)
        if not key:
            continue
        amt = _num(fn.get("amount"))
        if amt is None:
            continue
        if key == "calories" and str(nut.get("unitName") or "").upper() == "KJ":
            amt = round(amt / 4.184, 1)
        # USDA reports vitamin D in µg; our column is IU (1 µg = 40 IU).
        if key == "vitamin_d_iu" and str(nut.get("unitName") or "").upper() in {"UG", "µG", "MCG"}:
            amt = amt * 40.0
        nutrients[key] = amt
    if not nutrients["calories"]:
        nutrients["calories"] = next((atwater[n] for n in _USDA_ATWATER_KCAL if n in atwater), 0.0)
    barcode = _barcode(str(obj.get("gtinUpc") or "").strip())
    brand = (obj.get("brandOwner") or obj.get("brandName") or "").strip() or None
    return ParsedFood(
        external_id=fdc,
        name=name[:160],
        brand=brand[:120] if brand else None,
        barcode=barcode,
        nutrients=nutrients,
    )


# --- streaming readers -------------------------------------------------------


def _open_text(path: str) -> IO:
    return open_bounded_text(path)


def iter_jsonl(path: str) -> Iterator[dict]:
    """One JSON object per line (OFF's native export; also accepts a JSONL'd USDA file)."""
    with _open_text(path) as f:
        for line in f:
            line = line.strip().rstrip(",")
            if not line or line in "[]{}":
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _iter_url_lines(url: str) -> Iterator[bytes]:
    """Stream a (gzipped) text export straight from a URL, one line at a time — no need
    to store the multi-GB dump on disk (``import_fetch``: pinned, redirects off, bounded
    inflation and line length)."""
    with public_get(url) as r:
        yield from split_lines(url_chunks(r, gzipped=url.endswith(".gz")))


def iter_url_jsonl(url: str) -> Iterator[dict]:
    """Stream a (gzipped) JSONL export from a URL."""
    for raw in _iter_url_lines(url):
        line = raw.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


# OFF's CSV export carries ingredient lists etc. in single fields; bound them like a line.
csv.field_size_limit(MAX_LINE_BYTES)
_OFF_CSV_FIELDS = ("code", "product_name", "brands", "unique_scans_n")


def iter_off_csv(lines: Iterator[str]) -> Iterator[dict]:
    """Open Food Facts' tab-separated CSV export, reshaped into the JSONL record shape so
    ``parse_off`` reads both. A tenth of the JSONL's size (1.3 GB vs 13 GB gzipped) and
    far cheaper to parse: every ``*_100g`` nutrient is its own column."""
    reader = csv.reader(lines, delimiter="\t", quoting=csv.QUOTE_NONE)
    header = next(reader, None)
    if header is None:
        return
    ix = {k: i for i, k in enumerate(header)}
    fields = [(k, ix[k]) for k in _OFF_CSV_FIELDS if k in ix]
    nutrient_cols = [(k, i) for i, k in enumerate(header) if k.endswith("_100g")]
    for row in reader:
        if len(row) != len(header):
            continue  # a malformed row; never guess which column shifted
        obj: dict[str, Any] = {k: row[i] for k, i in fields}
        obj["nutriments"] = {k: row[i] for k, i in nutrient_cols if row[i]}
        yield obj


def _is_csv(ref: str) -> bool:
    return ref.lower().endswith((".csv", ".csv.gz"))


def default_refs(source: str) -> list[str]:
    """What an import with no ref loads: the OFF export, or the configured USDA zips."""
    settings = get_settings()
    return [settings.off_dump_url] if source == "off" else list(settings.usda_dump_urls)


def resolve_records(source: str, ref: str, *, allow_local: bool = True) -> Iterator[dict]:
    """Open a dump from a URL or a server file path, picking the right reader.
    ``allow_local=False`` (admin HTTP-triggered path) forbids local file paths so it
    can't become an arbitrary file read — local paths are only allowed via the CLI.

    - OFF: the (gz) CSV export or a (gz) JSONL dump, by URL or path.
    - USDA: a release ``.zip`` (what USDA publishes), native JSON or JSONL — by URL or
      path, except that native JSON over a URL must come zipped.
    """
    is_url = ref.startswith("http://") or ref.startswith("https://")
    if not is_url and not allow_local:
        raise ValueError("a URL is required here; local file paths are only allowed via the CLI")
    if source == "usda" and ref.lower().endswith(".zip"):
        return iter_usda_zip(ref, is_url=is_url)
    if is_url:
        if source == "usda" and not (ref.endswith(".jsonl") or ref.endswith(".jsonl.gz")):
            raise ValueError("USDA over URL must be the release .zip or a .jsonl/.jsonl.gz file.")
        if _is_csv(ref):
            return iter_off_csv(raw.decode("utf-8", "replace") for raw in _iter_url_lines(ref))
        return iter_url_jsonl(ref)
    if source == "usda":
        return iter_usda(ref)
    return _iter_off_csv_path(ref) if _is_csv(ref) else iter_jsonl(ref)


def _iter_off_csv_path(path: str) -> Iterator[dict]:
    with _open_text(path) as f:
        yield from iter_off_csv(f)


def iter_usda(path: str) -> Iterator[dict]:
    """USDA's native JSON nests foods under a top key (BrandedFoods / FoundationFoods /
    SRLegacyFoods / SurveyFoods). Streamed with ijson so multi-GB Branded dumps don't
    load into memory. A ``.jsonl``/``.jsonl.gz`` file is read line-by-line instead."""
    if path.endswith(".jsonl") or path.endswith(".jsonl.gz"):
        yield from iter_jsonl(path)
        return
    yield from _iter_usda_json(lambda: _open_text(path))


def iter_usda_zip(ref: str, *, is_url: bool) -> Iterator[dict]:
    """A USDA release zip holds one large JSON file. It is streamed straight out of the
    zip, never extracted, so only the (much smaller) zip touches disk."""
    tmp = _download_to_temp(ref, ".zip") if is_url else None
    try:
        with zipfile.ZipFile(tmp or ref) as zf:
            members = [i for i in zf.infolist() if i.filename.lower().endswith(".json")]
            if not members:
                raise ValueError("no .json data file found inside the USDA zip")
            best = max(members, key=lambda i: i.file_size)
            yield from _iter_usda_json(lambda: bounded(zf.open(best)))
    finally:
        _rm(tmp)


def _iter_usda_json(open_: Callable[[], IO]) -> Iterator[dict]:
    import ijson  # lazy: only needed for the native JSON form

    # Find the top-level key whose value is the foods array.
    array_key: str | None = None
    with open_() as f:
        for prefix, event, _ in ijson.parse(f):
            if event == "start_array" and prefix and "." not in prefix:
                array_key = prefix
                break
    if array_key is None:
        return
    with open_() as f:
        yield from ijson.items(f, f"{array_key}.item")


# --- upsert ------------------------------------------------------------------


async def upsert_foods(session: AsyncSession, source: str, foods: list[ParsedFood]) -> int:
    if not foods:
        return 0
    now = datetime.datetime.now(tz=datetime.UTC)
    # One row per conflict key: a batch naming the same product twice (it happens in the OFF
    # export) makes Postgres refuse the whole statement — "cannot affect row a second time".
    foods = list({fd.external_id: fd for fd in foods}.values())
    rows = [
        {
            "id": uuid.uuid4(),
            "family_id": None,
            "source": source,
            "external_id": fd.external_id,
            "barcode": fd.barcode,
            "name": fd.name,
            "brand": fd.brand,
            "serving_qty": 100.0,
            "serving_unit": "g",
            "verified": False,
            "created_at": now,
            "updated_at": now,
            "popularity": fd.popularity,
            **{k: float(fd.nutrients.get(k, 0.0) or 0.0) for k in NUTRIENTS},
        }
        for fd in foods
    ]
    # Executemany, not .values(rows): the statement compiles once instead of once per batch
    # with 32,000 inlined parameters — ~10x faster over a multi-million-row import.
    stmt = pg_insert(FoodCatalogItem.__table__)
    stmt = stmt.on_conflict_do_update(
        index_elements=["source", "external_id"],
        index_where=text("external_id IS NOT NULL"),
        set_={
            "name": stmt.excluded.name,
            "brand": stmt.excluded.brand,
            "barcode": stmt.excluded.barcode,
            "popularity": stmt.excluded.popularity,
            "updated_at": stmt.excluded.updated_at,
            **{k: getattr(stmt.excluded, k) for k in NUTRIENTS},
        },
    )
    await session.execute(stmt, rows)
    return len(rows)


async def set_source_status(session: AsyncSession, source: str, **fields: Any) -> FoodSourceStatus:
    """Upsert the admin-panel status row for a food source."""
    row = await session.get(FoodSourceStatus, source)
    if row is None:
        row = FoodSourceStatus(source=source)
        session.add(row)
    for k, v in fields.items():
        setattr(row, k, v)
    return row


async def import_food_dump(
    session: AsyncSession,
    *,
    source: str,
    records: Iterator[dict],
    parser,
    max_items: int | None = None,
    require_nutrition: bool = True,
    # 32 columns/row (13 + the 19 NUTRIENTS) → 32,000 params: just under asyncpg's 32,767
    # bind-parameter limit. A new catalog column means lowering this.
    batch_size: int = 1000,
    track_status: bool = False,
) -> dict[str, int]:
    """Stream-parse a dump and upsert in batches. Returns {seen, imported, skipped}.
    When ``track_status``, the `food_source_status` row's live progress is updated
    each batch so the admin panel can watch a long import advance."""
    seen = imported = skipped = 0
    batch: list[ParsedFood] = []

    async def flush() -> None:
        nonlocal imported, batch
        if batch:
            imported += await upsert_foods(session, source, batch)
            batch = []
        if track_status:
            await set_source_status(session, source, status="running", running_progress=imported)
        await session.commit()

    for obj in records:
        seen += 1
        # Real dumps carry non-object entries (USDA's 2026-04 Foundation array ends in nulls).
        fd = parser(obj) if isinstance(obj, dict) else None
        if fd is None or (require_nutrition and not fd.nutrients.get("calories")):
            skipped += 1
        else:
            batch.append(fd)
        if len(batch) >= batch_size:
            await flush()
        if max_items is not None and imported + len(batch) >= max_items:
            break
    await flush()
    return {"seen": seen, "imported": imported, "skipped": skipped}
