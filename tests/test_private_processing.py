"""Processing denials happen before ciphertext selection and isolated extraction."""

import pytest
from sqlalchemy import event

from app import db
from tests.policy_assertions import no_policy_effects
from tests.private_egress_helpers import prepare_manual_extract_case

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


@pytest.mark.parametrize("route", ["extract", "lab-extract"])
@pytest.mark.parametrize("parent_link", ["direct", "collection"])
@pytest.mark.parametrize("stored_text", [False, True])
async def test_manual_extract_private_parent_is_pre_work(
    client, monkeypatch, route, parent_link, stored_text
):
    case = await prepare_manual_extract_case(
        client, parent_link=parent_link, stored_text=stored_text
    )
    await case.assert_legacy_child_flag()
    statements = []
    engine = db.SessionLocal.kw["bind"].sync_engine

    def observed(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement.split("FROM", 1)[0])

    event.listen(engine, "before_cursor_execute", observed)
    try:
        with no_policy_effects(monkeypatch) as effects:
            response = await client.post(
                f"/families/{case.family_id}/documents/{case.document_id}/{route}",
                headers={"Authorization": f"Bearer {case.token}"},
            )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == {
            "code": "private_source",
            "message": "This document contains private information and cannot be processed.",
        }
        effects.assert_zero()
        assert not any(
            "text_ciphertext" in s or "llm_candidates_ciphertext" in s for s in statements
        )
    finally:
        event.remove(engine, "before_cursor_execute", observed)


@pytest.mark.parametrize("route", ["extract", "lab-extract"])
@pytest.mark.parametrize("stored_text", [False, True])
async def test_manual_extract_public_control(client, monkeypatch, route, stored_text):
    case = await prepare_manual_extract_case(
        client, parent_link="direct", stored_text=stored_text, private=False
    )
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.family_id}/documents/{case.document_id}/{route}",
            headers={"Authorization": f"Bearer {case.token}"},
        )
    if not stored_text:
        # A public document without stored text is refused as not ready — before the
        # family cipher opens and without any extraction work.
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "extraction_not_ready"
        effects.assert_zero()
        return
    assert response.status_code == 200, response.text
    assert response.json()["candidates"]
    assert effects.boundary_opens > 0
    assert effects.extraction_calls > 0


@pytest.mark.parametrize("route", ["extract", "lab-extract"])
@pytest.mark.parametrize("state", ["private", "missing", "foreign_parent", "pending"])
async def test_manual_extract_unavailable_sources_are_pre_work(client, monkeypatch, route, state):
    import datetime
    import uuid

    from sqlalchemy import select

    from app.models.document import Document, RecordDocumentLink
    from app.models.family import Family, FamilyMember
    from tests.private_egress_helpers import source_row

    case = await prepare_manual_extract_case(
        client, parent_link="direct", stored_text=True, private=False
    )
    document_id = case.document_id
    async with db.SessionLocal() as session:
        if state == "private":
            (await session.get(Document, document_id)).exclude_from_processing = True
        elif state == "pending":
            (
                await session.get(FamilyMember, case.member_id)
            ).erasure_requested_at = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
        elif state == "foreign_parent":
            family = Family(name="Other unit")
            session.add(family)
            await session.flush()
            member = FamilyMember(family_id=family.id, display_name="Other")
            session.add(member)
            await session.flush()
            parent = await source_row(session, "medical_records", family.id, member.id)
            link = await session.scalar(
                select(RecordDocumentLink).where(RecordDocumentLink.document_id == document_id)
            )
            link.record_id = parent
        else:
            document_id = uuid.uuid4()
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.family_id}/documents/{document_id}/{route}",
            headers={"Authorization": f"Bearer {case.token}"},
        )
    assert response.status_code == (409 if state == "private" else 404), response.text
    effects.assert_zero()
    async with db.SessionLocal() as session:
        assert (await session.get(Document, case.document_id)).extraction_reviewed_at is None


async def test_private_parent_original_remains_readable(client):
    case = await prepare_manual_extract_case(client, parent_link="direct", stored_text=True)
    response = await client.get(
        f"/families/{case.family_id}/documents/{case.document_id}/content",
        headers={"Authorization": f"Bearer {case.token}"},
    )
    assert response.status_code == 200, response.text
    assert response.content
