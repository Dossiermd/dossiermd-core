"""Family READS share the crypto lock; writers, rotation and cuts still exclude them.

v0.1.4 opened every read with the default write lease, so each GET took the EXCLUSIVE
``dm_family_crypto`` advisory lock to commit and Home's reads of one family ran one at a
time (perf/read-locks, 2026-11-12). A read lease now takes the SHARED mode of the same key:
two readers proceed together, while an exclusive holder (a writer, DEK rotation, a
membership cut or erasure) still waits for readers and makes readers wait for it.
"""

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import select, text

from app.models.record import MedicalRecord
from app.security.boundary import open_family_cipher
from app.security.locks import (
    acquire_family_crypto_lock,
    acquire_family_crypto_read_lock,
)
from app.security.principal import Principal
from tests.hub_helpers import add_condition, add_reading, add_supplement, auth, ctx
from tests.test_photos import PNG

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.asyncio,
    pytest.mark.security_foundation,
]

PRINCIPAL = Principal.worker("perf-read-locks-test")


async def _blocked_by(pg_race, holder_pid: int) -> int:
    """Poll until some backend waits on ``holder_pid``; return the waiter's pid."""
    async with asyncio.timeout(pg_race.watchdog_seconds):
        async with pg_race.observer() as session:
            while True:
                waiter = await session.scalar(
                    text(
                        "SELECT pid FROM pg_stat_activity"
                        " WHERE :holder = ANY(pg_blocking_pids(pid)) LIMIT 1"
                    ),
                    {"holder": holder_pid},
                )
                if waiter is not None:
                    return int(waiter)
                await asyncio.sleep(0.01)


async def _seeded_family(pg_client):
    token, fid, mid = await ctx(pg_client, f"read-locks-{uuid.uuid4().hex[:10]}@example.com")
    now = datetime.datetime.now(datetime.UTC)
    await add_condition(pg_client, token, fid, mid, "Synthetic asthma")
    await add_reading(pg_client, token, fid, mid, "weight", 70.5, now - datetime.timedelta(days=1))
    await add_reading(pg_client, token, fid, mid, "weight", 70.1, now - datetime.timedelta(hours=2))
    await add_supplement(pg_client, token, fid, mid, "Synthetic vitamin D")
    event = await pg_client.post(
        f"/families/{fid}/events",
        json={
            "member_id": str(mid),
            "title": "Synthetic check-up",
            "event_type": "appointment",
            "scheduled_for": (now + datetime.timedelta(days=3)).date().isoformat(),
        },
        headers=auth(token),
    )
    assert event.status_code == 201, event.text
    return token, fid, mid


def _home_reads(fid, mid):
    now = datetime.datetime.now(datetime.UTC)
    start = (now - datetime.timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "feature-flags": f"/feature-flags?family_id={fid}",
        "notifications": f"/families/{fid}/notifications",
        "records": f"/families/{fid}/records?member_id={mid}",
        "summary": f"/families/{fid}/measurements/summary?start={start}&end={end}",
        "measurements": f"/families/{fid}/measurements?start={start}&max_points=200",
        "supplements": f"/families/{fid}/supplements",
        "events": f"/families/{fid}/events",
    }


# Every one of these opened the exclusive lock on v0.1.4 (lockcount-v014e.log).
HOME_LOCKING_READS = (
    "feature-flags",
    "records",
    "summary",
    "measurements",
    "supplements",
    "events",
)


async def test_home_reads_do_not_wait_for_another_reader(pg_race, pg_client):
    """(a) A family reader holding the shared lock does not hold up any Home read."""
    token, fid, mid = await _seeded_family(pg_client)
    async with pg_race.participant("long-reader") as reader:
        await acquire_family_crypto_read_lock(reader.session, fid)
        for name, path in _home_reads(fid, mid).items():
            # An exclusive acquirer would queue behind the reader until lock_timeout.
            async with asyncio.timeout(5):
                response = await pg_client.get(path, headers=auth(token))
            assert response.status_code == 200, (name, response.text)


@pytest.mark.parametrize("name", HOME_LOCKING_READS)
async def test_home_read_still_waits_for_an_exclusive_holder(pg_race, pg_client, name):
    """(b)/(d) A writer, rotation or cut holding the family key still blocks the read."""
    token, fid, mid = await _seeded_family(pg_client)
    path = _home_reads(fid, mid)[name]
    async with pg_race.participant("writer") as writer:
        await acquire_family_crypto_lock(writer.session, fid, blocking=True)
        responses = []

        async def read():
            responses.append(await pg_client.get(path, headers=auth(token)))

        async def witness():
            await _blocked_by(pg_race, writer.pid)
            await writer.session.commit()

        await pg_race.run(read, witness)
    assert responses[0].status_code == 200, responses[0].text


async def test_read_ciphers_of_one_family_proceed_together(pg_race, pg_client):
    """(a) Two read leases of the same family are open at the same time."""
    _, fid, _ = await _seeded_family(pg_client)
    async with (
        pg_race.participant("first-reader") as first,
        pg_race.participant("second-reader") as second,
    ):
        async with open_family_cipher(
            first.session, fid, PRINCIPAL, reason="first read", for_write=False
        ):
            async with asyncio.timeout(5):
                async with open_family_cipher(
                    second.session, fid, PRINCIPAL, reason="second read", for_write=False
                ):
                    pass


async def test_read_cipher_holds_off_dek_rotation_until_it_commits(pg_race, pg_client):
    """(d) What the lock protects: a reader decrypts under ONE key generation. Rotation
    re-encrypts every row; it must not commit between the reader's key and row reads."""
    from app.models.family_key import FamilyKey
    from tests.key_change_helpers import change_family_keys

    _, fid, _ = await _seeded_family(pg_client)
    async with (
        pg_race.participant("reader") as reader,
        pg_race.participant("rotation") as rotator,
    ):
        decrypted = []

        async def read():
            async with open_family_cipher(
                reader.session, fid, PRINCIPAL, reason="snapshot read", for_write=False
            ) as cipher:
                assert cipher.key_version == 1
                read_started.set()
                await rotation_waiting.wait()
                rows = list(
                    await reader.session.scalars(
                        select(MedicalRecord).where(MedicalRecord.family_id == fid)
                    )
                )
                decrypted.extend(
                    cipher.decrypt_str(
                        r.title_ciphertext, context=r.aad_context("title_ciphertext")
                    )
                    for r in rows
                )
            await reader.session.commit()

        async def rotate():
            await read_started.wait()
            await change_family_keys(rotator.session, fid, PRINCIPAL)
            await rotator.session.commit()

        async def witness():
            await read_started.wait()
            await pg_race.assert_blocked(rotator.pid, reader.pid)
            rotation_waiting.set()

        read_started, rotation_waiting = asyncio.Event(), asyncio.Event()
        await pg_race.run(read, rotate, witness)
    assert decrypted == ["Synthetic asthma"]
    async with pg_race.observer() as session:
        assert (
            await session.scalar(select(FamilyKey.key_version).where(FamilyKey.family_id == fid))
            == 2
        )
        async with open_family_cipher(
            session, fid, PRINCIPAL, reason="after rotation", for_write=False
        ) as cipher:
            row = await session.scalar(select(MedicalRecord).where(MedicalRecord.family_id == fid))
            assert cipher.decrypt_str(
                row.title_ciphertext, context=row.aad_context("title_ciphertext")
            ) == ("Synthetic asthma")


async def test_writer_lease_blocks_a_reader_until_it_commits(pg_race, pg_client):
    """(b) An open write lease (an encrypting writer) makes a new reader wait."""
    _, fid, _ = await _seeded_family(pg_client)
    async with (
        pg_race.participant("writer") as writer,
        pg_race.participant("reader") as reader,
    ):
        async with open_family_cipher(writer.session, fid, PRINCIPAL, reason="write"):
            pass

        async def read():
            async with open_family_cipher(
                reader.session, fid, PRINCIPAL, reason="read", for_write=False
            ):
                pass
            await reader.session.commit()

        async def witness():
            await pg_race.assert_blocked(reader.pid, writer.pid)
            await writer.session.commit()

        await pg_race.run(read, witness)


async def test_compaction_skips_a_family_while_it_is_read(pg_race, pg_client):
    """(d) Compaction's non-blocking try-lock still reports the family busy under a reader."""
    _, fid, _ = await _seeded_family(pg_client)
    async with (
        pg_race.participant("reader") as reader,
        pg_race.participant("compactor") as compactor,
    ):
        async with open_family_cipher(
            reader.session, fid, PRINCIPAL, reason="read", for_write=False
        ):
            assert not await acquire_family_crypto_lock(compactor.session, fid, blocking=False)
        await reader.session.commit()
        await compactor.session.rollback()
        assert await acquire_family_crypto_lock(compactor.session, fid, blocking=False)


