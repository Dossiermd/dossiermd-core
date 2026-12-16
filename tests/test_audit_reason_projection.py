"""A reason stored for the detector stays in the row and never reaches a reader as a code."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.audit.log import AUDIT_FIXED_REASON, audit_entry_fields, record_audit
from app.models.audit import ActorType, AuditAction, AuditLog
from app.services.secops.rediscovery import RAG_DISCLOSURE_REASON
from tests.test_audit import _auth, _ctx


def test_disclosure_reason_is_stored_but_read_as_the_fixed_reason() -> None:
    row = AuditLog(
        action=AuditAction.rag_query,
        actor_type=ActorType.user,
        actor_id=str(uuid.uuid4()),
        reason=RAG_DISCLOSURE_REASON,
        format_version=1,
    )
    assert audit_entry_fields(row).reason == AUDIT_FIXED_REASON


@pytest.mark.asyncio
async def test_writer_keeps_the_code_for_rediscovery(db_session) -> None:
    row = await record_audit(
        db_session,
        actor_type=ActorType.user,
        actor_id=str(uuid.uuid4()),
        action=AuditAction.rag_query,
        reason=RAG_DISCLOSURE_REASON,
    )
    assert row.reason == RAG_DISCLOSURE_REASON


async def _seed_disclosure(family_id: str) -> uuid.UUID:
    async with db.SessionLocal() as session:
        row = await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(uuid.uuid4()),
            action=AuditAction.rag_query,
            family_id=uuid.UUID(family_id),
            reason=RAG_DISCLOSURE_REASON,
        )
        await session.commit()
        return row.id


@pytest.mark.asyncio
async def test_family_activity_never_shows_the_disclosure_code(client) -> None:
    # One server-side rule covers web, Android and iOS, which all render `reason` as given.
    token, family_id, _ = await _ctx(client, f"projection-{uuid.uuid4().hex}@example.com")
    row_id = await _seed_disclosure(family_id)
    path = f"/families/{family_id}/audit"
    response = await client.get(path, headers=_auth(token), params={"action": "rag_query"})
    assert response.status_code == 200, response.text
    entries = response.json()
    assert [entry["id"] for entry in entries] == [str(row_id)]
    assert entries[0]["reason"] == AUDIT_FIXED_REASON
    assert RAG_DISCLOSURE_REASON not in response.text
    async with db.SessionLocal() as session:
        stored = await session.scalar(select(AuditLog.reason).where(AuditLog.id == row_id))
    assert stored == RAG_DISCLOSURE_REASON


@pytest.mark.asyncio
async def test_family_search_matches_what_the_row_shows(client) -> None:
    token, family_id, _ = await _ctx(client, f"projection-{uuid.uuid4().hex}@example.com")
    row_id = await _seed_disclosure(family_id)
    path = f"/families/{family_id}/audit"
    params = {"action": "rag_query"}
    shown = await client.get(path, headers=_auth(token), params={**params, "q": "Action recorded"})
    assert [entry["id"] for entry in shown.json()] == [str(row_id)]
    hidden = await client.get(path, headers=_auth(token), params={**params, "q": "external_ai"})
    assert hidden.status_code == 200
    assert hidden.json() == []
