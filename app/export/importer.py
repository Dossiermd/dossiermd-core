"""Import a tree export into an existing unit.

Reconstructs people + biological relationships (and optionally medical records)
from a ``dossiermd.export.v1`` document into the *caller's* unit. Useful for
migrating a tree mapped elsewhere or seeding from a relative's export.

This is additive and id-remapping: imported members get fresh ids in the target
unit (so it never collides with existing data), and relationships/records are
rewritten against the new ids. Imported people are plain persons — never marked
``is_self`` and never linked to a login — and records are re-encrypted under the
target unit's DEK through the crypto boundary.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.family import BiologicalSex, FamilyMember
from app.models.relationship import MemberRelationship, RelationType
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import persist_and_mask_member_name
from app.services.life_dates import drop_impossible_life_dates
from app.services.quota import PersonActorRequired, admit_person_creation, admit_quota
from app.services.tree import EdgeGuard, ParentEdge, closure_parent_edges, importable_edges

EXPORT_FORMAT = "dossiermd.export.v1"


def _enum(cls, value):  # type: ignore[no-untyped-def]
    return cls(value) if value is not None else None


def member_life_date(member: dict[str, Any], key: str) -> datetime.date | None:
    """An imported person's ``birth_date``/``deceased_on``. Absent in exports written
    before members carried it — those import as before. A malformed or non-string value
    raises a ValueError that names the FIELD only: the import endpoints answer it with a
    422, and the value itself (PHI) must not reach the response or a traceback log."""
    raw = member.get(key)
    if not raw:
        return None
    try:
        return datetime.date.fromisoformat(raw)
    except (TypeError, ValueError):
        raise ValueError(f"an imported person has an invalid {key} (expected YYYY-MM-DD)") from None


def member_life_dates(
    member: dict[str, Any], *, keep_impossible: bool = False
) -> tuple[dict[str, Any], int]:
    """An imported person's life-date columns, and how many impossible dates (a future birth,
    a death before birth) were left out. ``keep_impossible``: a move-out's copy replaces the
    original, so it keeps what was stored."""
    birth_year = member.get("birth_year")
    if birth_year is not None and type(birth_year) is not int:
        raise ValueError("an imported person has an invalid birth_year (expected a year)")
    dates = {
        "birth_year": birth_year,
        "birth_date": member_life_date(member, "birth_date"),
        "is_deceased": member.get("is_deceased", False),
        "deceased_on": member_life_date(member, "deceased_on"),
        "deceased_on_approximate": member.get("deceased_on_approximate", False),
    }
    return dates, 0 if keep_impossible else drop_impossible_life_dates(dates)


def member_sleep_target(member: dict[str, Any]) -> int | None:
    """An imported person's ``sleep_target_min``: only the API's own range (240-840) is kept;
    absent (older exports) or anything else imports as the 8-hour default (NULL)."""
    raw = member.get("sleep_target_min")
    if isinstance(raw, int) and not isinstance(raw, bool) and 240 <= raw <= 840:
        return raw
    return None


async def import_tree(
    session: AsyncSession,
    target_family_id: uuid.UUID,
    export: dict[str, Any],
    principal: Principal,
    *,
    actor_user_id: uuid.UUID | None = None,
    include_records: bool = True,
) -> dict[str, int]:
    """Import members/relationships/records from ``export`` into the target unit.

    Returns counts of what was created. All-or-nothing on capacity: every person is
    validated first, then the whole set is admitted ONCE — family seats and the initiating
    login's daily new-person allowance — before the first row is written, so a refusal
    leaves no partial people, edges or records.
    """
    await acquire_family_crypto_lock(session, target_family_id, blocking=True)
    if export.get("format") != EXPORT_FORMAT:
        raise ValueError(f"unsupported export format {export.get('format')!r}")

    members = export.get("members", [])
    relationships = export.get("relationships", [])
    if not isinstance(members, list) or not isinstance(relationships, list):
        raise ValueError("an export's members and relationships must be lists")
    for m in members:  # validate before admission: a bad file is a 422 that spends nothing
        if not isinstance(m, dict) or not isinstance(m.get("display_name"), str) or "id" not in m:
            raise ValueError("an imported person needs an id and a display_name")
        member_life_dates(m)
    for rel in relationships:
        if (
            not isinstance(rel, dict)
            or not {
                "from_member_id",
                "to_member_id",
                "relation_type",
            }
            <= rel.keys()
        ):
            raise ValueError("an imported relationship needs both people and a relation_type")
        RelationType(rel["relation_type"])
    if include_records:
        from app.services.record_onset import normalise_imported_record_onset

        # Preflight: an onset conflict refuses before any member is written.
        for r in export.get("records", []):
            if isinstance(r, dict):
                normalise_imported_record_onset(r)
    if actor_user_id is None and principal.actor_type == ActorType.user:
        actor_user_id = uuid.UUID(principal.actor_id)  # a user principal IS the initiator
    if members and actor_user_id is None:
        raise PersonActorRequired()
    await admit_quota(session, target_family_id, members=len(members))
    if actor_user_id is not None:
        await admit_person_creation(session, actor_user_id=actor_user_id, incoming=len(members))

    async with open_family_cipher(
        session, target_family_id, principal, reason="import tree"
    ) as cipher:
        return await _import_rows(
            session,
            target_family_id,
            export,
            members,
            relationships,
            principal,
            cipher,
            include_records=include_records,
        )


async def _import_rows(
    session: AsyncSession,
    target_family_id: uuid.UUID,
    export: dict[str, Any],
    members: list[dict[str, Any]],
    relationships: list[dict[str, Any]],
    principal: Principal,
    cipher: FamilyCipher,
    *,
    include_records: bool,
) -> dict[str, int]:
    id_map: dict[str, uuid.UUID] = {}
    dates_skipped = 0
    for m in members:
        dates, skipped = member_life_dates(m)
        dates_skipped += skipped
        member = FamilyMember(
            id=uuid.uuid4(),
            family_id=target_family_id,
            # A self-keyed family keeps names only as ciphertext: the row goes in with a
            # blank name, sealed by persist_and_mask_member_name below.
            display_name="" if cipher.strict_versioned else m["display_name"],
            relationship_label=m.get("relationship_label"),
            sex=_enum(BiologicalSex, m.get("sex")),
            **dates,
            blood_type=m.get("blood_type"),
            sleep_target_min=member_sleep_target(m),
            # Imported people are never the importing user's "self".
            is_self=False,
        )
        session.add(member)
        await session.flush()
        await persist_and_mask_member_name(session, cipher, member, m["display_name"])
        id_map[str(m["id"])] = member.id

    file_rels: list[MemberRelationship] = []
    for rel in relationships:
        frm, to = id_map.get(str(rel["from_member_id"])), id_map.get(str(rel["to_member_id"]))
        if frm is None or to is None:
            continue  # endpoint wasn't imported; skip dangling edge
        file_rels.append(
            MemberRelationship(
                family_id=target_family_id,
                from_member_id=frm,
                to_member_id=to,
                relation_type=RelationType(rel["relation_type"]),
                note=rel.get("note"),
                half=bool(rel.get("half", False)),
                biological=bool(rel.get("biological", True)),
            )
        )
    imported_rels, rels_skipped = importable_edges(file_rels)
    session.add_all(imported_rels)
    rel_count = len(imported_rels)

    # Maintain shared parentage (raw inserts bypass create_relationship), so full
    # siblings sit under the same parents — matching live edits and the tree view.
    guard = EdgeGuard(imported_rels)
    for parent_id, child_id in closure_parent_edges(imported_rels):
        if guard.add(ParentEdge(parent_id, child_id)):
            continue
        session.add(
            MemberRelationship(
                family_id=target_family_id,
                from_member_id=parent_id,
                to_member_id=child_id,
                relation_type=RelationType.parent,
            )
        )
        rel_count += 1

    rec_count = 0
    records = export.get("records", []) if include_records else []
    if records:
        from app.services.records import import_record

        for r in records:
            member_id = id_map.get(str(r.get("member_id"))) if isinstance(r, dict) else None
            if member_id is None:
                continue
            # The one record writer: date/coding validation, details, coding.
            await import_record(
                session,
                family_id=target_family_id,
                member_id=member_id,
                data=r,
                principal=principal,
                cipher=cipher,
            )
            rec_count += 1

    from app.services.condition_catalog_repair import mark_catalog_repair_pending

    await mark_catalog_repair_pending(session, target_family_id)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.data_import,
        family_id=target_family_id,
        reason=f"imported {len(id_map)} members / {rel_count} rels / {rec_count} records",
    )
    return {
        "members": len(id_map),
        "relationships": rel_count,
        "records": rec_count,
        "life_dates_skipped": dates_skipped,
        "relationships_skipped": rels_skipped,
    }
