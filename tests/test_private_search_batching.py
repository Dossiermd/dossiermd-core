"""Search filters the corpus without row locks, then locks only released matches."""

import datetime
import time
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app import db
from app.models.record import MedicalRecord, RecordType
from app.security.field_aad import field_aad
from app.security.principal import Principal
from app.services import search_index
from tests.device_transport import open_family_cipher
from tests.hub_helpers import ctx

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


@contextmanager
def observed_queries():
    statements = []

    def observe(state):
        if state.is_select:
            statements.append(state.statement)

    event.listen(Session, "do_orm_execute", observe)
    try:
        yield statements
    finally:
        event.remove(Session, "do_orm_execute", observe)


async def seeded_records(client, count=24):
    token, fid, mid = await ctx(client, "batched-search@example.com")
    ids = []
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, Principal.worker("test"), reason="synthetic search fixture"
        ) as cipher:
            for n in range(count):
                sid = uuid.uuid4()
                ids.append(sid)
                session.add(
                    MedicalRecord(
                        id=sid,
                        family_id=fid,
                        member_id=mid,
                        record_type=RecordType.allergy,
                        title_ciphertext=cipher.encrypt_str(
                            f"Needle {n}", context=field_aad("record", sid, "title_ciphertext")
                        ),
                        occurred_on=datetime.date(2026, 10, 1),
                    )
                )
        await session.commit()
    return token, fid, mid, ids


def entries(mid, ids):
    return [
        search_index.SearchEntry("record", str(sid), str(mid), "Needle", "", "needle")
        for sid in ids
    ]


async def test_corpus_filter_uses_no_advisory_or_row_locks(client):
    _, fid, mid, ids = await seeded_records(client)
    async with db.SessionLocal() as session:
        with observed_queries() as queries:
            allowed = await search_index.current_search_entries(session, fid, entries(mid, ids))
        assert len(allowed) == len(ids)
        assert len(queries) <= 2
        assert not any(getattr(q, "_for_update_arg", None) is not None for q in queries)
        assert not session.info.get("family_crypto_locks")
        assert not session.info.get("family_crypto_read_locks")


async def test_search_locks_only_ranked_matches(client, monkeypatch):
    token, fid, mid, ids = await seeded_records(client, count=80)
    search_index.clear_all()
    search_index._cache[str(fid)] = search_index.FamilySearchIndex(
        entries(mid, ids), time.monotonic(), False
    )
    with observed_queries() as queries:
        result = await client.get(
            f"/families/{fid}/search?q=needle", headers={"Authorization": f"Bearer {token}"}
        )
    assert result.status_code == 200, result.text
    assert len([hit for hit in result.json()["hits"] if hit["kind"] == "record"]) == 50
    locked_ids = set()
    for query in queries:
        if getattr(query, "_for_update_arg", None) is not None:
            for value in query.compile().params.values():
                if isinstance(value, (list, tuple, set)):
                    locked_ids.update(sid for sid in value if sid in ids)
    assert len(locked_ids) == 50


async def test_cold_build_query_count_is_batched(client, record_property):
    _, fid, _, ids = await seeded_records(client)
    async with db.SessionLocal() as session:
        with observed_queries() as queries:
            # _build returns (the index, the copy it caches).
            index, _cached = await search_index._build(session, fid, Principal.worker("test"))
        assert len([entry for entry in index.entries if entry.kind == "record"]) == len(ids)
        record_property("select_queries", len(queries))
        assert len(queries) <= 60
        assert not session.info.get("family_crypto_locks")


async def test_cache_admission_has_no_family_locks(client, monkeypatch):
    token, fid, _, _ = await seeded_records(client, count=1)
    search_index.clear_all()
    held = []
    request_sessions = []

    class Admission:
        async def __aenter__(self):
            for session in request_sessions:
                assert not session.in_transaction()
                assert not session.info.get("family_crypto_locks")
                assert not session.info.get("family_crypto_read_locks")
            return self

        async def __aexit__(self, *args):
            return False

    original = search_index.get_family_index

    async def index(session, *args, **kwargs):
        request_sessions.append(session)
        held.append(dict(session.info))
        return await original(session, *args, **kwargs)

    monkeypatch.setattr("app.api.search.get_family_index", index)
    monkeypatch.setattr(search_index, "_semaphore", Admission)
    result = await client.get(
        f"/families/{fid}/search?q=needle", headers={"Authorization": f"Bearer {token}"}
    )
    assert result.status_code == 200, result.text
    assert held and not held[0].get("family_crypto_locks")
    assert not held[0].get("family_crypto_read_locks")


async def test_shared_search_lock_cannot_be_used_as_a_write_lease(client):
    from app.security import locks

    _, fid, _, _ = await seeded_records(client, count=1)
    async with db.SessionLocal() as session:
        await locks.acquire_family_crypto_read_lock(session, fid)
        assert fid not in session.info.get("family_crypto_locks", {})
        with pytest.raises(RuntimeError, match="read lock"):
            await locks.acquire_family_crypto_lock(session, fid, blocking=True)
        await session.rollback()
        assert not session.info.get("family_crypto_read_locks")
        await locks.acquire_family_crypto_lock(session, fid, blocking=True)


@pytest.mark.parametrize("revoked", ["membership", "session"])
async def test_cold_search_rechecks_authority_after_admission(client, monkeypatch, revoked):
    from sqlalchemy import delete, update

    from app.models.family import Membership
    from app.models.user import User

    token, fid, _, _ = await seeded_records(client, count=1)
    search_index.clear_all()
    materialized = []
    original = search_index._entries

    def materialize(*args):
        materialized.append(True)
        return original(*args)

    class Admission:
        async def __aenter__(self):
            async with db.SessionLocal() as other:
                if revoked == "membership":
                    await other.execute(delete(Membership).where(Membership.family_id == fid))
                else:
                    await other.execute(update(User).values(token_version=User.token_version + 1))
                await other.commit()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(search_index, "_entries", materialize)
    monkeypatch.setattr(search_index, "_semaphore", Admission)
    response = await client.get(
        f"/families/{fid}/search?q=needle", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == (403 if revoked == "membership" else 401), response.text
    assert not materialized
    assert str(fid) not in search_index._cache


@pytest.mark.parametrize("revoked", ["membership", "session"])
async def test_warm_search_rechecks_authority_before_release(client, monkeypatch, revoked):
    from sqlalchemy import delete, update

    from app.models.family import Membership
    from app.models.user import User

    token, fid, mid, ids = await seeded_records(client, count=1)
    search_index.clear_all()
    search_index._cache[str(fid)] = search_index.FamilySearchIndex(
        entries(mid, ids), time.monotonic(), False
    )
    original = search_index.get_family_index

    async def index(*args, **kwargs):
        result = await original(*args, **kwargs)
        async with db.SessionLocal() as other:
            if revoked == "membership":
                await other.execute(delete(Membership).where(Membership.family_id == fid))
            else:
                await other.execute(update(User).values(token_version=User.token_version + 1))
            await other.commit()
        return result

    monkeypatch.setattr("app.api.search.get_family_index", index)
    response = await client.get(
        f"/families/{fid}/search?q=needle", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == (403 if revoked == "membership" else 401), response.text
