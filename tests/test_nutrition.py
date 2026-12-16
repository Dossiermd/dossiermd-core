"""Food-diary read window: default bound + off-loop decrypt."""

from __future__ import annotations

import datetime
import uuid

import pytest

from tests.account_acceptance import valid_acceptance
from tests.test_idempotency import _idem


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
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit, self_id


def _batch(member):
    return {
        "member_id": member,
        "logged_on": "2026-10-16",
        "meal": "lunch",
        "entries": [
            {"name": "Fictional oats", "nutrients": {"calories": 100}},
            {"name": "Fictional milk", "nutrients": {"calories": 50}},
        ],
    }


@pytest.mark.asyncio
async def test_food_batch_lost_response_replays_without_applying_changed_rows(client, monkeypatch):
    from app.api import nutrition

    token, family, member = await _ctx(client, "w2b-batch@example.com")
    url, body = f"/families/{family}/food-entries/batch", _batch(member)
    headers = _idem(token, "w2b-food-batch-0001")
    published = []

    async def publish(redis, family_id, topic):
        published.append((family_id, topic))

    monkeypatch.setattr(nutrition, "publish_change", publish)
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert len(first.json()) == 2
    replay = await client.post(
        url,
        headers=headers,
        json={
            **body,
            "logged_on": "2026-10-17",
            "meal": "dinner",
            "entries": [{"name": "Changed proposal", "nutrients": {"calories": 900}}],
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == {"id": member, "idempotent_replay": True}
    rows = await client.get(
        f"/families/{family}/food-entries",
        headers=_auth(token),
        params={"member_id": member, "start": "2026-10-16", "end": "2026-10-17"},
    )
    assert {r["id"] for r in rows.json()} == {r["id"] for r in first.json()}
    assert sorted(r["name"] for r in rows.json()) == ["Fictional milk", "Fictional oats"]
    assert published == [(uuid.UUID(family), "nutrition")]


@pytest.mark.asyncio
async def test_food_batch_receipt_cannot_acknowledge_another_member(client):
    token, family, member = await _ctx(client, "w2b-batch-member@example.com")
    other = await client.post(
        f"/families/{family}/members",
        headers=_auth(token),
        json={"display_name": "Fictional Robin"},
    )
    assert other.status_code == 201, other.text
    url, headers = f"/families/{family}/food-entries/batch", _idem(token, "w2b-batch-member")
    assert (await client.post(url, json=_batch(member), headers=headers)).status_code == 201
    refused = await client.post(url, json=_batch(other.json()["id"]), headers=headers)
    assert refused.status_code == 409, refused.text


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "short", "invalid key", "x" * 65])
async def test_food_batch_legacy_and_invalid_keys_keep_unkeyed_behavior(client, key):
    from sqlalchemy import select

    from app import db
    from app.models.idempotency import IdempotencyKey

    token, family, member = await _ctx(client, "w2b-batch-legacy@example.com")
    headers = _auth(token) if key is None else _idem(token, key)
    url = f"/families/{family}/food-entries/batch"
    replies = [await client.post(url, json=_batch(member), headers=headers) for _ in range(2)]
    assert [r.status_code for r in replies] == [201, 201]
    assert {r["id"] for r in replies[0].json()}.isdisjoint(r["id"] for r in replies[1].json())
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(IdempotencyKey))).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["foreign_member", "viewer", "flag", "empty", "too_many"])
async def test_food_batch_refusals_precede_reservation(client, monkeypatch, refusal):
    from sqlalchemy import select

    from app import db
    from app.api import nutrition
    from app.models.family import Membership, Role
    from app.models.feature_flag import FeatureFlag
    from app.models.idempotency import IdempotencyKey

    token, family, member = await _ctx(client, "w2b-batch-guard@example.com")
    body, expected = _batch(member), 404
    if refusal == "foreign_member":
        _, _, foreign = await _ctx(client, "w2b-batch-foreign@example.com")
        body["member_id"] = foreign
    elif refusal == "viewer":
        async with db.SessionLocal() as session:
            membership = await session.scalar(
                select(Membership).where(Membership.family_id == uuid.UUID(family))
            )
            membership.role = Role.viewer
            await session.commit()
        expected = 403
    elif refusal == "flag":
        async with db.SessionLocal() as session:
            session.add(FeatureFlag(key="nutrition", default_enabled=False, rules={}))
            await session.commit()
    else:
        body["entries"] = [] if refusal == "empty" else body["entries"][:1] * 51
        expected = 422

    async def no_reservation(*args, **kwargs):
        pytest.fail("refusal reached reservation")

    monkeypatch.setattr(nutrition, "reserve", no_reservation)
    reply = await client.post(
        f"/families/{family}/food-entries/batch",
        json=body,
        headers=_idem(token, "w2b-batch-refused"),
    )
    assert reply.status_code == expected, reply.text
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(IdempotencyKey))).all() == []


@pytest.mark.asyncio
async def test_list_food_entries_defaults_to_a_bounded_window(client):
    """Omitting `start` must NOT return (and therefore decrypt) the entire diary.

    Regression: every comparable Tier-1 list got a default window in the 2026-07 scaling
    pass (sleep 366, journal 90, triggers 180); food entries were missed.
    """
    from app.services.nutrition import DEFAULT_WINDOW_DAYS

    token, unit, me = await _ctx(client, "diarywindow@example.com")
    today = datetime.date.today()
    ancient = today - datetime.timedelta(days=DEFAULT_WINDOW_DAYS + 30)

    for logged_on, name in ((ancient, "ancient"), (today, "recent")):
        resp = await client.post(
            f"/families/{unit}/food-entries",
            json={
                "member_id": me,
                "logged_on": logged_on.isoformat(),
                "meal": "breakfast",
                "name": name,
                "nutrients": {"calories": 100},
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    resp = await client.get(
        f"/families/{unit}/food-entries",
        params={"member_id": me},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    names = [e["name"] for e in resp.json()]
    assert "recent" in names
    assert "ancient" not in names


@pytest.mark.asyncio
async def test_nutrient_sources_ranks_usda_foods_by_the_requested_nutrient(db_session):
    from app.models.nutrition import FoodCatalogItem
    from app.services.nutrition import nutrient_sources

    db_session.add_all(
        [
            FoodCatalogItem(
                name="Kale", source="usda", serving_qty=100, serving_unit="g", calcium_mg=150
            ),
            FoodCatalogItem(
                name="Cheddar", source="usda", serving_qty=100, serving_unit="g", calcium_mg=720
            ),
            # A branded OFF row must never surface: ranking raw per-100 g across Open Food
            # Facts returns milk powder and protein mixes, not foods anyone would name.
            FoodCatalogItem(
                name="Milk powder",
                source="off",
                serving_qty=100,
                serving_unit="g",
                calcium_mg=900,
            ),
        ]
    )
    await db_session.flush()

    rows = await nutrient_sources(db_session, "calcium_mg", limit=5)

    assert [r.name for r in rows] == ["Cheddar", "Kale"]


@pytest.mark.asyncio
async def test_nutrient_sources_skips_foods_with_none_of_the_nutrient(db_session):
    from app.models.nutrition import FoodCatalogItem
    from app.services.nutrition import nutrient_sources

    db_session.add(
        FoodCatalogItem(
            name="Water", source="usda", serving_qty=100, serving_unit="g", calcium_mg=0
        )
    )
    await db_session.flush()

    assert await nutrient_sources(db_session, "calcium_mg", limit=5) == []


@pytest.mark.asyncio
async def test_nutrient_sources_rejects_a_nutrient_outside_the_allow_list(db_session):
    from app.services.nutrition import nutrient_sources

    # The nutrient name arrives from the client; it must never reach a column lookup
    # unvalidated.
    with pytest.raises(ValueError):
        await nutrient_sources(db_session, "name); drop table food_catalog_items;--", limit=5)


@pytest.mark.asyncio
async def test_food_search_ranks_imported_matches_by_match_then_popularity(db_session):
    """At full Open Food Facts size a common word matches ~21k products. Alphabetical order put
    "0295 Milk Chocolate Baking Chips" above real milk; popularity alone put "Milka galette"
    first. Imported matches rank by how the name matches (exact → starts with the word → the
    word anywhere → letters inside a word), then OFF scan count, after a family's own and the
    curated foods; unscanned rows last within a tier."""
    import uuid

    from app.models.nutrition import FoodCatalogItem
    from app.services.nutrition import search_catalog

    def food(name: str, **kw) -> FoodCatalogItem:
        return FoodCatalogItem(name=name, serving_qty=100, serving_unit="g", **kw)

    db_session.add_all(
        [
            food("Milka galette choco", source="off", popularity=271),
            food("0295 Milk Chocolate Baking Chips", source="off", popularity=2),
            food("Milk, whole, 3.25% milkfat", source="usda"),
            food("Semi-skimmed milk", source="off", popularity=840),
            food("Organic coconut milk", source="off", popularity=201),
            food("Milk", source="off", popularity=5),
            food("Whole milk", source="seed", verified=True),
        ]
    )
    await db_session.flush()

    rows = await search_catalog(db_session, uuid.uuid4(), "Milk")

    assert [item.name for item, _ in rows] == [
        "Whole milk",
        "Milk",
        "Milk, whole, 3.25% milkfat",
        "Semi-skimmed milk",
        "Organic coconut milk",
        "0295 Milk Chocolate Baking Chips",
        "Milka galette choco",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["flush", "commit"])
async def test_food_batch_transaction_rollback(client, monkeypatch, boundary):
    # Same real endpoint/observer assertions as PG, without a concurrency claim on SQLite.
    from app import db
    from tests.test_food_batch_retry_pg import test_food_batch_rollback_releases_same_key

    class Observer:
        observer = staticmethod(lambda: db.SessionLocal())

    await test_food_batch_rollback_releases_same_key(Observer(), client, monkeypatch, boundary)


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["viewer", "flag", "erased_member", "foreign_photo"])
async def test_food_batch_spent_receipt_still_checks_current_authority(client, cut):
    from sqlalchemy import select

    from app import db
    from app.models.family import FamilyMember, Membership, Role
    from app.models.feature_flag import FeatureFlag
    from tests.test_food_estimate import _upload_photo

    token, family, member = await _ctx(client, "w2b-batch-spent@example.com")
    url, body = f"/families/{family}/food-entries/batch", _batch(member)
    headers = _idem(token, "w2b-batch-spent")
    assert (await client.post(url, json=body, headers=headers)).status_code == 201
    expected = 404
    if cut == "foreign_photo":
        other_token, other_family, other = await _ctx(client, "w2b-batch-other@example.com")
        photo = await _upload_photo(client, other_token, other_family, other)
        assert photo.status_code == 201, photo.text
        body["meal_photo_id"] = photo.json()["id"]
    else:
        async with db.SessionLocal() as session:
            if cut == "viewer":
                membership = await session.scalar(
                    select(Membership).where(Membership.family_id == uuid.UUID(family))
                )
                membership.role = Role.viewer
                expected = 403
            elif cut == "flag":
                session.add(FeatureFlag(key="nutrition", default_enabled=False, rules={}))
            else:
                person = await session.get(FamilyMember, uuid.UUID(member))
                person.erasure_requested_at = datetime.datetime.now(datetime.UTC)
            await session.commit()
    refused = await client.post(url, json=body, headers=headers)
    assert refused.status_code == expected, refused.text
