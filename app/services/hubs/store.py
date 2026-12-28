"""Hub persistence: layouts under the family DEK, virtual template hubs, list/get.

A (condition record, template) pair with no row is VIRTUAL — ``r:<record>:<n>``, ``n`` its
index among that record's matches (the ported matcher yields at most one, so ``n`` is 0
today). A row carrying the same ``record_id`` and (encrypted) ``template_key`` SHADOWS the
virtual hub: that is how "Customize" and "Hide" persist, and deleting the row brings the
virtual hub back.
"""

from __future__ import annotations

import contextlib
import datetime
import re
import uuid
from collections import Counter
from dataclasses import dataclass, replace

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import FamilyMember
from app.models.hub import Hub
from app.models.record import MedicalRecord, RecordType
from app.models.report import ProfileShareLink
from app.schemas.hubs import HubOut, HubPayload, HubSummaryOut, HubWindow
from app.security.envelope import PRIVATE_UNREADABLE, FamilyCipher
from app.services.condition_identity import (
    ConditionKey,
    condition_key,
    is_active_condition,
    same_condition,
)
from app.services.hubs.templates import (
    HubTemplateDef,
    RecordFacts,
    default_tiles,
    hub_for_condition,
)
from app.services.members import get_member
from app.services.private_egress import SourceRef
from app.services.records import decrypt_concept

_VIRTUAL = re.compile(
    r"^r:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):(\d{1,2})$"
)


def virtual_id(record_id: uuid.UUID, n: int) -> str:
    return f"r:{record_id}:{n}"


def parse_virtual_id(hub_id: str) -> tuple[uuid.UUID, int] | None:
    m = _VIRTUAL.match(hub_id)
    if not m:
        return None
    return uuid.UUID(m.group(1)), int(m.group(2))


def encrypt_payload(cipher: FamilyCipher, hub: Hub, payload: HubPayload) -> None:
    cipher.assert_usable(for_write=True)
    if cipher.family_id != str(hub.family_id):
        raise PermissionError("cipher belongs to another family")
    hub.payload_ciphertext = cipher.encrypt_str(
        payload.model_dump_json(),
        context=hub.aad_context("payload_ciphertext"),
        private=hub.inherited_private,
    )


def decrypt_payload(cipher: FamilyCipher, hub: Hub) -> HubPayload:
    return HubPayload.model_validate_json(
        cipher.decrypt_str(hub.payload_ciphertext, context=hub.aad_context("payload_ciphertext"))
    )


