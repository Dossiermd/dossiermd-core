"""A shared journal: the author's device saves the words again
under the family's keys, and seals them again when the journal is made private."""

from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.api.journal as journal_api
import app.db as _appdb
from app.models.audit import AuditLog
from app.models.family import FamilyMember, Membership, Role
from app.security.envelope import encrypt_journal_prose
from tests.test_tno_journal_v4 import _bundle, _grant_headers
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper

pytestmark = pytest.mark.asyncio

PASSWORD = "Shared-Journal-Pass-1!"
WORDS = "Slept badly, worried about the scan."
VK = b"\x51" * 32
DAY = datetime.date(2026, 11, 30)


class World:
    """An author with one sealed entry, and a co-member of the same family."""

    def __init__(self, client, reg, token, other, member_id):
        self.client, self.reg, self.token, self.other = client, reg, token, other
        self.fid, self.uid, self.member_id = reg["family_id"], reg["user_id"], member_id

    async def call(self, method, path, *, token=None, params=None, **body):
        path = f"/families/{self.fid}{path}"
        return await self.client.request(
            method,
            path,
            params=params,
            headers=_grant_headers(token or self.token, method, path, _bundle(self.reg)),
            **({"json": body} if body else {}),
        )

    async def read(self, token=None):
        return await self.call(
            "GET",
            "/journal-entries",
            token=token,
            params={"member_id": str(self.member_id), "start": DAY.isoformat()},
        )

    async def visibility(self, value, token=None):
        return await self.call(
            "PATCH",
            f"/members/{self.member_id}/journal-visibility",
            token=token,
            journal_visibility=value,
        )

    async def words(self, entry, token=None, member_id=None, **form):
        item = {"id": entry["id"], "expected_updated_at": entry["updated_at"], **form}
        return await self.call(
            "POST",
            f"/members/{member_id or self.member_id}/journal-words",
            token=token,
            entries=[item],
        )


def sealed(words=WORDS, author=None):
    return encrypt_journal_prose(
        VK,
        words,
        author_user_id=author,
        entry_date_iso=DAY.isoformat(),
        place=("family", "person"),
    )


@pytest.fixture
async def world(client):
    reg = await _opaque_register_helper(client, email="author@example.com", password=PASSWORD)
    await _opaque_register_helper(client, email="reader@example.com", password=PASSWORD)
    _, author, _ = await _opaque_login_helper(client, email="author@example.com", password=PASSWORD)
    _, reader, _ = await _opaque_login_helper(client, email="reader@example.com", password=PASSWORD)
    other = reader["access_token"]
    me = await client.get("/me", headers={"Authorization": f"Bearer {other}"})
    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == reg["family_id"], FamilyMember.user_id == reg["user_id"]
            )
        )
        session.add(
            Membership(
                family_id=reg["family_id"],
                user_id=uuid.UUID(me.json()["id"]),
                role=Role.admin,
            )
        )
        await session.commit()
    world = World(client, reg, author["access_token"], other, member_id)
    saved = await world.call(
        "PUT",
        "/journal-entries",
        member_id=str(member_id),
        entry_date=DAY.isoformat(),
        encrypted_text=sealed(author=reg["user_id"]),
        mood=2,
        tags=["sleep"],
    )
    assert saved.status_code == 200, saved.text
    world.entry = saved.json()
    return world


async def test_the_family_reads_the_words_only_after_the_author_shares_them(world):
    # Never shared: the server takes no plain words by any path, and nobody else gets in.
    refused = await world.words(world.entry, text=WORDS)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "journal_visibility_changed"
    plain = await world.call(
        "PUT",
        "/journal-entries",
        member_id=str(world.member_id),
        entry_date=DAY.isoformat(),
        text=WORDS,
        expected_updated_at=world.entry["updated_at"],
    )
    assert plain.status_code == 422
    assert (await world.read(world.other)).status_code == 403

    # Shared, and not saved again yet: the row is open, its words are not.
    assert (await world.visibility("family")).status_code == 200
    [row] = (await world.read(world.other)).json()
    assert (row["text"], row["encrypted_text"]) == ("", world.entry["encrypted_text"])

    done = await world.words(world.entry, text=WORDS)
    assert (done.status_code, done.json()) == (200, {"skipped_ids": []}), done.text
    [row] = (await world.read(world.other)).json()
    # Only the words changed: the revision stays, so an open editor is not refused over it.
    revision = world.entry["updated_at"].removesuffix("Z")  # SQLite reads it back without a zone
    assert row == {
        **world.entry,
        "text": WORDS,
        "encrypted_text": None,
        "author_user_id": None,
        "updated_at": revision,
    }

    # Private again: closed at once, and only sealed words are taken.
    assert (await world.visibility("private")).status_code == 200
    assert (await world.read(world.other)).status_code == 403
    assert (await world.words(world.entry, text=WORDS)).status_code == 409
    done = await world.words(world.entry, encrypted_text=sealed(author=world.uid))
    assert (done.status_code, done.json()) == (200, {"skipped_ids": []}), done.text
    [row] = (await world.read()).json()
    assert row["text"] == ""
    assert row["encrypted_text"]
    assert row["author_user_id"] == str(world.uid)
    assert (row["mood"], row["tags"]) == (2, ["sleep"])
    assert row["updated_at"] == revision

    async with _appdb.SessionLocal() as session:
        reasons = list(await session.scalars(select(AuditLog.reason)))
    assert not any(WORDS in (reason or "") for reason in reasons)


