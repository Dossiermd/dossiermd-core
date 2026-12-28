"""Assistant prepared context must keep its target and current-key history."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.api import assistant
from app.models.assistant import AssistantMessage, AssistantThread
from app.security.boundary import open_family_cipher
from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
from tests.key_change_helpers import change_family_keys
from tests.test_assistant import _auth, _ctx

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_changed_thread_target_refuses_prepared_answer(client, monkeypatch, endpoint):
    token, unit, member = await _ctx(client, "thread-target-fence@example.com")
    headers = _auth(token)
    other = await client.post(
        f"/families/{unit}/members",
        headers=headers,
        json={"display_name": "Synthetic other person"},
    )
    assert other.status_code == 201, other.text
    other_id = UUID(other.json()["id"])
    response = await client.post(
        f"/families/{unit}/assistant/threads",
        headers=headers,
        json={"title": "Synthetic", "member_id": member},
    )
    assert response.status_code == 201, response.text
    thread_id = UUID(response.json()["id"])

    async def model(*args, **kwargs):
        assert not kwargs["session"].in_transaction()
        async with db.SessionLocal() as change:
            await change.execute(
                update(AssistantThread)
                .where(AssistantThread.id == thread_id)
                .values(member_id=other_id)
            )
            await change.commit()
        return "Synthetic answer for the original person"

    async def stream(*args, **kwargs):
        yield await model(*args, **kwargs)

    monkeypatch.setattr(assistant, "_ai_chat", model)
    monkeypatch.setattr(assistant, "_stream_answer", stream)
    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}",
        headers=headers,
        json={"question": "Synthetic question", "thread_id": str(thread_id)},
    )
    if endpoint == "chat":
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "conversation not found"
    else:
        assert '"type": "error"' in response.text
        assert '"type": "done"' not in response.text
    async with db.SessionLocal() as check:
        assert (
            await check.scalar(
                select(func.count())
                .select_from(AssistantMessage)
                .where(AssistantMessage.thread_id == thread_id)
            )
            == 0
        )


async def test_exchange_rejects_foreign_session_cipher_before_pending_rows(db_session):
    seed = await seed_crypto_family(db_session)
    thread = AssistantThread(id=uuid4(), family_id=seed.family_id, title_ciphertext=b"")
    db_session.add(thread)
    await db_session.flush()
    await db_session.commit()
    async with AsyncSession(db_session.bind, expire_on_commit=False) as other:
        async with open_family_cipher(
            other, seed.family_id, PRINCIPAL, reason="foreign lease"
        ) as cipher:
            with pytest.raises(PermissionError):
                await assistant._persist_exchange(
                    db_session,
                    cipher,
                    thread,
                    0,
                    "Synthetic question",
                    "Synthetic answer",
                    [],
                    name_thread=True,
                )
            assert not db_session.new


async def test_prior_history_refreshes_cached_ciphertext_after_rotation(db_session):
    from tests.crypto_additional_cases import prepare_assistant

    seed = await seed_crypto_family(db_session)
    await prepare_assistant(db_session, seed, existing=True)
    thread = await db_session.get(AssistantThread, seed.rows["thread"])
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="seed history"
    ) as cipher:
        await assistant._persist_exchange(
            db_session,
            cipher,
            thread,
            0,
            "Synthetic old question",
            "Synthetic old answer",
            [],
            name_thread=False,
        )
    await db_session.commit()
    cached = await assistant._prior_messages(db_session, thread.id)
    await db_session.commit()
    async with AsyncSession(db_session.bind, expire_on_commit=False) as rotation:
        await change_family_keys(rotation, seed.family_id, PRINCIPAL)
        await rotation.commit()
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(db_session, seed.family_id, blocking=True)
    current = await assistant._prior_messages(db_session, thread.id)
    assert current[0] is cached[0]
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="history", for_write=False
    ) as cipher:
        assert [message.content for message in assistant._decrypt_history(cipher, current)] == [
            "Synthetic old question",
            "Synthetic old answer",
        ]