async def member_in_family(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    # The name is not needed here, and reading a sealed one leaves an audit row that the
    # family locks refuse to start over.
    return await get_member(session, family_id, member_id, named=False)


@dataclass(frozen=True)
class ConditionRecord:
    id: uuid.UUID
    member_id: uuid.UUID
    title: str
    code: str | None
    ended_on: datetime.date | None
    private: bool
    code_system: str | None = None


def _condition(cipher: FamilyCipher, r: MedicalRecord) -> ConditionRecord:
    title = cipher.decrypt_str(r.title_ciphertext, context=r.aad_context("title_ciphertext"))
    code, _display = decrypt_concept(cipher, r)
    return ConditionRecord(
        id=r.id,
        member_id=r.member_id,
        title=title,
        code=code,
        ended_on=r.ended_on,
        private=bool(r.exclude_from_processing),
        code_system=r.code_system,
    )


def collapsed_virtual_ids(records: list[ConditionRecord], views: list[HubView]) -> set[uuid.UUID]:
    """Records whose template-derived (VIRTUAL) hub is left out because a copy of the same
    condition stands in for it.

    ``records`` is oldest-first (``condition_records``) and ``views`` the person's saved hubs.
    Per condition identity (active conditions only: a resolved episode is a legitimate
    recurrence) ONE record keeps its virtual hub: the oldest copy with a visible saved hub, else
    the oldest with a saved (hidden) one so a deliberate Hide stays hidden, else the oldest whose
    title matches a template, else the oldest. Display only: SAVED hubs are never dropped
    (customised, hidden and built hubs of any copy stay listed), nothing is deleted or merged,
    and a hub is still reachable by its id."""
    groups: list[list[tuple[ConditionRecord, ConditionKey]]] = []
    for r in records:
        if not is_active_condition(r.ended_on):
            continue
        key = condition_key(r.title, r.code_system, r.code)
        for group in groups:
            if same_condition(key, group[0][1]):
                group.append((r, key))
                break
        else:
            groups.append([(r, key)])
    visible = {v.record_id for v in views if not v.hidden and v.record_id is not None}
    saved = {v.record_id for v in views if v.record_id is not None}
    out: set[uuid.UUID] = set()
    for group in groups:
        if len(group) == 1:
            continue
        members = [r for r, _k in group]
        keeper = next(
            (r for r in members if r.id in visible),
            next(
                (r for r in members if r.id in saved),
                next((r for r in members if templates_for(r)), members[0]),
            ),
        )
        out.update(r.id for r in members if r is not keeper)
    return out


async def condition_records(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    locked: set[uuid.UUID] | None = None,
) -> list[ConditionRecord]:
    """The conditions these keys open; the ids of the others go into ``locked``."""
    rows = (
        await session.execute(
            select(MedicalRecord)
            .where(
                MedicalRecord.family_id == family_id,
                MedicalRecord.member_id == member_id,
                MedicalRecord.record_type == RecordType.condition,
            )
            .order_by(MedicalRecord.created_at, MedicalRecord.id)
        )
    ).scalars()
    out = []
    for r in rows:
        try:
            out.append(_condition(cipher, r))
        except PRIVATE_UNREADABLE:
            if locked is not None:
                locked.add(r.id)
    return out


def templates_for(rec: ConditionRecord) -> list[HubTemplateDef]:
    """The templates an ONGOING condition matches, in template order."""
    if rec.ended_on is not None:
        return []
    t = hub_for_condition(RecordFacts(record_type="condition", title=rec.title, code=rec.code))
    return [t] if t is not None else []


@dataclass
class HubView:
    id: str
    member_id: uuid.UUID
    record_id: uuid.UUID | None
    is_virtual: bool
    customized: bool
    hidden: bool
    position: int
    version: int
    payload: HubPayload
    inherited_private: bool = False
    row: Hub | None = None
    created_at: datetime.datetime | None = None
    updated_at: datetime.datetime | None = None
    restorable_id: str | None = None
    shadowed_id: str | None = None
    # The hub's private condition can't be opened with the keys at hand, so nobody can tell
    # whether its template would come back.
    condition_locked: bool = False

    def summary(self) -> HubSummaryOut:
        return HubSummaryOut(
            id=self.id,
            inherited_private=self.inherited_private,
            member_id=self.member_id,
            record_id=self.record_id,
            is_virtual=self.is_virtual,
            customized=self.customized,
            hidden=self.hidden,
            title=self.payload.title,
            tile_count=len(self.payload.tiles),
            position=self.position,
            # On the SUMMARY: an authorised read, never in a URL.
            template_key=self.payload.template_key,
            # Locked counts as restorable: "no" would offer to delete it for good instead.
            template_restorable=self.restorable_id is not None or self.condition_locked,
        )

    def out(self) -> HubOut:
        return HubOut(
            **self.summary().model_dump(),
            version=self.version,
            default_window=self.payload.default_window,
            tiles=self.payload.tiles,
            created_at=self.created_at,
            updated_at=self.updated_at,
        )


def restorable_virtual_id(rec: ConditionRecord | None, template_key: str | None) -> str | None:
    if rec is not None and template_key is not None:
        for n, template in enumerate(templates_for(rec)):
            if template.key == template_key:
                return virtual_id(rec.id, n)
    return None


def row_view(
    cipher: FamilyCipher, row: Hub, rec: ConditionRecord | None = None, *, locked: bool = False
) -> HubView:
    payload = decrypt_payload(cipher, row)
    return HubView(
        id=str(row.id),
        inherited_private=row.inherited_private or bool(rec and rec.private),
        member_id=row.member_id,
        record_id=row.record_id,
        is_virtual=False,
        customized=bool(row.customized),
        hidden=bool(row.hidden),
        position=row.position,
        version=row.version,
        payload=payload,
        restorable_id=restorable_virtual_id(rec, payload.template_key),
        shadowed_id=restorable_virtual_id(
            replace(rec, ended_on=None) if rec is not None else None, payload.template_key
        ),
        condition_locked=locked and payload.template_key is not None,
        row=row,
        # SQLite returns timestamptz values without tzinfo; create and replay must
        # serialize the same UTC timestamps. PostgreSQL keeps its timezone intact.
        created_at=(
            row.created_at
            if row.created_at.tzinfo is not None
            else row.created_at.replace(tzinfo=datetime.UTC)
        ),
        updated_at=(
            row.updated_at
            if row.updated_at.tzinfo is not None
            else row.updated_at.replace(tzinfo=datetime.UTC)
        ),
    )


def template_payload(t: HubTemplateDef, rec: ConditionRecord) -> HubPayload:
    return HubPayload(
        title=f"{t.label} — {rec.title}"[:120],
        template_key=t.key,
        default_window=HubWindow(preset="90d"),
        tiles=default_tiles(t),
    )


def _virtual_view(t: HubTemplateDef, rec: ConditionRecord, n: int, position: int) -> HubView:
    return HubView(
        id=virtual_id(rec.id, n),
        inherited_private=rec.private,
        member_id=rec.member_id,
        record_id=rec.id,
        is_virtual=True,
        customized=False,
        hidden=False,
        position=position,
        version=0,
        payload=template_payload(t, rec),
    )


async def _rows(session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID) -> list[Hub]:
    return list(
        (
            await session.execute(
                select(Hub)
                .where(Hub.family_id == family_id, Hub.member_id == member_id)
                .order_by(Hub.position, Hub.created_at, Hub.id)
            )
        ).scalars()
    )


def _sole_shadows(views: list[HubView]) -> list[HubView]:
    # Payloads are already open: count pairs once, never decrypt per listed hub.
    counts = Counter((v.record_id, v.payload.template_key) for v in views)
    for view in views:
        if counts[(view.record_id, view.payload.template_key)] != 1:
            view.restorable_id = None
            view.shadowed_id = None
    return views


async def _record_views(
    session: AsyncSession, cipher: FamilyCipher, family_id: uuid.UUID, rec: ConditionRecord
) -> list[HubView]:
    rows = (
        await session.execute(
            select(Hub)
            .where(
                Hub.family_id == family_id,
                Hub.member_id == rec.member_id,
                Hub.record_id == rec.id,
            )
            .order_by(Hub.position, Hub.created_at, Hub.id)
        )
    ).scalars()
    return _sole_shadows([row_view(cipher, row, rec) for row in rows])


async def list_views(
    session: AsyncSession, cipher: FamilyCipher, family_id: uuid.UUID, member_id: uuid.UUID
) -> list[HubView]:
    """Rows (incl. hidden ones — the client filters) then the un-shadowed virtual hubs."""
    locked: set[uuid.UUID] = set()
    records = await condition_records(session, cipher, family_id, member_id, locked)
    by_id = {r.id: r for r in records}
    views = []
    # A condition with a saved hub these keys can't open: its template hub may be that one, so
    # it isn't offered as untouched.
    hidden: set[uuid.UUID | None] = set()
    for r in await _rows(session, family_id, member_id):
        rec = by_id.get(r.record_id) if r.record_id is not None else None
        try:
            views.append(row_view(cipher, r, rec, locked=r.record_id in locked))
        except PRIVATE_UNREADABLE:
            hidden.add(r.record_id)
    views = _sole_shadows(views)
    for view in views:
        if view.record_id in hidden:
            view.restorable_id = view.shadowed_id = None
    dupes = collapsed_virtual_ids(records, views)
    shadowed = {
        (v.record_id, v.payload.template_key)
        for v in views
        if v.record_id is not None and v.payload.template_key
    }
    position = max((v.position for v in views), default=-1) + 1
    for rec in records:
        if rec.id in dupes or rec.id in hidden:
            continue
        for n, t in enumerate(templates_for(rec)):
            if (rec.id, t.key) in shadowed:
                continue
            views.append(_virtual_view(t, rec, n, position))
            position += 1
    return views


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "hub not found")


