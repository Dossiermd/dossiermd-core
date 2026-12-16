"""Bulk import of the NIH ODS Dietary Supplement Label Database (DSLD) into the
supplement catalog.

Mirrors ``app/services/food_import.py`` (Open Food Facts / USDA) and
``app/services/code_import.py`` (ICD-10 / SNOMED): stream a large **operator-provided**
dump server-side, extract distinct dietary *ingredients* (name + FDA UNII + class), and
upsert them into ``supplement_catalog_items`` as **global** rows (``family_id IS NULL``,
``source='dsld'``). The add-supplement picker then searches the full breadth of
supplements **locally** (pg_trgm) with **no per-lookup external call** — exactly like the
food catalog. The only outbound traffic is the operator's one-off bulk download.

DSLD's redistribution licence isn't clearly posted (obtain the dump from ODS), so — unlike
the public-domain ICD-10 codes — there is **no default URL**: the operator always supplies
the ``ref``, like the licensed SNOMED path.
"""

from __future__ import annotations

import datetime
import os
import re
import tempfile
import uuid
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO, Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.supplement import SupplementCatalogItem, SupplementSourceStatus
from app.services.import_fetch import (
    CHUNK,
    copy_bounded,
    file_chunks,
    open_bounded_text,
    public_get,
    split_lines,
    url_chunks,
)
from app.services.supplement import classify_supplement

# Bounds against malformed/hostile input.
_MAX_ZIP_BYTES = 4 * 1024 * 1024 * 1024
# A zip member is extracted to disk before it is parsed; a zip bomb stops here.
_MAX_EXTRACT_BYTES = 16 * 1024 * 1024 * 1024
# A UNII is a 10-character alphanumeric code (upper-case). Anything else is dropped.
_UNII_RE = re.compile(r"^[A-Z0-9]{10}$")


@dataclass
class ParsedSupplement:
    external_id: str  # DSLD ingredient id (or a stable slug of the name)
    name: str
    unii: str | None
    supplement_class: str | None


# DSLD ingredientGroup / category → our SUPPLEMENT_CLASSES vocabulary (keyword match); when
# nothing maps we fall back to classify_supplement(name) so a class is always derived.
_DSLD_CLASS_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("vitamin", "vitamin"),
    ("mineral", "mineral"),
    ("botanical", "botanical"),
    ("herb", "botanical"),
    ("plant", "botanical"),
    ("enzyme", "enzyme"),
    ("probiotic", "probiotic"),
    ("bacter", "probiotic"),
    ("microorganism", "probiotic"),
    ("amino", "amino_acid"),
    ("fatty", "fatty_acid"),
    ("lipid", "fatty_acid"),
    ("protein", "protein"),
)


def _clean_unii(value: Any) -> str | None:
    if not value:
        return None
    v = str(value).strip().upper()
    return v if _UNII_RE.match(v) else None


def _class_of(ingredient: dict, name: str) -> str:
    """Map a DSLD ingredient's group/category to our class, else derive from the name."""
    raw = " ".join(
        str(ingredient.get(k) or "")
        for k in ("ingredientGroup", "category", "group", "ingredientCategory")
    ).lower()
    for kw, cls in _DSLD_CLASS_KEYWORDS:
        if kw in raw:
            return cls
    return classify_supplement(name)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64] or "x"


def _candidate_ingredients(obj: dict) -> list[dict]:
    """A DSLD record may be an ingredient itself, or a product label carrying a list of
    ingredient rows. Return the ingredient dicts either way (namespace-tolerant)."""
    for key in ("ingredientRows", "ingredients", "activeIngredients"):
        rows = obj.get(key)
        if isinstance(rows, list) and rows:
            return [r for r in rows if isinstance(r, dict)]
    return [obj]


