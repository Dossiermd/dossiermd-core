"""Record sharing via per-share content keys .

The owner's record stays encrypted under the owner DEK. Sharing produces a
separate ``SharedRecord`` whose payload is encrypted under a fresh CEK, and the
CEK is wrapped under each unit's DEK through the audited crypto boundary. The
recipient decrypts entirely with its own key — it never touches the owner's DEK.

Two boundary opens happen per share (owner + recipient), each writing a
``key_unwrap`` audit row, plus a ``share_*`` action row — the access trail the
whole model is built around.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, FamilyMember
from app.models.record import MedicalRecord
from app.models.share import SharedRecord, ShareStatus
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, generate_dek
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_member_names_with_cipher
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.private_egress import (
    PRIVATE_SOURCE_MESSAGE,
    SourceRef,
    lock_source_egress_families,
    require_public_sources,
    sources_eligible,
)

_PAYLOAD_CONTEXT = b"shared-payload"


async def accepted_connection_between(
    session: AsyncSession, family_a: uuid.UUID, family_b: uuid.UUID
) -> UnitConnection | None:
    pair = (family_a, family_b)
    return (
        await session.execute(
            select(UnitConnection).where(
                UnitConnection.status == ConnectionStatus.accepted,
                UnitConnection.requester_family_id.in_(pair),
                UnitConnection.addressee_family_id.in_(pair),
            )
        )
    ).scalar_one_or_none()


async def share_record(
    session: AsyncSession,
    *,
    record: MedicalRecord,
    recipient_family_id: uuid.UUID,
    principal: Principal,
    shared_by_user_id: uuid.UUID,
) -> SharedRecord:
    """Share ``record`` (owned by ``record.family_id``) with ``recipient_family_id``."""
    owner_family_id = record.family_id
    record_id, member_id = record.id, record.member_id
    ref = SourceRef("medical_records", record_id, member_id)
    await lock_source_egress_families(
        session,
        family_id=owner_family_id,
        sources=(ref,),
        additional_family_ids=frozenset({recipient_family_id}),
    )
    if not session.is_modified(record):
        await session.refresh(record)
    if record.exclude_from_processing:
        raise HTTPException(409, {"code": "private_source", "message": PRIVATE_SOURCE_MESSAGE})
    await require_target_policy(
        session,
        PolicyActor(shared_by_user_id),
        owner_family_id,
        "connections",
        PolicyAction("write"),
    )
    await require_public_sources(
        session, family_id=owner_family_id, sources=(ref,), member_ids=frozenset({member_id})
    )
    if not await sources_eligible(
        session, family_id=recipient_family_id, sources=(), member_ids=frozenset()
    ):
        raise HTTPException(404, "recipient unit not available")
    connection = await accepted_connection_between(session, owner_family_id, recipient_family_id)
    if connection is None:
        raise HTTPException(409, "no accepted connection with the recipient unit")
    from app.services.connection_authority import unproved_connections

    if (
        await session.scalar(
            select(UnitConnection.id).where(
                UnitConnection.id == connection.id, unproved_connections()
            )
        )
        is not None
    ):
        raise HTTPException(404, "connection not available")
    current_record = await session.get(MedicalRecord, record_id, populate_existing=True)
    if current_record is None:
        raise HTTPException(404, "record not available")
    record = current_record
    if (
        await session.scalar(
            select(SharedRecord.id).where(
                SharedRecord.source_record_id == record_id,
                SharedRecord.recipient_family_id == recipient_family_id,
                SharedRecord.status == ShareStatus.active,
            )
        )
        is not None
    ):
        raise HTTPException(409, "record is already shared with that unit")
    return await _encrypt_shared_record(
        session,
        record=record,
        recipient_family_id=recipient_family_id,
        principal=principal,
        shared_by_user_id=shared_by_user_id,
    )


def _share_payload(
    owner_cipher: FamilyCipher, record: MedicalRecord, provenance: Mapping[str, object]
) -> dict[str, Any]:
    """The one disclosed subset of a shared record: title, body, type, the date (day, year or
    unknown — a year never becomes a day), hereditary flag/pattern and provenance. Never the
    coding or details — except the typed age at onset, projected from the details
    without any other detail key."""
    from app.services.record_onset import onset_fields
    from app.services.records import decrypt_details, record_date_fields, record_date_state

    dates = record_date_fields(record_date_state(record))
    day = dates["occurred_on"]
    return {
        "title": owner_cipher.decrypt_str(
            record.title_ciphertext, context=record.aad_context("title_ciphertext")
        ),
        "body": (
            owner_cipher.decrypt_str(
                record.body_ciphertext, context=record.aad_context("body_ciphertext")
            )
            if record.body_ciphertext
            else None
        ),
        "record_type": record.record_type.value,
        "date_precision": dates["date_precision"],
        "occurred_on": day.isoformat() if isinstance(day, date) else None,
        "occurred_year": dates["occurred_year"],
        "occurred_on_approximate": bool(dates["occurred_on_approximate"]),
        "is_hereditary": record.is_hereditary,
        "inheritance_pattern": (
            record.inheritance_pattern.value if record.inheritance_pattern else None
        ),
        **onset_fields(decrypt_details(owner_cipher, record)),
        "provenance": dict(provenance),
    }


def shared_record_date_fields(payload: Mapping[str, object]) -> dict[str, object]:
    """The date of a decrypted share payload, for every share/history read. A payload made
    before precision existed infers day/unknown from its ``occurred_on``; a malformed one
    reads unknown rather than inventing a day."""
    from app.services.records import RecordDateState, normalise_record_date, record_date_fields

    raw_day = payload.get("occurred_on")
    changes: dict[str, object] = {
        key: payload[key]
        for key in ("date_precision", "occurred_year", "occurred_on_approximate")
        if key in payload and payload[key] is not None
    }
    try:
        changes["occurred_on"] = date.fromisoformat(raw_day) if isinstance(raw_day, str) else None
        state = normalise_record_date(None, changes)
    except (HTTPException, ValueError):
        state = RecordDateState("unknown", None, None, False, None)
    fields = record_date_fields(state)
    fields.pop("ended_on")
    return fields


async def refresh_record_shares(
    session: AsyncSession,
    record: MedicalRecord,
    principal: Principal,
    *,
    shared_by_user_id: uuid.UUID,
) -> int:
    """Re-encrypt every ACTIVE, still-connected share of ``record`` with its current disclosed
    fields, after an edit. Same share identity, CEK, wraps and original provenance; no new
    share, grant or recipient wrap. A private, erased or no-longer-eligible source, a
    revoked share, a disconnected (kept-copy) share or an actor without connection-write
    authority is left exactly as it was. Re-reads everything under the ordered family locks;
    the caller commits. Returns how many shares were refreshed."""
    owner_family_id, record_id, member_id = record.family_id, record.id, record.member_id
    recipients = set(
        await session.scalars(
            select(SharedRecord.recipient_family_id).where(
                SharedRecord.source_record_id == record_id,
                SharedRecord.status == ShareStatus.active,
            )
        )
    )
    if not recipients:
        return 0
    ref = SourceRef("medical_records", record_id, member_id)
    await lock_source_egress_families(
        session,
        family_id=owner_family_id,
        sources=(ref,),
        additional_family_ids=frozenset(recipients),
    )
    current = await session.get(MedicalRecord, record_id, populate_existing=True)
    if current is None or current.exclude_from_processing or current.family_id != owner_family_id:
        return 0
    if not (
        await evaluate_target_policy(
            session,
            PolicyActor(shared_by_user_id),
            owner_family_id,
            "connections",
            PolicyAction("write"),
        )
    ).allowed:
        return 0
    if not await sources_eligible(
        session, family_id=owner_family_id, sources=(ref,), member_ids=frozenset({member_id})
    ):
        return 0
    shares = list(
        await session.scalars(
            select(SharedRecord)
            .where(
                SharedRecord.source_record_id == record_id,
                SharedRecord.owner_family_id == owner_family_id,
                SharedRecord.status == ShareStatus.active,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    refreshed = 0
    async with open_family_cipher(
        session, owner_family_id, principal, reason="refresh shared record"
    ) as owner_cipher:
        for shared in shares:
            if shared.cek_wrapped_recipient is None or not shared.cek_wrapped_owner:
                continue
            connection = await accepted_connection_between(
                session, owner_family_id, shared.recipient_family_id
            )
            if connection is None:
                continue  # a disconnected, kept copy keeps its old bytes
            # The same recipient gates share_record applies: an unproved
            # connection or an ineligible (e.g. erasing) recipient gets no fresh bytes.
            if not await _recipient_refreshable(session, connection.id, shared.recipient_family_id):
                continue
            cek = owner_cipher.decrypt(
                shared.cek_wrapped_owner, context=shared.cek_context("cek_wrapped_owner")
            )
            content = FamilyCipher(family_id=str(shared.id), _dek=bytearray(cek))
            try:
                old = json.loads(
                    content.decrypt_str(shared.payload_ciphertext, context=_PAYLOAD_CONTEXT)
                )
                payload = _share_payload(owner_cipher, current, old.get("provenance") or {})
                if payload == old:
                    continue
                shared.payload_ciphertext = content.encrypt_str(
                    json.dumps(payload), context=_PAYLOAD_CONTEXT
                )
            finally:
                content.close()
            refreshed += 1
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.share_refresh,
                family_id=owner_family_id,
                resource=str(shared.id),
            )
    return refreshed


async def _recipient_refreshable(
    session: AsyncSession, connection_id: uuid.UUID, recipient_family_id: uuid.UUID
) -> bool:
    from app.services.connection_authority import unproved_connections

    if (
        await session.scalar(
            select(UnitConnection.id).where(
                UnitConnection.id == connection_id, unproved_connections()
            )
        )
        is not None
    ):
        return False
    return await sources_eligible(
        session, family_id=recipient_family_id, sources=(), member_ids=frozenset()
    )


async def _encrypt_shared_record(
    session: AsyncSession,
    *,
    record: MedicalRecord,
    recipient_family_id: uuid.UUID,
    principal: Principal,
    shared_by_user_id: uuid.UUID,
) -> SharedRecord:
    """Common envelope writer after patient authority or validated synthetic-fixture checks.

    Both callers own the complete family freeze and current eligible source closure.
    """
    member = await session.get(FamilyMember, record.member_id)
    owner_family = await session.get(Family, record.family_id)

    shared = SharedRecord(
        source_record_id=record.id,
        owner_family_id=record.family_id,
        recipient_family_id=recipient_family_id,
        source_member_id=record.member_id,
        shared_by_user_id=shared_by_user_id,
        status=ShareStatus.active,
        payload_ciphertext=b"",
        cek_wrapped_owner=b"",
    )
    session.add(shared)
    await session.flush()  # assign shared.id for AAD binding

    cek = generate_dek()
    content = FamilyCipher(family_id=str(shared.id), _dek=bytearray(cek))

    async with open_family_cipher(
        session, record.family_id, principal, reason="share record (read source + wrap CEK)"
    ) as owner_cipher:
        if member is not None:
            # A device-held family keeps the name only as ciphertext (ADR-0061).
            hydrate_member_names_with_cipher(owner_cipher, member)
        payload = _share_payload(
            owner_cipher,
            record,
            {
                "owner_family_name": owner_family.name if owner_family else None,
                "source_member_name": member.display_name if member else None,
                "shared_at": datetime.now(tz=UTC).isoformat(),
            },
        )
        shared.payload_ciphertext = content.encrypt_str(
            json.dumps(payload), context=_PAYLOAD_CONTEXT
        )
        shared.cek_wrapped_owner = owner_cipher.encrypt(
            cek, context=shared.cek_context("cek_wrapped_owner")
        )

    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3, open_public_family_cipher
    from app.security.grant_context import peek_vault_bundle_for_family

    recip_mode = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == recipient_family_id)
    )
    recip_unlocked = peek_vault_bundle_for_family(recipient_family_id)
    if recip_unlocked is not None:
        recip_unlocked.zeroize()
    if recip_mode == CUSTODY_TNO_V3 and recip_unlocked is None:
        # Another family writes here: its own small pending-batch allowance (``outsider``).
        async with open_public_family_cipher(
            session, recipient_family_id, outsider=True
        ) as pub_recipient:
            shared.cek_wrapped_recipient = pub_recipient.encrypt(
                cek, context=shared.cek_context("cek_wrapped_recipient")
            )
    else:
        async with open_family_cipher(
            session, recipient_family_id, principal, reason="wrap CEK for recipient"
        ) as recipient_cipher:
            shared.cek_wrapped_recipient = recipient_cipher.encrypt(
                cek, context=shared.cek_context("cek_wrapped_recipient")
            )

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.share_create,
        family_id=record.family_id,
        resource=str(shared.id),
        reason=f"shared with {recipient_family_id}",
    )
    return shared


async def read_shared(
    session: AsyncSession,
    shared: SharedRecord,
    principal: Principal,
    *,
    recipient_user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Decrypt for a current recipient actor; worker attribution grants no access."""
    from app.models.audit import ActorType

    if principal.actor_type == ActorType.user:
        recipient_user_id = uuid.UUID(principal.actor_id)
    if recipient_user_id is None:
        raise PermissionError("recipient authority is required")
    current = await current_shared(session, shared, recipient_user_id=recipient_user_id)
    if current is None or current.cek_wrapped_recipient is None:
        raise PermissionError("share has been revoked")
    shared = current
    wrapped_cek = current.cek_wrapped_recipient
    async with open_family_cipher(
        session, shared.recipient_family_id, principal, reason="read shared record", for_write=False
    ) as recipient_cipher:
        cek = recipient_cipher.decrypt(
            wrapped_cek, context=shared.cek_context("cek_wrapped_recipient")
        )
    content = FamilyCipher(family_id=str(shared.id), _dek=bytearray(cek))
    payload = json.loads(content.decrypt_str(shared.payload_ciphertext, context=_PAYLOAD_CONTEXT))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.share_read,
        family_id=shared.recipient_family_id,
        resource=str(shared.id),
    )
    return payload