async def _virtual(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    n: int,
    *,
    exclude_private: bool = False,
) -> HubView:
    record = await session.get(MedicalRecord, record_id)
    if (
        record is None
        or record.family_id != family_id
        or record.record_type != RecordType.condition
    ):
        raise _not_found()
    await member_in_family(session, family_id, record.member_id)
    if exclude_private and record.exclude_from_processing:
        raise _not_found()
    rec = _condition(cipher, record)
    matches = templates_for(replace(rec, ended_on=None))
    if n >= len(matches):
        raise _not_found()
    t = matches[n]
    try:
        saved = await _record_views(session, cipher, family_id, rec)
    except PRIVATE_UNREADABLE:
        # Another hub of the condition doesn't open. Only when none that opens is the one asked
        # for may it be that one.
        for row in await _rows(session, family_id, rec.member_id):
            if row.record_id == rec.id:
                with contextlib.suppress(*PRIVATE_UNREADABLE):
                    view = row_view(cipher, row)
                    if view.payload.template_key == t.key:
                        return view
        raise
    for view in saved:
        if view.payload.template_key == t.key:
            return view  # customised/hidden: the row shadows the virtual hub
    if rec.ended_on is not None:
        raise _not_found()
    if exclude_private:
        # A shared block carries no positions; don't open other conditions for its ordering.
        return _virtual_view(t, rec, n, 0)
    views = await list_views(session, cipher, family_id, rec.member_id)
    # A duplicate condition's hub is collapsed out of the list but still opens by its id.
    return next((v for v in views if v.id == virtual_id(rec.id, n)), None) or _virtual_view(
        t, rec, n, 0
    )


