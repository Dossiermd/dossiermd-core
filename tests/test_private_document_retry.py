"""Document processing retries current public sources without rewriting denied work."""

import datetime
from collections import namedtuple
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.document import Document, ParseStatus
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.record import MedicalRecord
from app.models.user import User
from app.security.principal import Principal
from app.services import documents, parser_client
from parser_runner.contract import ParserFailure
from tests.policy_assertions import no_policy_effects
from tests.private_egress_helpers import prepare_manual_extract_case

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]

REVIEWED_AT = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)


async def _pending_case(client, *, privacy="public"):
    case = await prepare_manual_extract_case(
        client,
        parent_link="collection" if privacy == "collection" else "direct",
        stored_text=False,
        private=privacy in {"direct", "collection"},
    )
    async with db.SessionLocal() as session:
        document = await session.get(Document, case.document_id)
        document.exclude_from_processing = privacy == "own"
        document.parse_status = ParseStatus.pending
        document.extracted_count = 0
        document.extraction_reviewed_at = REVIEWED_AT
        document.extraction_review_method = "explicit"
        await session.commit()
    return case


@asynccontextmanager
async def _refused_reservation(*args, **kwargs):
    raise ParserFailure("parser_busy")
    yield


@pytest.mark.parametrize("immediate", [False, True])
async def test_refused_parse_records_failure_with_lower_connected_family(
    client, monkeypatch, immediate
):
    case = await _pending_case(client)
    lower_family_id = UUID(int=1)
    assert str(lower_family_id) < str(case.family_id)
    async with db.SessionLocal() as session:
        session.add(Family(id=lower_family_id, name="Synthetic connected family"))
        await session.flush()
        session.add(
            UnitConnection(
                requester_family_id=case.family_id,
                addressee_family_id=lower_family_id,
                status=ConnectionStatus.accepted,
            )
        )
        await session.commit()

    monkeypatch.setattr(parser_client, "extraction_reservation", _refused_reservation)
    async with db.SessionLocal() as session:
        result = await documents.parse_document(
            session,
            case.document_id,
            Principal.worker("document admission regression"),
            immediate=immediate,
        )
        await session.commit()
    assert result == ParseStatus.failed
    async with db.SessionLocal() as session:
        document = await session.get(Document, case.document_id)
        assert document.parse_status == ParseStatus.failed
        assert document.extracted_count == 0
        assert (
            await session.scalar(
                select(AuditLog.id).where(
                    AuditLog.family_id == case.family_id,
                    AuditLog.action == AuditAction.document_parse,
                    AuditLog.actor_id == "document admission regression",
                    AuditLog.resource == str(case.document_id),
                )
            )
            is not None
        )


async def test_refused_parse_freezes_family_set_before_current_document(monkeypatch):
    family_id, member_id, document_id = UUID(int=3), UUID(int=4), UUID(int=5)
    row = namedtuple("Identity", "family_id member_id exclude_from_processing")
    session = SimpleNamespace(
        new=(),
        dirty=(),
        deleted=(),
        info={},
        execute=AsyncMock(
            return_value=SimpleNamespace(first=lambda: row(family_id, member_id, False))
        ),
        scalar=AsyncMock(return_value=document_id),
        rollback=AsyncMock(),
    )
    calls = []

    async def freeze(current_session, *, family_id, sources):
        assert current_session is session
        calls.append(("family set", family_id, sources))

    async def bare_lock(*args, **kwargs):
        calls.append(("single family",))

    async def current_document(*args):
        calls.append(("current document",))
        return None

    from app.services import file_scan

    monkeypatch.setattr(parser_client, "extraction_reservation", _refused_reservation)
    monkeypatch.setattr(documents, "lock_source_egress_families", freeze)
    monkeypatch.setattr(documents, "acquire_family_crypto_lock", bare_lock)
    monkeypatch.setattr(documents, "_current_parse_document", current_document)
    monkeypatch.setattr(file_scan, "_scan_revision", AsyncMock(return_value=None))
    assert (
        await documents.parse_document(
            session, document_id, Principal.worker("document admission regression"), immediate=True
        )
        == ParseStatus.failed
    )
    assert calls == [("family set", family_id, ()), ("current document",)]


@pytest.mark.parametrize("privacy", ["own", "direct", "collection"])
async def test_parse_retries_source_made_public_before_locked_recheck(client, monkeypatch, privacy):
    case = await _pending_case(client, privacy=privacy)
    original = documents._read_document_parse
    changed = False

    async def make_public_before_read(*args, **kwargs):
        nonlocal changed
        if not changed:
            assert kwargs.get("private_only") is True
            changed = True
            async with db.SessionLocal() as mutation:
                source = await mutation.get(
                    Document if privacy == "own" else MedicalRecord,
                    case.document_id if privacy == "own" else case.parent_id,
                )
                source.exclude_from_processing = False
                await mutation.commit()
        return await original(*args, **kwargs)

    monkeypatch.setattr(documents, "_read_document_parse", make_public_before_read)
    async with db.SessionLocal() as session:
        result = await documents.parse_document(
            session, case.document_id, Principal.worker("document retry regression")
        )
        await session.commit()
    assert result == ParseStatus.parsed
    async with db.SessionLocal() as session:
        document = await session.get(Document, case.document_id)
        assert document.parse_status == ParseStatus.parsed
        assert document.extracted_count > 0
        assert await session.scalar(
            select(Document.text_ciphertext).where(Document.id == case.document_id)
        )


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize(
    "state", ["lost_writer", "inactive_user", "family_erasure", "member_erasure"]
)
async def test_ineligible_parser_preserves_status_review_and_audit(
    client, monkeypatch, state, private
):
    case = await _pending_case(client, privacy="own" if private else "public")
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, case.member_id)
        principal = Principal.user(str(member.user_id))
        if state == "lost_writer":
            membership = await session.scalar(
                select(Membership).where(
                    Membership.family_id == case.family_id, Membership.user_id == member.user_id
                )
            )
            membership.role = Role.viewer
        elif state == "inactive_user":
            (await session.get(User, member.user_id)).is_active = False
        elif state == "family_erasure":
            (await session.get(Family, case.family_id)).erasure_requested_at = REVIEWED_AT
        else:
            member.erasure_requested_at = REVIEWED_AT
        before = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.family_id == case.family_id, AuditLog.action == AuditAction.document_parse
            )
        )
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        async with db.SessionLocal() as session:
            result = await documents.parse_document(session, case.document_id, principal)
            await session.commit()
        effects.assert_zero()
    assert result == ParseStatus.pending
    async with db.SessionLocal() as session:
        document = await session.get(Document, case.document_id)
        assert document.parse_status == ParseStatus.pending
        assert document.extraction_reviewed_at.replace(tzinfo=datetime.UTC) == REVIEWED_AT
        assert document.extraction_review_method == "explicit"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == case.family_id,
                    AuditLog.action == AuditAction.document_parse,
                )
            )
            == before
        )


@pytest.mark.parametrize("privacy", ["own", "direct", "collection"])
async def test_private_parser_still_records_skip_without_content_read(client, monkeypatch, privacy):
    case = await _pending_case(client, privacy=privacy)
    with no_policy_effects(monkeypatch) as effects:
        async with db.SessionLocal() as session:
            result = await documents.parse_document(
                session, case.document_id, Principal.worker("document retry regression")
            )
            await session.commit()
        effects.assert_zero()
    assert result == ParseStatus.skipped
    async with db.SessionLocal() as session:
        document = await session.get(Document, case.document_id)
        assert document.parse_status == ParseStatus.skipped
        assert document.extraction_reviewed_at is None
        assert document.extraction_review_method is None
        audit = await session.scalar(
            select(AuditLog).where(
                AuditLog.family_id == case.family_id,
                AuditLog.action == AuditAction.document_parse,
                AuditLog.actor_id == "document retry regression",
            )
        )
        assert audit is not None
        assert audit.reason == "Action recorded."