async def current_shared(
    session: AsyncSession, shared: SharedRecord, *, recipient_user_id: uuid.UUID | None = None
) -> SharedRecord | None:
    """Fresh source and recipient metadata precede the stored copy and CEK unwrap.

    A deliberately retained copy after disconnect remains readable. Current source privacy,
    erasure and the stored creator's authority still apply; no cached payload grants access.
    """
    with session.no_autoflush:
        metadata = (
            await session.execute(
                select(
                    SharedRecord.owner_family_id,
                    SharedRecord.recipient_family_id,
                    SharedRecord.source_record_id,
                    SharedRecord.source_member_id,
                ).where(SharedRecord.id == shared.id)
            )
        ).one_or_none()
    if metadata is None:
        return None
    owner, recipient, rid, mid = metadata
    ref = SourceRef("medical_records", rid, mid)
    await lock_source_egress_families(
        session, family_id=owner, sources=(ref,), additional_family_ids=frozenset({recipient})
    )
    if not await sources_eligible(
        session, family_id=owner, sources=(ref,), member_ids=frozenset({mid})
    ):
        return None
    if not await sources_eligible(session, family_id=recipient, sources=(), member_ids=frozenset()):
        return None
    current = await session.scalar(
        select(SharedRecord)
        .where(SharedRecord.id == shared.id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True, autoflush=False)
    )
    if (
        current is None
        or (
            current.owner_family_id,
            current.recipient_family_id,
            current.source_record_id,
            current.source_member_id,
        )
        != tuple(metadata)
        or current.status != ShareStatus.active
        or current.cek_wrapped_recipient is None
    ):
        return None
    if (
        recipient_user_id is not None
        and not (
            await evaluate_target_policy(
                session,
                PolicyActor(recipient_user_id),
                recipient,
                "connections",
                PolicyAction("read"),
            )
        ).allowed
    ):
        return None
    return current