async def get_view(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    hub_id: str,
    *,
    exclude_private: bool = False,
) -> HubView:
    if exclude_private:
        from app.services.hubs.egress import hub_blocked, private_hub_refusal

        if await hub_blocked(session, family_id=family_id, hub_id=hub_id):
            raise private_hub_refusal()
    parsed = parse_virtual_id(hub_id)
    if parsed is not None:
        return await _virtual(
            session, cipher, family_id, parsed[0], parsed[1], exclude_private=exclude_private
        )
    try:
        as_uuid = uuid.UUID(hub_id)
    except ValueError:
        raise _not_found() from None
    row = await session.get(Hub, as_uuid, populate_existing=True)
    if row is not None:
        if row.family_id != family_id:
            raise _not_found()
        await member_in_family(session, family_id, row.member_id)
        record = None
        if row.record_id is not None:
            record = await session.get(MedicalRecord, row.record_id)
            if record is None or record.family_id != family_id or record.member_id != row.member_id:
                raise _not_found()
            if exclude_private and record.exclude_from_processing:
                raise _not_found()
        if exclude_private:
            # Public payloads need this layout only, not sibling titles or alias ordering.
            return row_view(cipher, row)
        if record is not None and record.record_type == RecordType.condition:
            try:
                rec = _condition(cipher, record)
            except PRIVATE_UNREADABLE:
                return row_view(cipher, row, locked=True)  # the hub itself may still open
            try:
                views = await _record_views(session, cipher, family_id, rec)
            except PRIVATE_UNREADABLE:
                # Another hub of the condition, which may be its template's. This one can be
                # deleted, not reverted.
                return row_view(cipher, row)
            return next(v for v in views if v.id == str(row.id))
        return row_view(cipher, row)
    # A pre-hub favourite: a bare condition record id → that record's first virtual hub.
    return await _virtual(session, cipher, family_id, as_uuid, 0, exclude_private=exclude_private)


async def repoint_share_links(
    session: AsyncSession, family_id: uuid.UUID, old_ids: list[str], new_id: str
) -> None:
    await session.execute(
        update(ProfileShareLink)
        .where(ProfileShareLink.family_id == family_id, ProfileShareLink.hub_ref.in_(old_ids))
        .values(hub_ref=new_id)
    )


async def repoint_shadow_share_links(
    session: AsyncSession, family_id: uuid.UUID, view: HubView
) -> None:
    """Every materialising/moving write follows the same sole-shadow rule.

    Ended conditions can still resolve a saved shadow through their aliases, even though
    deleting that row cannot restore a virtual hub.
    """
    if view.shadowed_id is not None:
        await repoint_share_links(
            session, family_id, [view.shadowed_id, str(view.record_id)], view.id
        )


async def hub_source_metadata(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    hub_id: str,
    member_id: uuid.UUID | None = None,
) -> tuple[SourceRef, ...]:
    """Resolve aliases without selecting a layout or condition ciphertext.

    A template suffix is validated only after eligibility. Until its encrypted shadow
    can be resolved, all saved layouts bound to that condition must be eligible.
    """
    from app.services.private_egress import SourceRef

    parsed = parse_virtual_id(hub_id)
    try:
        identifier = parsed[0] if parsed else uuid.UUID(hub_id)
    except ValueError:
        raise _not_found() from None
    with session.no_autoflush:
        if parsed is None:
            row = (
                await session.execute(
                    select(Hub.id, Hub.member_id).where(
                        Hub.id == identifier,
                        Hub.family_id == family_id,
                    )
                )
            ).one_or_none()
            if row is not None:
                if member_id is not None and row.member_id != member_id:
                    raise _not_found()
                return (SourceRef("hubs", row.id, row.member_id),)
        record = (
            await session.execute(
                select(MedicalRecord.id, MedicalRecord.member_id).where(
                    MedicalRecord.id == identifier,
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.record_type == RecordType.condition,
                )
            )
        ).one_or_none()
        if record is None or (member_id is not None and record.member_id != member_id):
            raise _not_found()
        shadows = (
            await session.execute(
                select(Hub.id, Hub.member_id).where(
                    Hub.record_id == record.id,
                    Hub.family_id == family_id,
                )
            )
        ).all()
        return (
            SourceRef("medical_records", record.id, record.member_id),
            *(SourceRef("hubs", row.id, row.member_id) for row in shadows),
        )


async def inherited_for_record(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, record_id: uuid.UUID | None
) -> bool:
    if record_id is None:
        return False
    with session.no_autoflush:
        row = (
            await session.execute(
                select(MedicalRecord.exclude_from_processing)
                .where(
                    MedicalRecord.id == record_id,
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.member_id == member_id,
                )
                .with_for_update(read=True)
            )
        ).one_or_none()
        if row is None:
            raise _not_found()
        return bool(row.exclude_from_processing)
