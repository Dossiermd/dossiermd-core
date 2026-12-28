"""Lab / test-result logic: encrypt panels + analytes, auto-flag, trend.

Panel descriptive fields and every analyte's value/range/flag are Tier-1 — they
go through the audited crypto boundary. The analyte key and collection date stay
Tier-0 so an analyte's history can be trended without unwrapping a key.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import re
import uuid
from dataclasses import dataclass
from typing import cast, get_args

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.family import FamilyMember
from app.models.lab import LabPanel, LabResult, ResultFlag
from app.models.measurement import ObservationSource
from app.schemas import LabRefSource, LabResultOut
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import (
    blind_if_strict,
    candidate_index_tokens,
    is_blinded,
    is_tno_v3_family,
    open_tno_grant_cipher,
)
from app.services import phenoage
from app.services.history_pages import (
    DerivedHistoryTooLarge,
    HistoryPage,
    child_cost,
    history_scope,
    preflight_rows,
    read_history_page,
)
from app.services.read_budgets import DERIVED_HISTORY_BYTE_CAP, DERIVED_HISTORY_ROW_CAP


@dataclass
class ResultInput:
    analyte: str
    value: float | None = None
    value_text: str | None = None
    unit: str | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: str | None = None
    # "report" | "user" | "suggested"; kept only while the row carries a range.
    ref_source: str | None = None
    flag: ResultFlag | None = None  # the report's own flag; auto-computed if omitted
    notes: str | None = None


# A tuple, not a set: `in` compares by equality, so a malformed archive value can't raise.
_REF_SOURCES: tuple[str, ...] = get_args(LabRefSource)


@dataclass
class PanelContent:
    panel_name: str
    lab_name: str | None = None
    notes: str | None = None


def compute_flag(
    value: float | None,
    ref_low: float | None,
    ref_high: float | None,
) -> ResultFlag:
    """Auto-flag a numeric value against the result's OWN reference range.

    Never critical: "critical" comes only from the report itself, recorded by the person as
    the result's flag — our catalogue no longer judges a value."""
    if value is None:
        return ResultFlag.indeterminate
    if ref_low is None and ref_high is None:
        return ResultFlag.indeterminate
    if ref_low is not None and value < ref_low:
        return ResultFlag.low
    if ref_high is not None and value > ref_high:
        return ResultFlag.high
    return ResultFlag.normal


# After `_norm_qualitative`, "<0.5" reads "0 5" — a numeric pair belongs in
# value/ref_low/ref_high, so the qualitative comparison declines to judge it.
_NUMERIC_RE = re.compile(r"^\d+(\s\d+)*$")

# Tokens a qualitative reference range uses to mean "nothing found". A `value_text` that is
# ALSO one of these matches the expectation (→ normal); one that is not is outside it
# (→ abnormal). Deliberately a closed set: if the reference isn't recognisably a
# negative-expectation, we return `indeterminate` rather than guess at the clinical meaning
# of two arbitrary strings.
_QUALITATIVE_NEGATIVE = frozenset(
    {
        "negative",
        "non reactive",
        "nonreactive",
        "not reactive",
        "not detected",
        "none detected",
        "no growth",
        "absent",
        "nil",
        "none",
        "normal",
    }
)