async def test_an_ordinary_save_stays_sealed_while_shared(world):
    await world.visibility("family")
    plain = await world.call(
        "PUT",
        "/journal-entries",
        member_id=str(world.member_id),
        entry_date=DAY.isoformat(),
        text=WORDS,
        expected_updated_at=world.entry["updated_at"],
    )
    assert plain.status_code == 422


async def test_nobody_but_the_author_saves_the_words(world):
    await world.visibility("family")
    # An admin of the family may read a shared journal, never write in it or share it.
    refused = await world.words(world.entry, token=world.other, text="Not what they wrote.")
    assert refused.status_code == 403
    async with _appdb.SessionLocal() as session:
        child = FamilyMember(family_id=world.fid, display_name="Child", is_self=False)
        session.add(child)
        await session.commit()
        child_id = child.id
    # A caregiver writes an unclaimed person's journal, but it has no author to seal for.
    assert (await world.words(world.entry, member_id=child_id, text="x")).status_code == 403
    [row] = (await world.read()).json()
    assert row["encrypted_text"] == world.entry["encrypted_text"]


async def test_changed_unknown_and_finished_entries_are_left_as_they_were(world):
    await world.visibility("family")
    old = {**world.entry, "updated_at": "2026-01-01T00:00:00Z"}
    unknown = {**world.entry, "id": str(uuid.uuid4())}
    for item in (old, unknown):
        answer = await world.words(item, text="Older words.")
        assert answer.json() == {"skipped_ids": [item["id"]]}
    assert (await world.words(world.entry, text=WORDS)).json() == {"skipped_ids": []}
    # Said twice, as after a lost answer: the second one changes nothing.
    again = await world.words(world.entry, text="Other words.")
    assert again.json() == {"skipped_ids": [world.entry["id"]]}
    [row] = (await world.read()).json()
    assert row["text"] == WORDS


async def test_an_entry_as_long_as_the_phones_allow_can_be_shared_and_sealed_again(world):
    long = "a" * 16_384
    await world.visibility("family")
    assert (await world.words(world.entry, text=long + "a")).status_code == 422
    done = await world.words(world.entry, text=long)
    assert (done.status_code, done.json()) == (200, {"skipped_ids": []}), done.text
    await world.visibility("private")
    done = await world.words(world.entry, encrypted_text=sealed(long, author=world.uid))
    assert (done.status_code, done.json()) == (200, {"skipped_ids": []}), done.text


async def test_a_batch_is_bounded_and_names_one_form(world):
    await world.visibility("family")
    both = await world.words(world.entry, text=WORDS, encrypted_text=sealed(author=world.uid))
    assert both.status_code == 422
    assert (await world.words(world.entry)).status_code == 422
    item = {"id": world.entry["id"], "expected_updated_at": world.entry["updated_at"], "text": "x"}
    many = await world.call(
        "POST", f"/members/{world.member_id}/journal-words", entries=[item] * 26
    )
    assert many.status_code == 422
    await world.visibility("private")
    assert (await world.words(world.entry, encrypted_text="AAAA")).status_code == 422


async def test_a_refused_batch_starts_no_lookup_lock_or_decrypt(world, monkeypatch):
    async def refuse(_redis, _family_id):
        raise HTTPException(429, "Too many attempts. Please wait a moment and try again.")

    async def forbidden(*_args, **_kwargs):
        pytest.fail("work started after admission refused")

    monkeypatch.setattr(journal_api, "admit_journal_words", refuse)
    for name in ("acquire_family_crypto_lock", "require_journal_access", "swap_journal_words"):
        monkeypatch.setattr(journal_api, name, forbidden)
    assert (await world.words(world.entry, text=WORDS)).status_code == 429


@pytest.mark.pg_race
@pytest.mark.foundation_redis
async def test_journal_words_admission(pg_client, monkeypatch):
    """The reviewed limiter's evidence: the real closed script on real Redis, through the real
    route, refusing before any lookup."""
    import os

    from redis.asyncio import Redis

    from app.deps import get_redis
    from app.main import app
    from tests.test_measurements_latest_family_route import _signup

    token, unit_id, me = await _signup(pg_client, f"words-{uuid.uuid4().hex}@example.com")
    url = f"/families/{unit_id}/members/{me}/journal-words"
    item = {"id": str(uuid.uuid4()), "expected_updated_at": "2026-01-01T00:00:00Z", "text": "x"}
    key = f"rl:journal-words:family:{unit_id}"

    async def send():
        headers = {"Authorization": f"Bearer {token}"}
        return await pg_client.post(url, json={"entries": [item]}, headers=headers)

    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            assert (await send()).status_code == 409  # the journal is private
            assert await redis.hget(key, "count") == b"1"
            assert 0 < await redis.pttl(key) <= 60_000
            await redis.hset(key, "count", 120)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            for name in ("acquire_family_crypto_lock", "require_journal_access"):
                monkeypatch.setattr(journal_api, name, forbidden)
            refused = await send()
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
        finally:
            await redis.delete(key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous
