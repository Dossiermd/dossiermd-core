"""PostgreSQL witnesses for the assistant's short, coherent read transactions."""

import sys

import pytest
from sqlalchemy import select, text

from app.models.assistant import AssistantMessage, AssistantThread
from app.models.family_key import FamilyKey
from app.models.supplement import Supplement
from app.rag.structured import gather_structured_context
from app.security import locks, recovery
from tests.crypto_write_cases import PRINCIPAL, prepare_supplement, seed_crypto_family
from tests.edition import MODULE_PREFIXES
from tests.key_change_helpers import change_family_keys
from tests.test_assistant_read_crypto_phases import _conversation, _read

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("endpoint", ["list", "detail", "structured"])
@pytest.mark.parametrize("first", ["read", "rotation"])
async def test_assistant_read_serializes_with_rotation(pg_race, monkeypatch, endpoint, first):
    async with pg_race.observer() as setup:
        if endpoint == "structured":
            seed = await seed_crypto_family(setup)
            await prepare_supplement(setup, seed)
            await setup.commit()
            current = None
        else:
            seed, current = await _conversation(setup)
    prepared = await recovery.prepare_recovery_wrap(seed.family_id, family_engine=pg_race.engine)
    held, waiting = pg_race.checkpoint("read-held"), pg_race.checkpoint("read-waiting")
    held.start.set()
    waiting.start.set()
    try:
        async with (
            pg_race.participant("assistant-read") as reader,
            pg_race.participant("assistant-read-rotation") as rotating,
        ):
            cached = []
            for participant in (reader, rotating):
                session = participant.session
                cached.append(
                    await session.scalar(
                        select(FamilyKey).where(FamilyKey.family_id == seed.family_id)
                    )
                )
                if endpoint == "structured":
                    cached.append(await session.get(Supplement, seed.rows["supplement"]))
                else:
                    cached.append(await session.get(AssistantThread, seed.rows["thread"]))
                    cached.extend(
                        (
                            await session.scalars(
                                select(AssistantMessage).where(
                                    AssistantMessage.thread_id == seed.rows["thread"]
                                )
                            )
                        ).all()
                    )
            assert all(row is not None for row in cached)
            holder = reader if first == "read" else rotating
            waiter = rotating if first == "read" else reader
            real_lock = locks.acquire_family_crypto_lock
            real_read_lock = locks.acquire_family_crypto_read_lock
            acquired = set()

            async def gate(session, family_id, *, _lock=real_lock, **kwargs):
                if (
                    family_id == seed.family_id
                    and session is waiter.session
                    and id(session) not in acquired
                ):
                    waiting.arrived.set()
                got = await _lock(session, family_id, **kwargs)
                if got is not False and family_id == seed.family_id and id(session) not in acquired:
                    acquired.add(id(session))
                    if session is holder.session:
                        await held.pause()
                return got

            async def read_gate(session, family_id):
                await gate(session, family_id, _lock=real_read_lock)

            for module in list(sys.modules.values()):
                if module is not None and getattr(module, "__name__", "").startswith(
                    MODULE_PREFIXES
                ):
                    for name, value in list(vars(module).items()):
                        if value is real_lock:
                            monkeypatch.setattr(module, name, gate)
                        elif value is real_read_lock:
                            monkeypatch.setattr(module, name, read_gate)

            async def read(session):
                if endpoint == "structured":
                    result = await gather_structured_context(
                        session,
                        seed.family_id,
                        PRINCIPAL,
                        user_id=seed.member_id,
                        member_id=seed.member_id,
                    )
                    assert any("Synthetic supplement" in chunk.text for chunk in result)
                else:
                    await _read(session, seed, current, endpoint)

            async def run_read():
                if first != "read":
                    await held.arrived.wait()
                await read(reader.session)
                await reader.session.commit()

            async def run_rotation():
                if first != "rotation":
                    await held.arrived.wait()
                await change_family_keys(
                    rotating.session, seed.family_id, PRINCIPAL, prepared=prepared
                )
                await rotating.session.commit()

            async def witness():
                await held.arrived.wait()
                await waiting.arrived.wait()
                await pg_race.assert_blocked(waiter.pid, holder.pid)
                held.release.set()

            await pg_race.run(run_read, run_rotation, witness)
            async with pg_race.observer() as checking:
                observer_pid = await checking.scalar(text("SELECT pg_backend_pid()"))
                assert len({reader.pid, rotating.pid, observer_pid}) == 3
                assert (
                    await checking.scalar(
                        select(FamilyKey.key_version).where(FamilyKey.family_id == seed.family_id)
                    )
                    == 2
                )
                await read(checking)
    finally:
        prepared.close()