def parse_dsld(obj: dict) -> list[ParsedSupplement]:
    """Extract distinct dietary ingredients from a DSLD record. Robust to the two shapes
    (ingredient record vs product label with ingredient rows) and to field-name variants."""
    if not isinstance(obj, dict):
        return []
    out: dict[str, ParsedSupplement] = {}  # dedup within one record by external_id
    for ing in _candidate_ingredients(obj):
        name = (
            ing.get("name")
            or ing.get("ingredientName")
            or ing.get("ingredient")
            or ing.get("displayName")
        )
        if not name or not isinstance(name, str):
            continue
        name = name.strip()[:160]
        if not name:
            continue
        unii = _clean_unii(ing.get("uniiCode") or ing.get("unii") or ing.get("UNII"))
        ext = ing.get("ingredientId") or ing.get("id") or ing.get("ingredient_id")
        external_id = str(ext) if ext not in (None, "") else (unii or _slug(name))
        if len(external_id) > 64:  # the column's width: one bad id must not fail the batch
            continue
        out[external_id] = ParsedSupplement(
            external_id=external_id,
            name=name,
            unii=unii,
            supplement_class=_class_of(ing, name),
        )
    return list(out.values())


# --- streaming readers -------------------------------------------------------


def _open_text(path: str) -> IO:
    return open_bounded_text(path)


def _iter_jsonl(path: str) -> Iterator[dict]:
    import json

    with _open_text(path) as f:
        for line in f:
            line = line.strip().rstrip(",")
            if not line or line in "[]{}":
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _iter_json_array(path: str) -> Iterator[dict]:
    """Stream objects from a JSON file, whether it's a bare top-level array ``[ {...}, … ]``
    or a wrapper ``{ "products": [ {...}, … ] }`` — via ijson so multi-GB dumps don't load
    into memory. Falls back to JSONL for ``.jsonl``/``.jsonl.gz``."""
    if path.endswith(".jsonl") or path.endswith(".jsonl.gz"):
        yield from _iter_jsonl(path)
        return
    import ijson

    array_prefix: str | None = None
    with _open_text(path) as f:
        for prefix, event, _ in ijson.parse(f):
            if event == "start_array":
                array_prefix = prefix  # "" for a bare top-level array
                break
    if array_prefix is None:
        return
    target = "item" if array_prefix == "" else f"{array_prefix}.item"
    with _open_text(path) as f:
        yield from ijson.items(f, target)


def _iter_url_json(url: str) -> Iterator[dict]:
    """Stream a JSONL(.gz) dump straight from a URL (``import_fetch``: pinned, redirects off,
    bounded inflation). A native ``.json`` URL is downloaded to a temp file first (ijson needs
    a seekable stream)."""
    import json

    if not (url.endswith(".jsonl") or url.endswith(".jsonl.gz")):
        tmp = _download_to_temp(url)
        try:
            yield from _iter_json_array(tmp)
        finally:
            _rm(tmp)
        return
    with public_get(url) as r:
        for raw in split_lines(url_chunks(r, gzipped=url.endswith(".gz"))):
            line = raw.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _download_to_temp(url: str, suffix: str = "") -> str:
    fd = tempfile.NamedTemporaryFile(suffix=suffix or ".dat", delete=False)
    try:
        with public_get(url) as r:
            copy_bounded(r.iter_bytes(CHUNK), fd, _MAX_ZIP_BYTES)
        fd.close()
        return fd.name
    except Exception:
        fd.close()
        _rm(fd.name)
        raise


def _rm(path: str | None) -> None:
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _iter_zip(ref: str, is_url: bool) -> Iterator[dict]:
    """Extract the largest ``.json``/``.jsonl`` member of a DSLD release zip and stream it.
    A URL zip is downloaded to a temp file first (zips need random access)."""
    tmp_zip: str | None = None
    tmp_member: str | None = None
    try:
        zsrc: Any = _download_to_temp(ref, ".zip") if is_url else ref
        if is_url:
            tmp_zip = zsrc
        with zipfile.ZipFile(zsrc) as zf:
            members = [
                i for i in zf.infolist() if i.filename.lower().endswith((".json", ".jsonl", ".gz"))
            ]
            if not members:
                raise ValueError("no .json/.jsonl data file found inside the zip")
            best = max(members, key=lambda i: i.file_size)
            suffix = "." + best.filename.lower().rsplit(".", 1)[-1]
            fd = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
            tmp_member = fd.name
            with zf.open(best) as src:
                copy_bounded(file_chunks(src), fd, _MAX_EXTRACT_BYTES)
            fd.close()
        yield from _iter_json_array(tmp_member)
    finally:
        _rm(tmp_zip)
        _rm(tmp_member)


