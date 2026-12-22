"""Postgres-only behaviour the SQLite harness can't model (see the `pg_client` fixture).

The default suite runs on in-memory SQLite, which has no vector type (so the pgvector
`record_chunks` table is skipped), no pg_trgm, and no native enums. That leaves three
essential behaviours provable only against a real Postgres — most importantly the Tier-2
RAG-purge security invariant, which `test_rag_tier2.py` can only assert by grepping source.
This lane turns them into executing assertions. Skipped unless a Postgres is reachable.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

from app import db
from app.rag.indexer import reindex_family
from app.rag.retrieval import retrieve
from app.security.principal import Principal
from tests.account_acceptance import valid_acceptance
from tests.event_helpers import resolve_body

pytestmark = pytest.mark.pg


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


def _unique_email(stem: str) -> str:
    # Unique per run so re-runs against a persistent CI Postgres don't 409 on register.
    return f"{stem}-{uuid.uuid4().hex[:10]}@example.com"


@pytest.mark.asyncio
async def test_tier2_stale_chunk_never_retrieved_over_pgvector(pg_client):
    """The essential invariant #1 on the vector path: a record indexed into the pgvector
    store and THEN flipped to Tier-2 (without a reindex — a stale chunk) must never surface
    through retrieval. Provable only here — SQLite skips the vector table entirely."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("rag"))
    family_id = uuid.UUID(unit_id)
    rec = await pg_client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": self_id,
            "record_type": "note",
            "title": "Cardiology consult",
            "body": "Patient reports intermittent chest pain on exertion.",
        },
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text
    record_id = uuid.UUID(rec.json()["id"])

    # Index into the pgvector store.
    async with db.SessionLocal() as s:
        written = await reindex_family(s, family_id)
        await s.commit()
    assert written >= 1, "record should have produced at least one chunk"

    principal = Principal.worker("rag-test")
    # Before walling off: the chunk is retrievable.
    async with db.SessionLocal() as s:
        hits = await retrieve(s, family_id, "chest pain", principal)
        await s.commit()
    assert any(h.source_id == record_id for h in hits), "indexed record should be retrievable"

    # Flip to Tier-2 DIRECTLY on the column, leaving the chunk in place — simulating a flag
    # flip that didn't reindex (the exact stale-chunk scenario the retrieval filter guards).
    from sqlalchemy import update

    from app.models.record import MedicalRecord

    async with db.SessionLocal() as s:
        await s.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == record_id)
            .values(exclude_from_processing=True)
        )
        await s.commit()

    # After walling off: retrieval must NOT surface the (still-present) chunk.
    async with db.SessionLocal() as s:
        hits_after = await retrieve(s, family_id, "chest pain", principal)
        await s.commit()
    assert all(h.source_id != record_id for h in hits_after), (
        "Tier-2 record leaked through the vector store — retrieval filter regressed"
    )


@pytest.mark.asyncio
async def test_pg_trgm_food_catalog_search(pg_client):
    """The catalog search rides a pg_trgm GIN index (SQLite has no trigram support). A custom
    food is found by a partial, case-insensitive query."""
    token, unit_id, _self = await _ctx(pg_client, _unique_email("trgm"))
    marker = f"Zqxwv Berry Muffin {uuid.uuid4().hex[:6]}"
    # FoodCatalogCreate extends Nutrients — nutrient fields are flat (not nested under a key).
    made = await pg_client.post(
        f"/families/{unit_id}/food-catalog",
        json={"name": marker, "calories": 250},
        headers=_auth(token),
    )
    assert made.status_code in (200, 201), made.text
    found = (
        await pg_client.get(
            f"/families/{unit_id}/food-catalog",
            params={"q": "zqxwv"},
            headers=_auth(token),
        )
    ).json()
    names = [f["name"] for f in found]
    assert marker in names, f"pg_trgm search did not find the custom food; got {names}"


@pytest.mark.asyncio
async def test_native_enum_missed_event_status(pg_client):
    """`missed` is a native-enum value added by an `ALTER TYPE ... ADD VALUE` migration
    (`EventStatus`). Resolving an event to it must persist on a real native enum — a broken
    enum migration would fail here but is invisible on SQLite (which stores enums as text)."""
    token, unit_id, self_id = await _ctx(pg_client, _unique_email("enum"))
    ev = await pg_client.post(
        f"/families/{unit_id}/events",
        json={
            "member_id": self_id,
            "event_type": "appointment",
            "title": "Check-up",
            "scheduled_for": (datetime.date.today() - datetime.timedelta(days=1)).isoformat(),
        },
        headers=_auth(token),
    )
    assert ev.status_code == 201, ev.text
    event_id = ev.json()["id"]
    resolved = await pg_client.post(
        f"/families/{unit_id}/events/{event_id}/resolve",
        json=await resolve_body(event_id, "missed"),
        headers=_auth(token),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "missed"