def _norm_qualitative(s: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace — 'Non-reactive', 'NON REACTIVE'
    and 'non_reactive' all normalise to the same token."""
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def compute_qualitative_flag(value_text: str | None, ref_text: str | None) -> ResultFlag:
    """Flag a text result (no number) against a text reference.

    A REACTIVE hepatitis serology against a 'Non-reactive' reference is the single most
    important result a panel can carry, and it has no numeric value at all — so it must never
    fall through to `normal`. Returns `indeterminate` whenever the comparison isn't safely
    decidable; a false 'normal' is the one outcome that must not happen.
    """
    if not value_text or not ref_text:
        return ResultFlag.indeterminate
    v, r = _norm_qualitative(value_text), _norm_qualitative(ref_text)
    if not v or not r:
        return ResultFlag.indeterminate
    # A numeric-looking pair belongs in value/ref_low/ref_high, not here — don't guess.
    if _NUMERIC_RE.match(v) or _NUMERIC_RE.match(r):
        return ResultFlag.indeterminate
    if v == r:
        return ResultFlag.normal
    if r in _QUALITATIVE_NEGATIVE:
        return ResultFlag.normal if v in _QUALITATIVE_NEGATIVE else ResultFlag.abnormal
    return ResultFlag.indeterminate


def auto_flag(
    value: float | None,
    ref_low: float | None,
    ref_high: float | None,
    value_text: str | None = None,
    ref_text: str | None = None,
) -> ResultFlag:
    """The flag a result carries when the person hasn't recorded the report's own flag: the
    value against the result's own range only. No range and no report flag ⇒ indeterminate.

    TWIN: the preview twins (web `lib/labs.ts`, Android `ui/LabsScreen.kt`, iOS
    `Screens/LabsScreen.swift`) mirror this check order; the shared vectors are the `row_flag`
    block of `tests/fixtures/lab_reference_ranges_v1.json`."""
    if value is None:
        return compute_qualitative_flag(value_text, ref_text)
    return compute_flag(value, ref_low, ref_high)


def resolve_flag(data: dict, analyte: str) -> ResultFlag:
    """The flag to DISPLAY for a stored result.

    Flags used to be stamped once at write time and never revisited, which made them go stale
    in two ways: a catalog threshold fix never reached already-written rows (the
    haematocrit incident), and the original write-time bug stamped every
    qualitative result `normal`. Deriving on read fixes all history at once with no
    decrypt-and-rewrite migration — including the removal of the catalogue's panic
    thresholds: an old automatic `critical_*` now reads against the result's own range.

    The stored flag is honoured ONLY when the person recorded it from the report
    (`flag_source == "user"`); it stays in the payload as that channel and to keep the portable
    archive self-describing. Rows written before `flag_source` existed were all auto-stamped
    (no client had ever sent `flag`), so recomputing them is a correction, never a loss of
    intent. ``analyte`` no longer changes the answer (the catalogue judged nothing else); the
    parameter keeps every lab read path calling this one function.
    """
    recorded = report_flag(data)
    if recorded is not None:
        return recorded
    if data.get("flag_source") == "user":  # unknown flag value in an old/hand-edited payload
        return ResultFlag.indeterminate
    return auto_flag(
        data.get("value"),
        data.get("ref_low"),
        data.get("ref_high"),
        data.get("value_text"),
        data.get("ref_text"),
    )


def report_flag(data: dict) -> ResultFlag | None:
    """The flag the person recorded from the report (`flag_source == "user"`), else None."""
    if data.get("flag_source") != "user":
        return None
    try:
        return ResultFlag(data.get("flag", "indeterminate"))
    except ValueError:
        return None


def stored_ref_source(data: dict) -> LabRefSource | None:
    """A stored range source, or None for anything outside the three (never guessed)."""
    source = data.get("ref_source")
    return cast(LabRefSource, source) if source in _REF_SOURCES else None


def _has_range(r: ResultInput) -> bool:
    return r.ref_low is not None or r.ref_high is not None or bool((r.ref_text or "").strip())


def _result_data(r: ResultInput) -> dict:
    user_set = r.flag is not None
    flag = (
        r.flag if user_set else auto_flag(r.value, r.ref_low, r.ref_high, r.value_text, r.ref_text)
    )
    return {
        "analyte": r.analyte,
        "value": r.value,
        "value_text": r.value_text,
        "unit": r.unit,
        "ref_low": r.ref_low,
        "ref_high": r.ref_high,
        "ref_text": r.ref_text,
        # Where the range came from — only while there IS a range, so a source never
        # outlives the range it described.
        "ref_source": r.ref_source if _has_range(r) and r.ref_source in _REF_SOURCES else None,
        "flag": flag.value,
        # Which channel the flag came from, so `resolve_flag` knows whether it may recompute.
        "flag_source": "user" if user_set else "auto",
        "notes": r.notes,
    }


async def create_panel(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    panel_type: str,
    collected_on: datetime.date,
    fasting: bool,
    source: ObservationSource,
    document_id: uuid.UUID | None,
    content: PanelContent,
    results: list[ResultInput],
    principal: Principal,
    exclude_from_processing: bool = False,
) -> LabPanel:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if document_id is not None and not exclude_from_processing:
        # A panel read from a private document is private too, as `update_panel` and
        # document linking already decide: the archive and the offline viewer read
        # the panel's own flag, and a tno_v3 family seals it in the private slot.
        from app.services.private_egress import SourceRef as EgressSource
        from app.services.private_egress import source_inherits_private

        exclude_from_processing = await source_inherits_private(
            session,
            family_id=family_id,
            source=EgressSource("documents", document_id, member_id),
        )
    async with open_family_cipher(
        session, family_id, principal, reason="record lab panel"
    ) as cipher:
        panel_id = uuid.uuid4()
        panel = LabPanel(
            id=panel_id,
            family_id=family_id,
            member_id=member_id,
            document_id=document_id,
            panel_type=blind_if_strict(cipher, "panel_type", panel_type),
            collected_on=collected_on,
            fasting=fasting,
            source=source,
            exclude_from_processing=exclude_from_processing,
            panel_name_ciphertext=b"",
        )
        if cipher.strict_versioned:
            panel.panel_name_ciphertext = cipher.encrypt_str(
                json.dumps({"panel_name": content.panel_name, "panel_type": panel_type}),
                context=panel.aad_context("panel_name_ciphertext"),
                private=exclude_from_processing,
            )
        else:
            panel.panel_name_ciphertext = cipher.encrypt_str(
                content.panel_name,
                context=panel.aad_context("panel_name_ciphertext"),
                private=exclude_from_processing,
            )
        if content.lab_name:
            panel.lab_name_ciphertext = cipher.encrypt_str(
                content.lab_name,
                context=panel.aad_context("lab_name_ciphertext"),
                private=exclude_from_processing,
            )
        if content.notes:
            panel.notes_ciphertext = cipher.encrypt_str(
                content.notes,
                context=panel.aad_context("notes_ciphertext"),
                private=exclude_from_processing,
            )
        session.add(panel)

        created_results: list[tuple[LabResult, str]] = []
        for r in results:
            stored_analyte = blind_if_strict(cipher, "analyte", r.analyte)
            result = LabResult(
                id=uuid.uuid4(),
                panel_id=panel.id,
                family_id=family_id,
                member_id=member_id,
                analyte=stored_analyte,
                collected_on=collected_on,
                data_ciphertext=b"",
            )
            result.data_ciphertext = cipher.encrypt_str(
                json.dumps(_result_data(r)),
                context=result.aad_context("data_ciphertext"),
                private=exclude_from_processing,
            )
            session.add(result)
            created_results.append((result, r.analyte))
        await session.flush()
        if cipher.strict_versioned:
            set_committed_value(panel, "panel_type", panel_type)
            for res_row, raw_analyte in created_results:
                set_committed_value(res_row, "analyte", raw_analyte)

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.lab_panel_create,
        family_id=family_id,
        resource=str(panel.id),
    )
    return panel


async def update_panel(
    session: AsyncSession,
    panel: LabPanel,
    *,
    principal: Principal,
    content: PanelContent | None = None,
    results: list[ResultInput] | None = None,
    **fields: object,
) -> LabPanel:
    """Edit a recorded panel in place. Tier-0 fields patch individually; the Tier-1 content
    and the result rows are re-encrypted/replaced wholesale inside ONE boundary open.

    Results are replaced rather than merged because a panel is edited as one unit (the
    exercise-session precedent) — the editor always holds every row, so a merge would only
    add a way for the two to disagree.
    """
    from app.schemas.record_explanations import SourceRef
    from app.security.locks import acquire_family_crypto_lock
    from app.services.record_explanations.lifecycle import invalidate_source

    await acquire_family_crypto_lock(session, panel.family_id, blocking=True)
    await session.refresh(panel)
    if panel.exclude_from_processing:
        # An edit replaces what is stored, so a private panel is opened first: without its key
        # nothing here may overwrite it or make it public.
        async with open_family_cipher(
            session, panel.family_id, principal, reason="edit lab panel"
        ) as cipher:
            decrypt_panel(cipher, panel, hydrate_orm=False)
    from app.services.private_egress import SourceRef as EgressSource
    from app.services.private_egress import source_inherits_private

    inherited = False
    document_ids = {panel.document_id, fields.get("document_id")}
    for document_id in sorted(d for d in document_ids if isinstance(d, uuid.UUID)):
        inherited = (
            await source_inherits_private(
                session,
                family_id=panel.family_id,
                source=EgressSource("documents", document_id, panel.member_id),
            )
            or inherited
        )
    if "exclude_from_processing" in fields:
        await invalidate_source(session, panel.family_id, SourceRef(kind="lab_panel", id=panel.id))
    prev_private = bool(panel.exclude_from_processing)
    raw_new_panel_type = (
        str(fields["panel_type"])
        if "panel_type" in fields and fields["panel_type"] is not None
        else None
    )
    for key, value in fields.items():
        if key == "panel_type":
            continue
        if key == "document_id" or value is not None:
            setattr(panel, key, value)

    if inherited:
        panel.exclude_from_processing = True
    privacy_changed = bool(panel.exclude_from_processing) != prev_private
    if privacy_changed and panel.exclude_from_processing:
        # ADR-0061: a device-sealed copy that showed this panel goes now.
        await _retire_sealed_panel(session, panel)

    if (
        content is not None
        or results is not None
        or raw_new_panel_type is not None
        or privacy_changed
    ):
        async with open_family_cipher(
            session, panel.family_id, principal, reason="edit lab panel"
        ) as cipher:
            eff_content = content
            pt_plain: str | None = raw_new_panel_type
            if eff_content is None and (
                privacy_changed or (raw_new_panel_type is not None and cipher.strict_versioned)
            ):
                eff_content = decrypt_panel(cipher, panel)
                if pt_plain is None:
                    pt_plain = panel.panel_type
            elif eff_content is not None and cipher.strict_versioned and pt_plain is None:
                decrypt_panel(cipher, panel)
                pt_plain = panel.panel_type
            if raw_new_panel_type is not None:
                panel.panel_type = blind_if_strict(cipher, "panel_type", raw_new_panel_type)
            if eff_content is not None:
                new_priv = bool(panel.exclude_from_processing)
                if cipher.strict_versioned:
                    panel.panel_name_ciphertext = cipher.encrypt_str(
                        json.dumps(
                            {
                                "panel_name": eff_content.panel_name,
                                "panel_type": pt_plain or panel.panel_type,
                            }
                        ),
                        context=panel.aad_context("panel_name_ciphertext"),
                        private=new_priv,
                    )
                else:
                    panel.panel_name_ciphertext = cipher.encrypt_str(
                        eff_content.panel_name,
                        context=panel.aad_context("panel_name_ciphertext"),
                        private=new_priv,
                    )
                panel.lab_name_ciphertext = (
                    cipher.encrypt_str(
                        eff_content.lab_name,
                        context=panel.aad_context("lab_name_ciphertext"),
                        private=new_priv,
                    )
                    if eff_content.lab_name
                    else None
                )
                panel.notes_ciphertext = (
                    cipher.encrypt_str(
                        eff_content.notes,
                        context=panel.aad_context("notes_ciphertext"),
                        private=new_priv,
                    )
                    if eff_content.notes
                    else None
                )
            rebuilt_rows: list[tuple[LabResult, str]] = []
            if results is not None:
                for old in (
                    (await session.execute(select(LabResult).where(LabResult.panel_id == panel.id)))
                    .scalars()
                    .all()
                ):
                    await session.delete(old)
                await session.flush()
                for r in results:
                    row = LabResult(
                        panel_id=panel.id,
                        family_id=panel.family_id,
                        member_id=panel.member_id,
                        analyte=blind_if_strict(cipher, "analyte", r.analyte),
                        collected_on=panel.collected_on,
                        data_ciphertext=b"",
                    )
                    session.add(row)
                    await session.flush()
                    row.data_ciphertext = cipher.encrypt_str(
                        json.dumps(_result_data(r)),
                        context=row.aad_context("data_ciphertext"),
                        private=bool(panel.exclude_from_processing),
                    )
                    rebuilt_rows.append((row, r.analyte))
            elif privacy_changed:
                new_priv = bool(panel.exclude_from_processing)
                existing_results = (
                    (await session.execute(select(LabResult).where(LabResult.panel_id == panel.id)))
                    .scalars()
                    .all()
                )
                for row in existing_results:
                    pt_res = cipher.decrypt(
                        row.data_ciphertext, context=row.aad_context("data_ciphertext")
                    )
                    row.data_ciphertext = cipher.encrypt(
                        pt_res, context=row.aad_context("data_ciphertext"), private=new_priv
                    )
            if cipher.strict_versioned:
                await session.flush()
                if pt_plain is not None:
                    set_committed_value(panel, "panel_type", pt_plain)
                for row_obj, raw_analyte in rebuilt_rows:
                    set_committed_value(row_obj, "analyte", raw_analyte)
    if results is None and fields.get("collected_on") is not None:
        # The date is denormalised onto every result row so a trend can be ordered without a
        # key — if it moves on the panel it must move on the results too, or the chart and the
        # panel disagree about when the sample was taken. Only when the rows weren't just
        # rebuilt above (those are already stamped with the new date), but INDEPENDENTLY of
        # whether panel content changed — an `elif` here silently skipped the sync whenever a
        # caller patched the date and a name together.
        for row in (
            (await session.execute(select(LabResult).where(LabResult.panel_id == panel.id)))
            .scalars()
            .all()
        ):
            row.collected_on = panel.collected_on

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.lab_panel_update,
        family_id=panel.family_id,
        resource=str(panel.id),
    )
    return panel


def decrypt_panel(
    cipher: FamilyCipher, panel: LabPanel, *, hydrate_orm: bool = True
) -> PanelContent:
    raw_name = cipher.decrypt_str(
        panel.panel_name_ciphertext, context=panel.aad_context("panel_name_ciphertext")
    )
    # Asked of the family, not of ``panel_type``: a row read twice in one request already holds
    # the real type, and its name is still the stored JSON.
    if cipher.strict_versioned and raw_name.startswith("{"):
        parsed = json.loads(raw_name)
        if "panel_type" in parsed and hydrate_orm:
            set_committed_value(panel, "panel_type", str(parsed["panel_type"]))
        raw_name = str(parsed.get("panel_name", ""))
    return PanelContent(
        panel_name=raw_name,
        lab_name=(
            cipher.decrypt_str(
                panel.lab_name_ciphertext, context=panel.aad_context("lab_name_ciphertext")
            )
            if panel.lab_name_ciphertext
            else None
        ),
        notes=(
            cipher.decrypt_str(
                panel.notes_ciphertext, context=panel.aad_context("notes_ciphertext")
            )
            if panel.notes_ciphertext
            else None
        ),
    )


def decrypt_result(cipher: FamilyCipher, result: LabResult, *, hydrate_orm: bool = True) -> dict:
    data = json.loads(
        cipher.decrypt_str(result.data_ciphertext, context=result.aad_context("data_ciphertext"))
    )
    if is_blinded(result.analyte) and "analyte" in data and hydrate_orm:
        set_committed_value(result, "analyte", str(data["analyte"]))
    return data


async def list_panels(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
    *,
    limit: int | None = None,
    exclude_private: bool = False,
    panel_id: uuid.UUID | None = None,
) -> list[tuple[LabPanel, PanelContent, list[tuple[LabResult, dict]]]]:
    """Decrypted panels (with results), newest-first. ``limit`` caps rows to the
    most-recent N panels (the order is already desc); ``panel_id`` reads exactly one
    (re-reading one panel no longer decrypts every panel of the person)."""
    pstmt = select(LabPanel).where(LabPanel.family_id == family_id)
    if exclude_private:
        from app.services.private_egress import source_predicate

        pstmt = pstmt.where(source_predicate("lab_panels", family_id=family_id))
    if member_id is not None:
        pstmt = pstmt.where(LabPanel.member_id == member_id)
    if panel_id is not None:
        pstmt = pstmt.where(LabPanel.id == panel_id)
    pstmt = pstmt.order_by(LabPanel.collected_on.desc())
    if limit is not None:
        pstmt = pstmt.limit(limit)
    panels = list((await session.execute(pstmt)).scalars())
    return await _decrypt_panels(session, family_id, principal, panels)


async def list_panels_page(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
    *,
    route: str,
    limit: int,
    cursor: str | None,
    exclude_private: bool = False,
    for_write: bool = True,
) -> HistoryPage[tuple[LabPanel, PanelContent, list[tuple[LabResult, dict]]]]:
    """One keyset page of panels: the source policy and family/member filters apply
    BEFORE the limit, and the page's results are counted before any is loaded.

    ``for_write=False`` decrypts under a read lease (the family's SHARED crypto lock), for a
    caller that reads several domains in one transaction and writes nothing after (the patient
    MCP read tools and prompts): a shared lock is never upgraded to the writer's."""
    where = [LabPanel.family_id == family_id]
    if exclude_private:
        from app.services.private_egress import source_predicate

        where.append(source_predicate("lab_panels", family_id=family_id))
    if member_id is not None:
        where.append(LabPanel.member_id == member_id)
    page = await read_history_page(
        session,
        model=LabPanel,
        where=where,
        date_key=LabPanel.collected_on,
        date_kind="date",
        scope=history_scope(route, family_id, member=member_id, private=exclude_private),
        limit=limit,
        cursor=cursor,
        ciphertext=[
            LabPanel.panel_name_ciphertext,
            LabPanel.lab_name_ciphertext,
            LabPanel.notes_ciphertext,
        ],
        children=[child_cost(LabResult.panel_id, LabResult.id, [LabResult.data_ciphertext])],
    )
    return HistoryPage(
        await _decrypt_panels(session, family_id, principal, page.items, for_write=for_write),
        page.next_cursor,
    )


async def _decrypt_panels(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    panels: list[LabPanel],
    *,
    for_write: bool = True,
) -> list[tuple[LabPanel, PanelContent, list[tuple[LabResult, dict]]]]:
    if not panels:
        return []

    panel_ids = [p.id for p in panels]
    results = list(
        (
            await session.execute(select(LabResult).where(LabResult.panel_id.in_(panel_ids)))
        ).scalars()
    )
    by_panel: dict[uuid.UUID, list[LabResult]] = {}
    for r in results:
        by_panel.setdefault(r.panel_id, []).append(r)

    out: list[tuple[LabPanel, PanelContent, list[tuple[LabResult, dict]]]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="read lab panels", for_write=for_write
    ) as cipher:
        hydrations: list[tuple[object, str, str]] = []

        def _decrypt_all() -> list[tuple[LabPanel, PanelContent, list[tuple[LabResult, dict]]]]:
            # One thread hop for the whole decrypt loop (AES-GCM releases the GIL) so a
            # large panel/result set doesn't stall the event loop.
            decoded_panels: list[tuple[LabPanel, PanelContent, list[tuple[LabResult, dict]]]] = []
            for p in panels:
                try:
                    raw_pname = cipher.decrypt_str(
                        p.panel_name_ciphertext, context=p.aad_context("panel_name_ciphertext")
                    )
                    if is_blinded(p.panel_type) and raw_pname.startswith("{"):
                        parsed_pt = json.loads(raw_pname)
                        if "panel_type" in parsed_pt:
                            hydrations.append((p, "panel_type", str(parsed_pt["panel_type"])))
                    content = decrypt_panel(cipher, p, hydrate_orm=False)
                    decoded: list[tuple[LabResult, dict]] = []
                    for r in by_panel.get(p.id, []):
                        rdata = decrypt_result(cipher, r, hydrate_orm=False)
                        if is_blinded(r.analyte) and "analyte" in rdata:
                            hydrations.append((r, "analyte", str(rdata["analyte"])))
                        decoded.append((r, rdata))
                except PrivateSlotUnavailableError:
                    if cipher._dk_private is None:
                        continue
                    raise
                decoded_panels.append((p, content, decoded))
            return decoded_panels

        out = await asyncio.to_thread(_decrypt_all)
        for obj, attr, val in hydrations:
            set_committed_value(obj, attr, val)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.lab_read,
        family_id=family_id,
        reason=f"read {len(out)} panels",
    )
    return out


async def analyte_series_page(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    analyte: str,
    principal: Principal,
    *,
    limit: int,
    cursor: str | None,
    exclude_private: bool = False,
) -> HistoryPage[tuple[LabResult, dict]]:
    """One keyset page of an analyte's results, newest ``(collected_on, id)`` first; the page
    is returned in ascending order for charting. Result ids identify points across pages.
    ``exclude_private`` applies the result/panel source predicate in SQL, before the limit, so
    a private panel's result is never paged, counted or decrypted (egress readers)."""
    analyte_filter = [analyte]
    if await is_tno_v3_family(session, family_id):
        tc = await open_tno_grant_cipher(session, family_id)
        try:
            analyte_filter = candidate_index_tokens(tc, "analyte", analyte)
        finally:
            tc.close()
    where = [
        LabResult.family_id == family_id,
        LabResult.member_id == member_id,
        LabResult.analyte.in_(analyte_filter)
        if len(analyte_filter) > 1
        else LabResult.analyte == analyte,
    ]
    filters: dict[str, object] = {"member": member_id, "analyte": analyte}
    if exclude_private:
        from app.services.private_egress import source_predicate

        where.append(source_predicate("lab_results", family_id=family_id))
        filters["private"] = True
    page = await read_history_page(
        session,
        model=LabResult,
        where=where,
        date_key=LabResult.collected_on,
        date_kind="date",
        scope=history_scope("lab-results", family_id, **filters),
        limit=limit,
        cursor=cursor,
        ciphertext=[LabResult.data_ciphertext],
    )
    rows = list(reversed(page.items))
    if not rows:
        return HistoryPage([], page.next_cursor)
    async with open_family_cipher(
        session, family_id, principal, reason="read analyte trend", for_write=False
    ) as cipher:
        out: list[tuple[LabResult, dict]] = []
        for r in rows:
            try:
                out.append((r, decrypt_result(cipher, r)))
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.lab_read,
        family_id=family_id,
    )
    return HistoryPage(out, page.next_cursor)