async def test_two_readers_cannot_upgrade_into_a_deadlock(pg_race, pg_client):
    """(c) Two read-then-write transactions are refused at the upgrade, before PostgreSQL
    could deadlock them on the shared key; neither waits."""
    _, fid, _ = await _seeded_family(pg_client)
    async with (
        pg_race.participant("first") as first,
        pg_race.participant("second") as second,
    ):
        for participant in (first, second):
            async with open_family_cipher(
                participant.session, fid, PRINCIPAL, reason="read", for_write=False
            ):
                pass
        for participant in (first, second):
            async with asyncio.timeout(5):
                with pytest.raises(RuntimeError, match="cannot be upgraded"):
                    async with open_family_cipher(
                        participant.session, fid, PRINCIPAL, reason="write"
                    ):
                        pytest.fail("a read lease was upgraded")
        # Taking the writer lock up front in a fresh transaction works as before.
        await first.session.rollback()
        await second.session.rollback()
        async with open_family_cipher(first.session, fid, PRINCIPAL, reason="write"):
            pass


async def _token(pg_client, session_token):
    from tests.hub_helpers import PW

    minted = await pg_client.post(
        "/me/api-tokens",
        json={"name": "reader", "scopes": ["read"], "current_password": PW},
        headers=auth(session_token),
    )
    assert minted.status_code == 201, minted.text
    return minted.json()["token"]


async def _login(pg_race, fid):
    from app.models.family import Membership

    async with pg_race.observer() as session:
        return await session.scalar(select(Membership.user_id).where(Membership.family_id == fid))


async def test_api_and_page_reads_do_not_wait_for_another_reader(pg_race, pg_client):
    """A second read by the same login holds up nothing."""
    from app.services.inbound_mail.retention import lock_user_inbound_families

    token, fid, mid = await _seeded_family(pg_client)
    photo = await pg_client.put(
        f"/families/{fid}/members/{mid}/photo",
        files={"file": ("photo.png", PNG, "image/png")},
        headers=auth(token),
    )
    assert photo.status_code == 200, photo.text
    pat = await _token(pg_client, token)
    reads = [
        (pat, f"/api/v1/{path}")
        for path in ("members", "measurements", "supplements", "events", "records", "labs")
    ] + [
        (token, path)
        for path in (
            f"/families/{fid}/members/{mid}/photo",
            f"/families/{fid}/members/{mid}/report",
            f"/families/{fid}/lab-panels",
            f"/families/{fid}/journal-entries?member_id={mid}",
            f"/families/{fid}/family-history",
            f"/families/{fid}/intake-submissions",
            f"/feature-flags?family_id={fid}",
            "/auth/close-account/preview",
        )
    ]
    user_id = await _login(pg_race, fid)
    async with pg_race.participant("long-reader") as reader:
        await lock_user_inbound_families(reader.session, user_id, shared=True)
        for bearer, path in reads:
            async with asyncio.timeout(5):
                response = await pg_client.get(path, headers=auth(bearer))
            assert response.status_code == 200, (path, response.text)


async def test_revoking_all_tokens_does_not_wait_for_reads(pg_race, pg_client):
    """Overlapping reads can't hold off a revocation, and the token ends with its answer."""
    from app.services.inbound_mail.retention import lock_user_inbound_families

    token, fid, _ = await _seeded_family(pg_client)
    pat = await _token(pg_client, token)
    user_id = await _login(pg_race, fid)
    async with pg_race.participant("api-read") as reader:
        await lock_user_inbound_families(reader.session, user_id, shared=True)
        async with asyncio.timeout(5):
            revoked = await pg_client.delete("/me/api-tokens", headers=auth(token))
        assert revoked.status_code == 204, revoked.text
        refused = await pg_client.get("/api/v1/members", headers=auth(pat))
        assert refused.status_code == 401


async def test_a_read_inside_an_exclusive_freeze_still_locks_a_new_login(pg_race, pg_client):
    """A nested read must not leave a login unlocked for the change that holds the freeze."""
    from sqlalchemy.exc import DBAPIError

    from app.models.user import User
    from app.services.inbound_mail.retention import lock_user_inbound_families

    _, fid, _ = await _seeded_family(pg_client)
    user_id = await _login(pg_race, fid)
    async with pg_race.participant("change") as change, pg_race.participant("other") as other:
        await lock_user_inbound_families(
            change.session, None, additional_family_ids={uuid.UUID(str(fid))}
        )
        await lock_user_inbound_families(change.session, user_id, shared=True)
        with pytest.raises(DBAPIError):
            await other.session.execute(
                select(User.id).where(User.id == user_id).with_for_update(nowait=True)
            )