def resolve_dsld_records(ref: str, *, allow_local: bool = True) -> Iterator[dict]:
    """Open a DSLD dump as a record iterator from a URL or server path. Handles a release
    ``.zip`` as well as plain ``.json``/``.jsonl``(``.gz``). ``allow_local=False`` (the
    admin HTTP-triggered path) forbids local file paths so it can't become an arbitrary
    file read — local paths are only allowed via the CLI, run by the operator on the host."""
    is_url = ref.startswith("http://") or ref.startswith("https://")
    if not is_url and not allow_local:
        raise ValueError("a URL is required here; local file paths are only allowed via the CLI")
    if ref.lower().endswith(".zip"):
        return _iter_zip(ref, is_url)
    if is_url:
        return _iter_url_json(ref)
    return _iter_json_array(ref)


# --- upsert ------------------------------------------------------------------


async def upsert_supplements(session: AsyncSession, items: list[ParsedSupplement]) -> int:
    """Upsert DSLD ingredients as global catalog rows, keyed by (source, external_id)."""
    if not items:
        return 0
    now = datetime.datetime.now(tz=datetime.UTC)
    # Dedup within the batch so a single INSERT never has two rows with the same conflict key.
    uniq = {it.external_id: it for it in items if it.external_id}
    rows = [
        {
            "id": uuid.uuid4(),
            "family_id": None,
            "kind": "supplement",
            "name": it.name,
            "category": it.supplement_class,
            "source": "dsld",
            "external_id": it.external_id,
            "unii": it.unii,
            "created_at": now,
            "updated_at": now,
        }
        for it in uniq.values()
    ]
    stmt = pg_insert(SupplementCatalogItem.__table__).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["source", "external_id"],
        index_where=text("external_id IS NOT NULL"),
        set_={
            "name": stmt.excluded.name,
            "category": stmt.excluded.category,
            "unii": stmt.excluded.unii,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    await session.execute(stmt)
    return len(rows)


async def set_supplement_source_status(
    session: AsyncSession, source: str, **fields: Any
) -> SupplementSourceStatus:
    row = await session.get(SupplementSourceStatus, source)
    if row is None:
        row = SupplementSourceStatus(source=source)
        session.add(row)
    for k, v in fields.items():
        setattr(row, k, v)
    return row


async def import_dsld_dump(
    session: AsyncSession,
    *,
    records: Iterator[dict],
    max_items: int | None = None,
    batch_size: int = 500,
    track_status: bool = False,
) -> dict[str, int]:
    """Stream-parse a DSLD dump and upsert ingredients in batches. Returns
    {seen, imported, skipped}. When ``track_status``, the ``supplement_source_status`` row's
    live progress is updated each batch so the admin panel can watch a long import advance."""
    seen = imported = skipped = 0
    batch: dict[str, ParsedSupplement] = {}

    async def flush() -> None:
        nonlocal imported, batch
        if batch:
            imported += await upsert_supplements(session, list(batch.values()))
            batch = {}
        if track_status:
            await set_supplement_source_status(
                session, "dsld", status="running", running_progress=imported
            )
        await session.commit()

    for obj in records:
        seen += 1
        parsed = parse_dsld(obj)
        if not parsed:
            skipped += 1
            continue
        for it in parsed:
            batch[it.external_id] = it
        if len(batch) >= batch_size:
            await flush()
        if max_items is not None and imported + len(batch) >= max_items:
            break
    await flush()
    return {"seen": seen, "imported": imported, "skipped": skipped}
