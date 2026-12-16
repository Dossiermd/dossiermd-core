"""Real shared-advisory and selected-source lock witnesses for search."""

import asyncio

import pytest
from sqlalchemy import update

from app.models.record import MedicalRecord
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.services.search_index import current_search_entries
from tests.test_private_search_batching import entries, seeded_records

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
]


async def test_search_readers_share_the_writer_advisory_key(pg_race, pg_client):
    _, fid, _, _ = await seeded_records(pg_client, count=0)
    async with (
        pg_race.participant("first-search") as first,
        pg_race.participant("second-search") as second,
        pg_race.participant("search-writer") as writer,
    ):
        await acquire_family_crypto_read_lock(first.session, fid)
        # A second reader completes while the first still holds the shared key.
        async with asyncio.timeout(5):
            await acquire_family_crypto_read_lock(second.session, fid)
        arrived = asyncio.Event()

        async def write():
            arrived.set()
            await acquire_family_crypto_lock(writer.session, fid, blocking=True)
            await writer.session.commit()

        async def witness():
            await arrived.wait()
            await pg_race.assert_blocked(writer.pid, first.pid)
            await first.session.commit()
            await pg_race.assert_blocked(writer.pid, second.pid)
            await second.session.commit()

        await pg_race.run(write, witness)


@pytest.mark.parametrize("privacy_first", [False, True])
async def test_selected_search_row_serializes_raw_privacy_flip(pg_race, pg_client, privacy_first):
    _, fid, mid, ids = await seeded_records(pg_client, count=2)
    async with (
        pg_race.participant("selected-search") as reader,
        pg_race.participant("raw-privacy") as writer,
        pg_race.participant("unselected-source") as unrelated,
    ):
        held = asyncio.Event()
        arrived = asyncio.Event()
        release = asyncio.Event()
        result = []

        async def read():
            if privacy_first:
                await held.wait()
                arrived.set()
            result.extend(
                await current_search_entries(reader.session, fid, entries(mid, ids[:1]), lock=True)
            )
            if not privacy_first:
                held.set()
                await release.wait()
            await reader.session.commit()

        async def write():
            if not privacy_first:
                await held.wait()
                arrived.set()
            await writer.session.execute(
                update(MedicalRecord)
                .where(MedicalRecord.id == ids[0])
                .values(exclude_from_processing=True)
            )
            if privacy_first:
                held.set()
                await release.wait()
            await writer.session.commit()

        async def witness():
            await held.wait()
            # Search did not SHARE-lock this other cached row.
            if not privacy_first:
                async with asyncio.timeout(5):
                    await unrelated.session.execute(
                        update(MedicalRecord)
                        .where(MedicalRecord.id == ids[1])
                        .values(exclude_from_processing=True)
                    )
                    await unrelated.session.commit()
            await arrived.wait()
            holder, waiter = (writer, reader) if privacy_first else (reader, writer)
            await pg_race.assert_blocked(waiter.pid, holder.pid)
            release.set()

        try:
            await pg_race.run(read, write, witness)
        finally:
            release.set()
        assert bool(result) is not privacy_first
