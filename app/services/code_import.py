"""Bulk-import medical code systems (ICD-10-CM, SNOMED CT) into ``medical_codes``
so the coded-condition picker can search the full vocabulary locally — no external
API at request time, mirroring the food-catalog importer.

Sources & formats:
- **ICD-10-CM** (US, public domain): the CMS *code descriptions* text file
  ``icd10cm-codes-YYYY.txt`` — each line is ``<code><spaces><long description>``
  (codes have no dot; we add the conventional dot after the 3rd char for display).
  CMS ships it inside a zip — extract the codes ``.txt`` and import by path (or a
  ``.txt`` / ``.txt.gz`` URL you host).
- **SNOMED CT** (licensed — operator provides their own RF2 release): the RF2
  *Description* file ``sct2_Description_*.txt`` (tab-separated). We import the
  active **Fully Specified Names** (one per concept): ``code=conceptId``,
  ``display=term`` (e.g. "Asthma (disorder)").

Both stream line-by-line (gz/URL aware) and upsert by ``(system, code)``. Tier-0
public/reference data, never PHI.
"""

from __future__ import annotations

import csv
import datetime
import os
import re
import tempfile
import uuid
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO, Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.medical_code import CodeSourceStatus, MedicalCode
from app.services.import_fetch import (
    CHUNK,
    bounded,
    copy_bounded,
    file_chunks,
    open_bounded_text,
    public_get,
    split_lines,
    url_chunks,
)

# RF2 typeId for a Fully Specified Name (one per active concept).
_SNOMED_FSN = "900000000000003001"
_ICD10_CODE = re.compile(r"^[A-TV-Z][0-9][0-9A-Z]?")  # ICD-10 chapter letter + digits
_LOINC_NUM = re.compile(r"^\d{1,7}-\d$")  # LOINC number, e.g. 4548-4


@dataclass
class ParsedCode:
    code: str
    display: str
    category: str | None = None


def _dot_icd10(code: str) -> str:
    """Insert the conventional dot after the 3rd character (E119 -> E11.9)."""
    return f"{code[:3]}.{code[3:]}" if len(code) > 3 else code


def parse_icd10_line(line: str) -> ParsedCode | None:
    """One line of the CMS ICD-10-CM *codes* file: ``CODE   Long description``."""
    line = line.rstrip("\n")
    if not line.strip():
        return None
    parts = line.split(None, 1)
    if len(parts) != 2:
        return None
    code, desc = parts[0].strip().upper(), parts[1].strip()
    if not _ICD10_CODE.match(code) or not desc:
        return None
    return ParsedCode(code=_dot_icd10(code), display=desc[:400])


def parse_snomed_line(line: str) -> ParsedCode | None:
    """One line of an RF2 Description file (tab-separated). Keep active FSNs only:
    columns ``id eff active module conceptId lang typeId term caseSig``."""
    cols = line.rstrip("\n").split("\t")
    if len(cols) < 8 or cols[0] == "id":  # header row
        return None
    active, concept_id, type_id, term = cols[2], cols[4], cols[6], cols[7]
    if active != "1" or type_id != _SNOMED_FSN or not term.strip():
        return None
    return ParsedCode(code=concept_id.strip(), display=term.strip()[:400])


def parse_loinc_line(line: str) -> ParsedCode | None:
    """One row of the LOINC table CSV (``Loinc.csv``). Columns start
    ``LOINC_NUM,COMPONENT,PROPERTY,TIME_ASPCT,SYSTEM,SCALE_TYP,…``. We key on the
    LOINC number and build a human display from the leading descriptive columns
    (COMPONENT:PROPERTY:TIME:SYSTEM — the LOINC short form). CSV-aware so quoted
    commas don't mis-split."""
    line = line.rstrip("\n")
    if not line.strip():
        return None
    try:
        row = next(csv.reader([line]))
    except Exception:  # noqa: BLE001 — a malformed row is just skipped
        return None
    if len(row) < 2:
        return None
    code = row[0].strip()
    if code.upper() == "LOINC_NUM" or not _LOINC_NUM.match(code):  # header / non-LOINC
        return None
    parts = [c.strip() for c in row[1:5] if c.strip()]
    if not parts:
        return None
    return ParsedCode(code=code, display=": ".join(parts)[:400])


_PARSERS = {"icd10": parse_icd10_line, "snomed": parse_snomed_line, "loinc": parse_loinc_line}


# --- streaming readers -------------------------------------------------------


def _open_text(path: str) -> IO:
    return open_bounded_text(path, errors="replace")


def iter_lines(path: str) -> Iterator[str]:
    with _open_text(path) as f:
        yield from f


# A release zip download is capped (``import_fetch`` bounds each line).
_MAX_ZIP_BYTES = 4 * 1024 * 1024 * 1024


def iter_url_lines(url: str) -> Iterator[str]:
    """Stream a (gzipped) text file line-by-line straight from a URL (``import_fetch``:
    pinned, redirects off, bounded inflation and line length)."""
    with public_get(url) as r:
        for line in split_lines(url_chunks(r, gzipped=url.endswith(".gz"))):
            yield line.decode("utf-8", "replace")


