"""Conversation and structured reads must pair fresh ciphertext with the selected key."""

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import assistant
from app.deps import CurrentUser
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.supplement import Supplement
from app.models.user import User
from app.rag.structured import gather_structured_context
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.assistant_threads import record_thread_dependencies
from tests.crypto_additional_cases import prepare_assistant
from tests.crypto_write_cases import PRINCIPAL, prepare_supplement, seed_crypto_family
from tests.key_change_helpers import change_family_keys

pytestmark = pytest.mark.security_foundation


async def _conversation(session):
    seed = await seed_crypto_family(session)
    await prepare_assistant(session, seed, existing=True)
    thread = await session.get(AssistantThread, seed.rows["thread"])
    await record_thread_dependencies(
        session,
        thread=thread,
        member_ids=frozenset({seed.member_id}),
        sources=(),
        complete=True,
        initial=True,
    )
    async with open_family_cipher(
        session, seed.family_id, PRINCIPAL, reason="synthetic history"
    ) as cipher:
        await assistant._persist_exchange(
            session,
            cipher,
            thread,
            0,
            "Synthetic question",
            "Synthetic answer",
            [],
            name_thread=False,
        )
    await session.commit()
    user = await session.get(User, seed.rows["actor"])
    return seed, CurrentUser(user, Principal.user(str(user.id)))


async def _read(session, seed, current, endpoint):
    if endpoint == "list":
        result = await assistant.list_threads(seed.family_id, current, current, session)
        assert result[0].title == "Synthetic prior title"
    else:
        result = await assistant.get_thread(
            seed.family_id, seed.rows["thread"], current, current, session
        )
        assert result.title == "Synthetic prior title"
        assert [message.content for message in result.messages] == [
            "Synthetic question",
            "Synthetic answer",
        ]


@pytest.mark.parametrize("endpoint", ["list", "detail"])
async def test_conversation_read_locks_before_first_ciphertext_load(db_session, endpoint):
    seed, current = await _conversation(db_session)
    seen = []

    def observe(execution):
        entities = {
            entry.get("entity") for entry in getattr(execution.statement, "column_descriptions", ())
        }
        if entities & {AssistantThread, AssistantMessage}:
            assert seed.family_id in db_session.info.get("family_crypto_read_locks", {})
            seen.append(entities)

    event.listen(db_session.sync_session, "do_orm_execute", observe)
    try:
        await _read(db_session, seed, current, endpoint)
    finally:
        event.remove(db_session.sync_session, "do_orm_execute", observe)
    assert seen


@pytest.mark.parametrize("endpoint", ["list", "detail"])
async def test_conversation_read_refreshes_cached_rows_after_rotation(db_session, endpoint):
    seed, current = await _conversation(db_session)
    cached = [
        await db_session.get(AssistantThread, seed.rows["thread"]),
        *(await db_session.scalars(select(AssistantMessage))).all(),
    ]
    await db_session.commit()
    async with AsyncSession(db_session.bind, expire_on_commit=False) as rotating:
        await change_family_keys(rotating, seed.family_id, PRINCIPAL)
        await rotating.commit()
    await _read(db_session, seed, current, endpoint)
    assert cached[0] is await db_session.get(AssistantThread, seed.rows["thread"])


async def test_structured_read_refreshes_cached_payload_after_rotation(db_session):
    seed = await seed_crypto_family(db_session)
    await prepare_supplement(db_session, seed)
    await db_session.commit()
    cached = await db_session.get(Supplement, seed.rows["supplement"])
    await db_session.commit()
    async with AsyncSession(db_session.bind, expire_on_commit=False) as rotating:
        await change_family_keys(rotating, seed.family_id, PRINCIPAL)
        await rotating.commit()
    result = await gather_structured_context(
        db_session,
        seed.family_id,
        PRINCIPAL,
        user_id=seed.member_id,
        member_id=seed.member_id,
    )
    assert any("Synthetic supplement" in chunk.text for chunk in result)
    assert cached is await db_session.get(Supplement, seed.rows["supplement"])
