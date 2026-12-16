"""Follow-up execution belongs to a successful producer commit."""

import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.tasks import InlineDispatcher
from tests.crypto_write_cases import seed_crypto_family

pytestmark = pytest.mark.security_foundation


async def test_db_dependency_rejects_an_unowned_followup_before_committing(db_session, monkeypatch):
    import uuid

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app import db
    from app.models.family import Family
    from app.services import file_scan
    from app.tasks import InlineDispatcher

    monkeypatch.setattr(
        db, "SessionLocal", async_sessionmaker(db_session.bind, expire_on_commit=False)
    )
    monkeypatch.setattr(file_scan, "INLINE_SCAN", True)
    dependency = db.get_session()
    session = await anext(dependency)
    family_id = uuid.uuid4()
    session.add(Family(id=family_id, name="Synthetic unowned producer"))
    await InlineDispatcher().scan_file(session, "document", uuid.uuid4(), scanner=object())
    with pytest.raises(RuntimeError, match="follow-up producer"):
        await anext(dependency)
    assert await db_session.scalar(select(Family.id).where(Family.id == family_id)) is None


@pytest.mark.parametrize("finish", ["commit", "rollback"])
async def test_scan_dispatch_waits_for_producer_commit(db_session, monkeypatch, finish):
    from app.services import file_scan
    from app.tasks import run_committed_followups

    await seed_crypto_family(db_session)
    calls = []

    async def scan(session, kind, file_id, **kwargs):
        assert session is not db_session
        assert not db_session.in_transaction()
        calls.append((kind, file_id))

    monkeypatch.setattr(file_scan, "scan_stored_file", scan)
    dispatcher = InlineDispatcher()
    resource_id = uuid.uuid4()
    await dispatcher.scan_file(db_session, "document", resource_id, scanner=object())
    assert calls == []
    await getattr(db_session, finish)()
    await run_committed_followups(db_session, async_sessionmaker(db_session.bind))
    assert calls == ([("document", resource_id)] if finish == "commit" else [])


async def test_rolled_back_savepoint_discards_only_its_followups(db_session, monkeypatch):
    from app.services import file_scan
    from app.tasks import run_committed_followups

    await seed_crypto_family(db_session)
    calls = []

    async def scan(session, kind, file_id, **kwargs):
        calls.append(file_id)

    monkeypatch.setattr(file_scan, "scan_stored_file", scan)
    dispatcher = InlineDispatcher()
    outer_id, inner_id = uuid.uuid4(), uuid.uuid4()
    await dispatcher.scan_file(db_session, "document", outer_id, scanner=object())
    savepoint = await db_session.begin_nested()
    await dispatcher.scan_file(db_session, "document", inner_id, scanner=object())
    await savepoint.rollback()
    await db_session.commit()
    await run_committed_followups(db_session, async_sessionmaker(db_session.bind))
    assert calls == [outer_id]
