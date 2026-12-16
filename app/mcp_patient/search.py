"""The two-tool retrieval façade (``search`` / ``fetch``) over the read tools.

Every match and every fetched item comes through the same private-filtered reads as the read
tools: a private row is never matched, listed or counted, and any id outside the token's
family answers ``not_found``. Ids:

``person:<member>``, ``metric:<member>:<series>``, ``lab:<member>:<analyte>``,
``record:<id>``, ``med:<id>``, ``doc:<id>``.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from app.api import documents as documents_api
from app.mcp import shape
from app.mcp.registry import Tool, ToolContext, ToolRefused
from app.mcp_patient.reads import (
    REGIMEN_FLAGS,
    Args,
    allowed,
    data_overview,
    document_view,
    documents,
    family_id,
    labs_view,
    link,
    measurement_summary,
    metric_link,
    metric_series,
    parse_metric,
    person,
    principal,
    read_records,
    record_view,
    regimen,
    regimen_link,
    regimen_view,
    tool,
)
from app.models.document import Document, ScanStatus
from app.models.lab import LabResult
from app.models.supplement import Supplement
from app.security.boundary import open_family_cipher
from app.security.envelope import PrivateSlotUnavailableError
from app.security.tno_metadata import hydrate_document_names, is_blinded
from app.services.cost_admission import (
    admit_mcp_patient_family_heavy,
    admit_mcp_patient_search,
)
from app.services.lab import decrypt_result
from app.services.private_egress import source_predicate
from app.services.retry_errors import retry_after_seconds

MAX_RESULTS = 50
# How many rows of each kind a search reads (newest first).
SCAN_LIMIT = 500
_ANALYTE = re.compile(r"[a-z0-9_]{1,60}")


class SearchArgs(Args):
    query: str = Field(min_length=2, max_length=100, description="Two characters or more.")


def _hit(kind: str, ident: str, title: str | None, url: str) -> dict[str, Any]:
    return {"id": ident, "kind": kind, "title": title, "url": url}


async def _search(ctx: ToolContext, args: SearchArgs) -> dict[str, Any]:
    # Its own closed per-grant budget before any read or decrypt: one search can
    # open the family key several times, on top of the general per-grant budget.
    try:
        await admit_mcp_patient_search(ctx.redis, ctx.extra["grant_id"])
        # And the family-wide heavy budget across every connection.
        await admit_mcp_patient_family_heavy(ctx.redis, ctx.extra["family_id"])
    except HTTPException as exc:
        retry = retry_after_seconds(exc.headers or {})
        code = "rate_limited" if exc.status_code == 429 else "security_store_unavailable"
        raise ToolRefused(code, {"retry_after_seconds": retry}) from None
    needle = args.query.casefold().strip()
    hits: list[dict[str, Any]] = []

    def matches(text: str | None) -> bool:
        return bool(text) and needle in str(text).casefold()

    if await allowed(ctx, "measurements"):
        for series in await metric_series(ctx, None):
            parsed = parse_metric(series["metric"])
            name = parsed[1] if parsed and parsed[1] else series["metric"].replace("_", " ")
            if matches(name):
                member = series["member_id"]
                hits.append(
                    _hit(
                        "metric",
                        f"metric:{member}:{series['metric']}",
                        series["label"],
                        metric_link(member, series["metric"]),
                    )
                )
    # Both regimen flags, as get_medications and fetch med: require.
    if await allowed(ctx, *REGIMEN_FLAGS):
        for item in await regimen(ctx, None, include_inactive=True):
            if matches(item.name):
                hits.append(
                    _hit("med", f"med:{item.id}", shape.fence(item.name), regimen_link(item))
                )
    if await allowed(ctx, "labs"):
        analytes = await lab_analytes(ctx)
        for member, analyte in analytes:
            if matches(analyte.replace("_", " ")) or matches(analyte):
                # A custom analyte slug is the patient's text: raw only inside the id.
                hits.append(
                    _hit(
                        "lab",
                        f"lab:{member}:{analyte}",
                        shape.fence(analyte),
                        link(f"/labs/{member}"),
                    )
                )
    if await allowed(ctx):
        for record in await read_records(ctx, limit=SCAN_LIMIT):
            if matches(record.title):
                view = record_view(record)
                hits.append(_hit("record", f"record:{record.id}", view["title"], view["url"]))
    if await allowed(ctx, "documents"):
        for doc in await documents(ctx, None, SCAN_LIMIT):
            if matches(doc.display_name or doc.filename):
                view = document_view(doc)
                hits.append(_hit("doc", f"doc:{doc.id}", view["name"], view["url"]))
    return {"results": hits[:MAX_RESULTS], "truncated": len(hits) > MAX_RESULTS}


class FetchArgs(Args):
    id: str = Field(min_length=1, max_length=300, description="An id from search.")


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _found(ident: str, title: str | None, url: str, data: dict[str, Any]) -> dict[str, Any]:
    if data.get("present") is False:
        return shape.absent("not_found")
    return {"id": ident, "title": title, "url": url, "data": data}


async def _fetch(ctx: ToolContext, args: FetchArgs) -> dict[str, Any]:
    kind, _, rest = args.id.partition(":")
    missing = shape.absent("not_found")
    fid = family_id(ctx)
    if kind in ("person", "metric", "lab"):
        member_text, _, key = rest.partition(":")
        member_id = _uuid(member_text)
        if member_id is None:
            return missing
        features = {"person": (), "metric": ("measurements",), "lab": ("labs",)}[kind]
        if not await allowed(ctx, *features):
            return shape.absent("feature_off")
        member = await person(ctx, member_id)
        if member is None:
            return missing
        if kind == "person":
            if key:
                return missing
            data = await data_overview(ctx, member_id)
            return _found(
                args.id, shape.fence(member.display_name), link(f"/people/{member_id}"), data
            )
        if kind == "metric":
            if parse_metric(key) is None:
                return missing
            data = await measurement_summary(ctx, member_id, key, 30)
            return _found(args.id, data.get("label"), metric_link(member_id, key), data)
        if not _ANALYTE.fullmatch(key):
            return missing
        data = await labs_view(ctx, member_id, key)
        return _found(args.id, shape.fence(key), link(f"/labs/{member_id}"), data)
    ident = _uuid(rest)
    if ident is None:
        return missing
    if kind == "record":
        if not await allowed(ctx):
            return shape.absent("feature_off")
        rows = await read_records(ctx, record_id=ident, limit=1)
        if not rows:
            return missing
        view = record_view(rows[0])
        return _found(args.id, view["title"], view["url"], {"present": True, **view})
    if kind == "med":
        if not await allowed(ctx, *REGIMEN_FLAGS):
            return shape.absent("feature_off")
        # The owner from Tier-0 columns first, private rows already excluded, then one read.
        owner = await ctx.session.scalar(
            select(Supplement.member_id).where(
                Supplement.id == ident,
                Supplement.family_id == fid,
                source_predicate("supplements", family_id=fid),
            )
        )
        if owner is None:
            return missing
        item = next(
            (i for i in await regimen(ctx, owner, include_inactive=True) if i.id == ident), None
        )
        if item is None:
            return missing
        view = regimen_view(item)
        return _found(args.id, view["name"], view["url"], {"present": True, **view})
    if kind == "doc":
        if not await allowed(ctx, "documents"):
            return shape.absent("feature_off")
        doc = await ctx.session.scalar(
            select(Document).where(
                Document.id == ident,
                Document.family_id == fid,
                source_predicate("documents", family_id=fid, check_scan=False),
                Document.scan_status != ScanStatus.blocked,
            )
        )
        if doc is None:
            return missing
        # The public API's own shaping: real names on a self-keyed family, and a missing
        # original reads as blocked, as the document list says.
        await hydrate_document_names(ctx.session, fid, [doc])
        view = document_view(documents_api._to_out(doc, []))
        return _found(args.id, view["name"], view["url"], {"present": True, **view})
    return missing


async def lab_analytes(ctx: ToolContext) -> list[tuple[uuid.UUID, str]]:
    """Each person's lab analyte keys, private results left out. A self-keyed family stores
    the key as a blind index: its name comes from one decrypted result of that index."""
    fid = family_id(ctx)
    pairs = (
        await ctx.session.execute(
            select(LabResult.member_id, LabResult.analyte)
            .where(LabResult.family_id == fid, source_predicate("lab_results", family_id=fid))
            .distinct()
        )
    ).all()
    blinded = sorted({(m, a) for m, a in pairs if is_blinded(a)}, key=str)
    names: dict[tuple[uuid.UUID, str], str] = {}
    if blinded:
        async with open_family_cipher(
            ctx.session, fid, principal(ctx), reason="mcp lab search", for_write=False
        ) as cipher:
            for member, token in blinded:
                row = await ctx.session.scalar(
                    select(LabResult)
                    .where(
                        LabResult.family_id == fid,
                        LabResult.member_id == member,
                        LabResult.analyte == token,
                        source_predicate("lab_results", family_id=fid),
                    )
                    .limit(1)
                )
                if row is None:
                    continue
                try:
                    data = decrypt_result(cipher, row, hydrate_orm=False)
                except PrivateSlotUnavailableError:
                    continue
                if data.get("analyte"):
                    names[(member, token)] = str(data["analyte"])
    out = {(m, names.get((m, a), a)) for m, a in pairs}
    return sorted(((m, a) for m, a in out if not is_blinded(a)), key=str)


TOOLS: tuple[Tool, ...] = (
    tool(
        "search",
        "Search",
        f"Find measurements, medications, lab analytes, records and documents by name (at "
        f"most {MAX_RESULTS} results). Each result's id works with fetch.",
        SearchArgs,
        _search,
    ),
    tool(
        "fetch",
        "Fetch",
        "Read one item by an id from search: person:<id>, metric:<person>:<series>, "
        "lab:<person>:<analyte>, record:<id>, med:<id> or doc:<id>.",
        FetchArgs,
        _fetch,
    ),
)