def _pick_zip_member(zf: zipfile.ZipFile, system: str) -> str | None:
    """Choose the right data file inside a release zip for the given code system.

    - **ICD-10-CM** (CMS zip): the *codes* file (``icd10cm_codes_YYYY.txt``) — not the
      addenda (changes only) or the fixed-width order file.
    - **SNOMED CT** (RF2 release zip): the ``sct2_Description`` Snapshot file (English).
    - **LOINC** (LOINC release zip): the main ``Loinc.csv`` (under ``LoincTable/``) — not
      the AnswerList / MapTo / SourceOrganization CSVs.
    Falls back to the largest matching file if nothing scores.
    """
    ext = ".csv" if system == "loinc" else ".txt"
    members = [i for i in zf.infolist() if i.filename.lower().endswith(ext)]
    if not members:
        return None

    def score(name: str) -> tuple:
        n = name.lower()
        base = n.rsplit("/", 1)[-1]
        if system == "icd10":
            return (
                "codes" in n and "addenda" not in n and "order" not in n,
                "codes" in n,
                "addenda" not in n and "order" not in n,
            )
        if system == "loinc":
            return (
                base == "loinc.csv",
                "loinctable" in n,
                base == "loinc.csv",
            )
        return (
            "sct2_description" in n and "snapshot" in n,
            "sct2_description" in n,
            "snapshot" in n,
        )

    best = max(members, key=lambda i: (score(i.filename), i.file_size))
    return best.filename


def _iter_zip(ref: str, system: str, is_url: bool) -> Iterator[str]:
    """Stream lines out of the right ``.txt`` inside a release zip. A URL zip is
    downloaded to a temp file first (zips need random access; can't stream-parse)."""
    tmp_path: str | None = None
    try:
        if is_url:
            fd = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
            tmp_path = fd.name
            with fd, public_get(ref) as r:
                copy_bounded(r.iter_bytes(CHUNK), fd, _MAX_ZIP_BYTES)
            zsrc: Any = tmp_path
        else:
            zsrc = ref
        with zipfile.ZipFile(zsrc) as zf:
            member = _pick_zip_member(zf, system)
            if member is None:
                raise ValueError("no .txt data file found inside the zip")
            with bounded(zf.open(member)) as f:
                for line in split_lines(file_chunks(f)):
                    yield line.decode("utf-8", "replace")
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def resolve_lines(ref: str, system: str, *, allow_local: bool = True) -> Iterator[str]:
    """Open a code dump as a line iterator from a URL or server path. Handles a
    release **zip** (extracts the right member for ``system``) as well as a plain
    ``.txt``/``.txt.gz``. ``allow_local=False`` (the admin HTTP-triggered path)
    forbids local file paths so it can't be turned into an arbitrary file read —
    only the CLI, run by the operator on the host, reads local paths."""
    is_url = ref.startswith("http://") or ref.startswith("https://")
    if not is_url and not allow_local:
        raise ValueError("a URL is required here; local file paths are only allowed via the CLI")
    if ref.lower().endswith(".zip"):
        return _iter_zip(ref, system, is_url)
    if is_url:
        return iter_url_lines(ref)
    return iter_lines(ref)


# --- upsert ------------------------------------------------------------------


async def upsert_codes(session: AsyncSession, system: str, codes: list[ParsedCode]) -> int:
    if not codes:
        return 0
    now = datetime.datetime.now(tz=datetime.UTC)
    # De-dup within the batch (same code can recur across release rows).
    by_code: dict[str, ParsedCode] = {}
    for c in codes:
        by_code[c.code] = c
    rows = [
        {
            "id": uuid.uuid4(),
            "system": system,
            "code": c.code,
            "display": c.display,
            "category": c.category,
            "created_at": now,
            "updated_at": now,
        }
        for c in by_code.values()
    ]
    stmt = pg_insert(MedicalCode.__table__).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["system", "code"],
        set_={
            "display": stmt.excluded.display,
            "category": stmt.excluded.category,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    await session.execute(stmt)
    return len(rows)


async def set_code_status(session: AsyncSession, source: str, **fields: Any) -> CodeSourceStatus:
    row = await session.get(CodeSourceStatus, source)
    if row is None:
        row = CodeSourceStatus(source=source)
        session.add(row)
    for k, v in fields.items():
        setattr(row, k, v)
    return row


async def import_code_dump(
    session: AsyncSession,
    *,
    system: str,
    lines: Iterator[str],
    max_items: int | None = None,
    # medical_codes is ~6 cols/row → keep rows*cols under asyncpg's 32767 limit.
    batch_size: int = 4000,
    track_status: bool = False,
) -> dict[str, int]:
    """Stream-parse a code dump and upsert in batches. Returns {seen, imported, skipped}."""
    parser = _PARSERS[system]
    seen = imported = skipped = 0
    batch: list[ParsedCode] = []

    async def flush() -> None:
        nonlocal imported, batch
        if batch:
            imported += await upsert_codes(session, system, batch)
            batch = []
        if track_status:
            await set_code_status(session, system, status="running", running_progress=imported)
        await session.commit()

    for line in lines:
        seen += 1
        parsed = parser(line)
        if parsed is None:
            skipped += 1
        else:
            batch.append(parsed)
        if len(batch) >= batch_size:
            await flush()
        if max_items is not None and imported + len(batch) >= max_items:
            break
    await flush()
    return {"seen": seen, "imported": imported, "skipped": skipped}