async def revoke_share(session: AsyncSession, shared: SharedRecord, principal: Principal) -> None:
    """Revoke recipient access: drop the recipient's wrapped CEK."""
    shared.status = ShareStatus.revoked
    shared.cek_wrapped_recipient = None
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.share_revoke,
        family_id=shared.owner_family_id,
        resource=str(shared.id),
    )


async def _revoke_all(
    session: AsyncSession, shares: list[SharedRecord], principal: Principal
) -> int:
    for shared in shares:
        await revoke_share(session, shared, principal)
    return len(shares)


async def revoke_outgoing_shares(
    session: AsyncSession,
    *,
    owner_family_id: uuid.UUID,
    recipient_family_id: uuid.UUID,
    principal: Principal,
) -> int:
    """Revoke every active share ``owner_family_id`` made to ``recipient_family_id`` — ONE
    direction only (used by disconnect's revoke option). A unit can only take back what it
    shared: shares it RECEIVED stay until their owner revokes them."""
    shares = list(
        (
            await session.execute(
                select(SharedRecord).where(
                    SharedRecord.status == ShareStatus.active,
                    SharedRecord.owner_family_id == owner_family_id,
                    SharedRecord.recipient_family_id == recipient_family_id,
                )
            )
        ).scalars()
    )
    return await _revoke_all(session, shares, principal)


async def revoke_shares_by_user(
    session: AsyncSession, user_id: uuid.UUID, principal: Principal
) -> int:
    """Revoke every active share a user created (used on account closure when the
    user chooses to take back what they shared)."""
    shares = list(
        (
            await session.execute(
                select(SharedRecord).where(
                    SharedRecord.status == ShareStatus.active,
                    SharedRecord.shared_by_user_id == user_id,
                )
            )
        ).scalars()
    )
    return await _revoke_all(session, shares, principal)