class ClinicalHistoryTooLarge(RuntimeError):
    """Too much lab history to compute a derived estimate (422 clinical_history_too_large)."""


async def phenoage_for_member(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    *,
    as_of: datetime.date | None = None,
) -> phenoage.PhenoAgeResult | None:
    """Biological age from the member's most recent bloodwork, or None.

    Returns None whenever the estimate would be a guess — no age at all, or any of the nine
    markers missing/stale. `compute_phenoage` never imputes, so a partial panel yields
    nothing rather than a number with invented inputs.

    Age falls back to `birth_year` when there is no full `birth_date`. Plenty of people are
    recorded year-only — every non-login relative in the tree can be (`sex`/`birth_year`/
    `is_deceased`) — and demanding a full date would exclude exactly them for no benefit: the
    age coefficient is 0.0804/year, so a mid-year approximation moves the estimate by well
    under a month.

    Only the nine PhenoAge analytes are read, and only within the freshness window: this
    opens the crypto boundary ONCE for the whole set, like `analyte_series` does.
    """
    member = await session.get(FamilyMember, member_id)
    if member is None or member.family_id != family_id:
        return None
    today = as_of or datetime.date.today()
    if member.birth_date is not None:
        age_years = (today - member.birth_date).days / 365.25
    elif member.birth_year is not None:
        # Assume mid-year (1 July) — the least-wrong point estimate for a year-only birth.
        age_years = (today - datetime.date(member.birth_year, 7, 1)).days / 365.25
    else:
        return None
    if age_years <= 0:
        return None

    analytes = [m.analyte for m in phenoage.MARKERS]
    if await is_tno_v3_family(session, family_id):
        # A self-keyed family's column holds each analyte's blind index, not its key.
        tc = await open_tno_grant_cipher(session, family_id)
        try:
            analytes = [t for a in analytes for t in candidate_index_tokens(tc, "analyte", a)]
        finally:
            tc.close()
    cutoff = today - datetime.timedelta(days=phenoage.DEFAULT_WINDOW_DAYS)
    # Results must sit on a panel of the same family and person, and the whole
    # candidate set is admitted from ids + ciphertext lengths (≤ 10,000 rows / 8 MiB) before
    # any ciphertext is read. No "latest panel" shortcut: an older usable marker counts.
    try:
        rows = await preflight_rows(
            session,
            select(LabResult)
            .join(LabPanel, LabResult.panel_id == LabPanel.id)
            .where(
                LabResult.family_id == family_id,
                LabResult.member_id == member_id,
                LabPanel.family_id == family_id,
                LabPanel.member_id == member_id,
                LabResult.analyte.in_(analytes),
                LabResult.collected_on >= cutoff,
                LabResult.collected_on <= today,
            ),
            model=LabResult,
            ciphertext=[LabResult.data_ciphertext],
            row_cap=DERIVED_HISTORY_ROW_CAP,
            byte_cap=DERIVED_HISTORY_BYTE_CAP,
        )
    except DerivedHistoryTooLarge as exc:
        raise ClinicalHistoryTooLarge() from exc
    if not rows:
        return None

    async with open_family_cipher(
        session, family_id, principal, reason="compute biological age", for_write=False
    ) as cipher:
        values: list[phenoage.LabValue] = []
        for r in rows:
            try:
                d = decrypt_result(cipher, r)
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
            v = d.get("value")
            if isinstance(v, (int, float)):
                values.append(
                    phenoage.LabValue(
                        analyte=r.analyte,
                        value=float(v),
                        unit=d.get("unit"),
                        collected_on=r.collected_on,
                    )
                )
    markers = phenoage.markers_from_lab_results(values, age_years, as_of=today)
    result = phenoage.compute_phenoage(markers)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.lab_read,
        family_id=family_id,
        reason=f"biological age: {('computed' if result else 'insufficient markers')}",
    )
    return result


async def _retire_sealed_panel(session: AsyncSession, panel: LabPanel) -> None:
    from app.services.outward import retire_sealed_for_sources
    from app.services.private_egress import SourceRef as EgressSource

    await retire_sealed_for_sources(
        session,
        family_id=panel.family_id,
        refs=[EgressSource("lab_panels", panel.id, panel.member_id)],
    )


async def delete_panel(session: AsyncSession, panel: LabPanel, principal: Principal) -> None:
    from app.schemas.record_explanations import SourceRef
    from app.services.record_explanations.lifecycle import invalidate_source

    await invalidate_source(session, panel.family_id, SourceRef(kind="lab_panel", id=panel.id))
    await _retire_sealed_panel(session, panel)
    await session.delete(panel)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.lab_panel_delete,
        family_id=panel.family_id,
        resource=str(panel.id),
    )


def result_out(result: LabResult, data: dict) -> LabResultOut:
    return LabResultOut(
        id=result.id,
        analyte=result.analyte,
        value=data.get("value"),
        value_text=data.get("value_text"),
        unit=data.get("unit"),
        ref_low=data.get("ref_low"),
        ref_high=data.get("ref_high"),
        ref_text=data.get("ref_text"),
        ref_source=stored_ref_source(data),
        # Derived on read, not read from storage — see `resolve_flag`.
        flag=resolve_flag(data, result.analyte),
        report_flag=report_flag(data),
        notes=data.get("notes"),
    )
