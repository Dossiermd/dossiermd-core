"""Food estimation: the offline description parser and the sandboxed image sanitiser.

The security-shaped tests here are regressions for decisions that are easy to silently
undo:
  * EXIF (and therefore GPS) must not survive into the stored bytes.
  * A decompression bomb must be refused from the header, before any decode.
  * The sanitiser must fail CLOSED — a sandbox that cannot run stores nothing, rather than
    falling back to the un-stripped original.
"""

from __future__ import annotations

import io
from uuid import UUID

import pytest

from app.models.nutrition import FoodEntrySource
from app.services.food_estimate import (
    CONFIDENCE_EXACT,
    CONFIDENCE_FUZZY,
    MAX_FRAGMENTS,
    scale_nutrients,
    split_food_description,
)
from app.services.image_sanitize import sanitize_image_sandboxed_async
from tests.account_acceptance import valid_acceptance

# --------------------------------------------------------------------------------------
# Tier 1 — the pure grammar
# --------------------------------------------------------------------------------------


def test_splits_a_sentence_into_food_fragments():
    fragments = split_food_description("2 eggs, wholemeal toast and a black coffee")
    assert [f.name for f in fragments] == ["eggs", "wholemeal toast", "black coffee"]
    assert [f.quantity for f in fragments] == [2.0, None, 1.0]


def test_reads_digits_word_numbers_and_fractions():
    assert split_food_description("2 apples")[0].quantity == 2.0
    assert split_food_description("two apples")[0].quantity == 2.0
    assert split_food_description("1/2 avocado")[0].quantity == 0.5
    assert split_food_description("half an avocado")[0].quantity == 0.5
    assert split_food_description("2.5 bowls of rice")[0].quantity == 2.5


def test_recognises_metric_and_imperial_units():
    """Imperial input is accepted regardless of the family's display units."""
    grams = split_food_description("200g chicken breast")[0]
    assert (grams.quantity, grams.unit, grams.name) == (200.0, "g", "chicken breast")
    ounces = split_food_description("8 oz of chicken")[0]
    assert (ounces.quantity, ounces.unit, ounces.name) == (8.0, "oz", "chicken")
    millilitres = split_food_description("500 ml of milk")[0]
    assert (millilitres.quantity, millilitres.unit, millilitres.name) == (500.0, "ml", "milk")


def test_household_portions_are_units_not_part_of_the_name():
    fragment = split_food_description("a slice of toast")[0]
    assert (fragment.quantity, fragment.unit, fragment.name) == (1.0, "slice", "toast")


def test_a_leading_adjective_is_not_mistaken_for_a_unit():
    fragment = split_food_description("2 boiled eggs")[0]
    assert (fragment.quantity, fragment.unit, fragment.name) == (2.0, None, "boiled eggs")


def test_strips_conversational_lead_ins():
    assert split_food_description("I had 2 eggs")[0].name == "eggs"
    assert split_food_description("for lunch: a salad")[0].name.endswith("salad")


def test_empty_and_whitespace_input_yield_no_fragments():
    assert split_food_description("") == []
    assert split_food_description("   \n  ") == []


def test_scale_nutrients_rounds_to_two_places_like_the_web_twin():
    scaled = scale_nutrients({"calories": 78.333, "protein_g": 6.1}, 3)
    assert scaled["calories"] == 235.0
    assert scaled["protein_g"] == 18.3
    # Every tracked nutrient is present, defaulted to 0 — a plain sum can total a day.
    assert scaled["vitamin_c_mg"] == 0.0


def test_confidence_ladder_is_ordered():
    assert CONFIDENCE_EXACT > CONFIDENCE_FUZZY


# --------------------------------------------------------------------------------------
# Tier 1 — resolution against the catalog
# --------------------------------------------------------------------------------------


async def _seed_catalog(db_session, family_id, **fields):
    from app.services.nutrition import create_catalog_item

    item = await create_catalog_item(db_session, family_id, fields)
    await db_session.commit()
    return item


@pytest.mark.asyncio
async def test_resolves_a_catalog_food_and_scales_it(db_session):
    import uuid

    from app.models.family import Family, FamilyMember
    from app.services.food_estimate import resolve_fragments

    family = Family(name="Unit")
    db_session.add(family)
    await db_session.flush()
    member = FamilyMember(family_id=family.id, display_name="A")
    db_session.add(member)
    await db_session.flush()

    await _seed_catalog(
        db_session,
        family.id,
        name="Egg",
        serving_qty=1.0,
        serving_unit="egg",
        calories=78.0,
        protein_g=6.0,
    )

    items = await resolve_fragments(
        db_session, family.id, member.id, split_food_description("2 egg")
    )
    assert len(items) == 1
    assert items[0].name == "Egg"
    assert items[0].nutrients is not None
    assert items[0].nutrients["calories"] == 156.0
    assert items[0].source is FoodEntrySource.text_estimate
    assert items[0].matched_catalog_id is not None
    assert isinstance(items[0].matched_catalog_id, uuid.UUID)


@pytest.mark.asyncio
async def test_an_unresolvable_fragment_is_surfaced_not_dropped(db_session):
    from app.models.family import Family, FamilyMember
    from app.services.food_estimate import resolve_fragments

    family = Family(name="Unit")
    db_session.add(family)
    await db_session.flush()
    member = FamilyMember(family_id=family.id, display_name="A")
    db_session.add(member)
    await db_session.flush()

    items = await resolve_fragments(
        db_session, family.id, member.id, split_food_description("a dollop of pesto")
    )
    assert len(items) == 1
    assert items[0].nutrients is None
    assert items[0].confidence is None
    # The user needs to see what we heard in order to correct it.
    assert "pesto" in items[0].raw_text


@pytest.mark.asyncio
async def test_fragments_past_the_cap_are_returned_unresolved(db_session):
    from app.models.family import Family, FamilyMember
    from app.services.food_estimate import resolve_fragments

    family = Family(name="Unit")
    db_session.add(family)
    await db_session.flush()
    member = FamilyMember(family_id=family.id, display_name="A")
    db_session.add(member)
    await db_session.flush()

    fragments = split_food_description(", ".join(f"food{i}" for i in range(MAX_FRAGMENTS + 5)))
    items = await resolve_fragments(db_session, family.id, member.id, fragments)
    assert len(items) == len(fragments)  # nothing silently dropped
    assert all(i.nutrients is None for i in items[MAX_FRAGMENTS:])


# --------------------------------------------------------------------------------------
# The sandboxed image sanitiser
# --------------------------------------------------------------------------------------


def _jpeg_with_gps(width: int = 2400, height: int = 1600) -> bytes:
    """A JPEG carrying GPS EXIF — what a phone actually uploads."""
    from PIL import Image

    image = Image.new("RGB", (width, height), (120, 90, 60))
    exif = image.getexif()
    exif[0x8825] = {  # GPSInfo IFD
        1: "N",
        2: (51.0, 30.0, 0.0),
        3: "W",
        4: (0.0, 7.0, 0.0),
    }
    exif[0x010F] = "TestPhone"  # Make
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


async def test_sanitiser_strips_exif_and_downscales(configured_parser_client):
    from PIL import Image

    original = _jpeg_with_gps()
    assert Image.open(io.BytesIO(original)).getexif(), "fixture must actually carry EXIF"

    result = await sanitize_image_sandboxed_async(original, max_px=1024, family_id=UUID(int=26))
    assert result is not None, "a valid JPEG must sanitise"

    out = Image.open(io.BytesIO(result.jpeg))
    assert out.format == "JPEG"
    assert max(out.width, out.height) <= 1024
    # The GPS tag, and EXIF as a whole, must not survive into what we store or send.
    assert not dict(out.getexif()), "EXIF (incl. GPS) survived sanitising"
    assert result.width == out.width and result.height == out.height


@pytest.mark.security_foundation
async def test_sanitiser_refuses_a_pixel_bomb(configured_parser_client):
    """A small file that declares enormous dimensions is rejected before any decode."""
    import struct
    import zlib

    from tests.file_safety_helpers import CORPUS

    source = bytearray((CORPUS / "control.png").read_bytes())
    source[16:24] = struct.pack(">II", 30_000, 30_000)
    source[29:33] = struct.pack(">I", zlib.crc32(source[12:29]))
    assert await sanitize_image_sandboxed_async(bytes(source), family_id=UUID(int=26)) is None


async def test_sanitiser_refuses_undecodable_bytes(configured_parser_client):
    assert (
        await sanitize_image_sandboxed_async(
            b"not an image at all", max_px=1024, family_id=UUID(int=26)
        )
        is None
    )


async def test_sanitiser_fails_closed_when_the_sandbox_cannot_run(refusing_parser_client):
    assert (
        await sanitize_image_sandboxed_async(_jpeg_with_gps(64, 64), family_id=UUID(int=26)) is None
    )


async def test_sanitiser_fails_closed_on_timeout(configured_parser_client, monkeypatch):
    import asyncio

    from tests.parser_runner_helpers import LocalContractRuntime

    async def stall(*args, **kwargs):
        await asyncio.sleep(1)
        yield b""

    monkeypatch.setattr(LocalContractRuntime, "execute", stall)
    assert (
        await sanitize_image_sandboxed_async(
            _jpeg_with_gps(64, 64), family_id=UUID(int=26), timeout=0.01
        )
        is None
    )


# --------------------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------------------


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


async def _upload_photo(client, token, unit_id, member_id, *, day="2026-08-24", meal="lunch"):
    return await client.post(
        f"/families/{unit_id}/meal-photos",
        headers=_auth(token),
        data={"member_id": member_id, "logged_on": day, "meal": meal},
        files={"file": ("meal.jpg", _jpeg_with_gps(400, 300), "image/jpeg")},
    )


@pytest.mark.asyncio
async def test_upload_then_fetch_a_meal_photo(client):
    token, unit_id, self_id = await _ctx(client, "meal-photo@example.com")
    created = await _upload_photo(client, token, unit_id, self_id)
    assert created.status_code == 201, created.text
    photo = created.json()
    # The stored size is the SANITISED size, and the type is server-controlled.
    assert photo["content_type"] == "image/jpeg"
    assert photo["size_bytes"] > 0

    got = await client.get(f"/families/{unit_id}/meal-photos/{photo['id']}", headers=_auth(token))
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("image/jpeg")
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["cache-control"] == "no-store"

    # A matching ETag returns no body after validating the current sanitized bytes.
    again = await client.get(
        f"/families/{unit_id}/meal-photos/{photo['id']}",
        headers={**_auth(token), "if-none-match": got.headers["etag"]},
    )
    assert again.status_code == 304
    assert not again.content
    assert again.headers["cache-control"] == "no-store"
    assert "sandbox" in again.headers["content-security-policy"]


@pytest.mark.asyncio
async def test_unknown_meal_photo_404s_rather_than_500(client):
    """The demo READ sweep calls every family-scoped GET with a random uuid."""
    import uuid as _uuid

    token, unit_id, _ = await _ctx(client, "meal-404@example.com")
    resp = await client.get(
        f"/families/{unit_id}/meal-photos/{_uuid.uuid4()}", headers=_auth(token)
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_rejects_a_non_image_content_type(client):
    token, unit_id, self_id = await _ctx(client, "meal-type@example.com")
    resp = await client.post(
        f"/families/{unit_id}/meal-photos",
        headers=_auth(token),
        data={"member_id": self_id, "logged_on": "2026-08-24", "meal": "lunch"},
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert resp.status_code == 415


@pytest.mark.asyncio
async def test_malware_is_scanned_on_the_original_bytes(client):
    """Regression for the scan-BEFORE-transform ordering.

    If the sanitiser ran first, the PIL re-encode would destroy the marker and the scanner
    would see only clean JPEG — the test would pass while proving nothing. Meal photos get
    the warm-only scan, so the fake answers scan_if_warm.
    """
    from app.main import app as fastapi_app
    from app.services.malware import MalwareFound, get_scanner

    class _Scanner:
        async def scan_if_warm(self, data: bytes, filename: str) -> bool:
            if b"EICAR" in data:
                raise MalwareFound(filename=filename, signature="EICAR-Test")
            return True

    token, unit_id, self_id = await _ctx(client, "meal-av@example.com")
    fastapi_app.dependency_overrides[get_scanner] = lambda: _Scanner()
    try:
        # A real JPEG with the marker appended — exactly the polyglot shape a re-encode
        # would launder away.
        payload = _jpeg_with_gps(64, 64) + b"EICAR"
        resp = await client.post(
            f"/families/{unit_id}/meal-photos",
            headers=_auth(token),
            data={"member_id": self_id, "logged_on": "2026-08-24", "meal": "lunch"},
            files={"file": ("meal.jpg", payload, "image/jpeg")},
        )
    finally:
        fastapi_app.dependency_overrides.pop(get_scanner, None)
    assert resp.status_code == 422
    assert "malware_detected" in resp.text


@pytest.mark.asyncio
async def test_undecodable_upload_is_refused_and_stores_nothing(client, db_session):
    token, unit_id, self_id = await _ctx(client, "meal-bad@example.com")
    resp = await client.post(
        f"/families/{unit_id}/meal-photos",
        headers=_auth(token),
        data={"member_id": self_id, "logged_on": "2026-08-24", "meal": "lunch"},
        files={"file": ("meal.jpg", b"definitely not a jpeg", "image/jpeg")},
    )
    assert resp.status_code == 422
    assert "image_unreadable" in resp.text


@pytest.mark.asyncio
async def test_a_foreign_meal_photo_id_is_refused(client):
    """Cross-tenant IDOR: family A's photo referenced under family B's path."""
    a_token, a_unit, a_self = await _ctx(client, "meal-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "meal-b@example.com")
    created = await _upload_photo(client, a_token, a_unit, a_self)
    assert created.status_code == 201
    foreign = created.json()["id"]

    # Positive control: B's own batch write works, so a 422 cannot masquerade as a pass.
    body = {
        "member_id": b_self,
        "logged_on": "2026-08-24",
        "meal": "lunch",
        "entries": [{"name": "Toast", "nutrients": {"calories": 100}}],
    }
    ok = await client.post(
        f"/families/{b_unit}/food-entries/batch", headers=_auth(b_token), json=body
    )
    assert 200 <= ok.status_code < 300, ok.text

    bad = await client.post(
        f"/families/{b_unit}/food-entries/batch",
        headers=_auth(b_token),
        json={**body, "meal_photo_id": foreign},
    )
    assert bad.status_code == 404, f"accepted a cross-tenant meal_photo_id — IDOR: {bad.text}"


@pytest.mark.asyncio
async def test_a_photo_belonging_to_another_member_is_refused(client):
    """Same family, wrong member. Family-scoping alone would let A's row cite B's plate,
    which then leaks through the per-member archive slice and is stripped by B's move-out."""
    token, unit_id, self_id = await _ctx(client, "meal-member@example.com")
    other = (
        await client.post(
            f"/families/{unit_id}/members",
            headers=_auth(token),
            json={"display_name": "Other", "relation": "child"},
        )
    ).json()["id"]

    created = await _upload_photo(client, token, unit_id, other)
    assert created.status_code == 201
    photo_id = created.json()["id"]

    bad = await client.post(
        f"/families/{unit_id}/food-entries/batch",
        headers=_auth(token),
        json={
            "member_id": self_id,  # a different member than the photo's
            "logged_on": "2026-08-24",
            "meal": "lunch",
            "meal_photo_id": photo_id,
            "entries": [{"name": "Toast", "nutrients": {"calories": 100}}],
        },
    )
    assert bad.status_code == 404, bad.text


@pytest.mark.asyncio
async def test_batch_confirm_stores_provenance_per_row(client):
    token, unit_id, self_id = await _ctx(client, "meal-batch@example.com")
    created = await _upload_photo(client, token, unit_id, self_id)
    photo_id = created.json()["id"]

    resp = await client.post(
        f"/families/{unit_id}/food-entries/batch",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": "2026-08-24",
            "meal": "lunch",
            "meal_photo_id": photo_id,
            "entries": [
                {
                    "name": "Egg",
                    "nutrients": {"calories": 78},
                    "source": "photo_estimate",
                    "confidence": 0.9,
                },
                {"name": "Toast", "nutrients": {"calories": 100}, "source": "manual"},
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    rows = resp.json()
    assert [r["source"] for r in rows] == ["photo_estimate", "manual"]
    assert rows[0]["confidence"] == 0.9
    assert rows[1]["confidence"] is None
    assert all(r["meal_photo_id"] == photo_id for r in rows)


@pytest.mark.asyncio
async def test_changing_the_meal_after_the_photo_still_saves(client):
    """The day/meal selector sits OUTSIDE the estimate card on every client, so it can change
    between uploading the plate and confirming the rows. Refusing that dead-ended the user:
    the only way out was "Back", which throws the estimate away. An unconfirmed photo has no
    meaning of its own, so it follows the rows it exists to back."""
    token, unit_id, self_id = await _ctx(client, "meal-switch@example.com")
    photo_id = (
        await _upload_photo(client, token, unit_id, self_id, day="2026-08-24", meal="lunch")
    ).json()["id"]

    resp = await client.post(
        f"/families/{unit_id}/food-entries/batch",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": "2026-08-25",  # ... and the day too
            "meal": "dinner",
            "meal_photo_id": photo_id,
            "entries": [
                {"name": "Rice", "nutrients": {"calories": 200}, "source": "photo_estimate"}
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()[0]["meal_photo_id"] == photo_id
    # The photo followed its rows rather than staying on the abandoned slot.
    photos = await client.get(f"/families/{unit_id}/meal-photos/{photo_id}", headers=_auth(token))
    assert photos.status_code == 200


@pytest.mark.asyncio
async def test_a_photo_that_already_backs_entries_cannot_move_day(client):
    """The other half of the rule: re-pointing a CONFIRMED plate would move one photo onto a
    second day, so the day/meal guard still holds there."""
    token, unit_id, self_id = await _ctx(client, "meal-reuse@example.com")
    photo_id = (
        await _upload_photo(client, token, unit_id, self_id, day="2026-08-24", meal="lunch")
    ).json()["id"]
    first = await client.post(
        f"/families/{unit_id}/food-entries/batch",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": "2026-08-24",
            "meal": "lunch",
            "meal_photo_id": photo_id,
            "entries": [{"name": "Egg", "nutrients": {"calories": 78}}],
        },
    )
    assert first.status_code == 201, first.text

    second = await client.post(
        f"/families/{unit_id}/food-entries/batch",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": "2026-08-25",
            "meal": "dinner",
            "meal_photo_id": photo_id,
            "entries": [{"name": "Rice", "nutrients": {"calories": 200}}],
        },
    )
    assert second.status_code == 422, second.text
    assert "different day or meal" in second.text


@pytest.mark.asyncio
async def test_batch_replay_does_not_relocate_either_photo_or_charge_storage(client, monkeypatch):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.api import nutrition
    from app.models.nutrition import MealPhoto
    from app.services.quota import _storage_used
    from tests.test_idempotency import _idem
    from tests.test_nutrition import _batch

    token, family, member = await _ctx(client, "w2b-photo-replay@example.com")
    photos = []
    for _ in range(2):
        uploaded = await _upload_photo(
            client, token, family, member, day="2026-10-15", meal="breakfast"
        )
        assert uploaded.status_code == 201, uploaded.text
        photos.append(uploaded.json()["id"])
    calls = []

    async def publish(redis, family_id, topic):
        calls.append(topic)

    monkeypatch.setattr(nutrition, "publish_change", publish)
    async with db.SessionLocal() as session:
        storage = await _storage_used(session, uuid.UUID(family))
    url, headers = f"/families/{family}/food-entries/batch", _idem(token, "w2b-batch-photo")
    body = {**_batch(member), "meal_photo_id": photos[0]}
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    for photo in photos:
        replay = await client.post(
            url,
            headers=headers,
            json={**body, "meal_photo_id": photo, "logged_on": "2026-10-17", "meal": "dinner"},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json() == {"id": member, "idempotent_replay": True}
    async with db.SessionLocal() as session:
        saved = (
            await session.scalars(select(MealPhoto).where(MealPhoto.family_id == uuid.UUID(family)))
        ).all()
        positions = {str(p.id): (p.logged_on.isoformat(), p.meal.value) for p in saved}
        assert positions == {
            photos[0]: ("2026-10-16", "lunch"),
            photos[1]: ("2026-10-15", "breakfast"),
        }
        assert await _storage_used(session, uuid.UUID(family)) == storage
    assert calls == ["nutrition"]


@pytest.mark.asyncio
async def test_abandoned_photos_are_swept_but_confirmed_ones_are_kept(client):
    """A closed tab never sends the cancel DELETE, so without the sweep an unconfirmed plate
    holds storage quota forever (`_storage_used` meters every MealPhoto row)."""
    import datetime

    from sqlalchemy import select

    import app.db as _appdb
    from app.models.nutrition import MealPhoto
    from app.services.meal_photo import prune_orphan_meal_photos

    token, unit_id, self_id = await _ctx(client, "meal-sweep@example.com")
    abandoned = (await _upload_photo(client, token, unit_id, self_id)).json()["id"]
    confirmed = (await _upload_photo(client, token, unit_id, self_id)).json()["id"]
    saved = await client.post(
        f"/families/{unit_id}/food-entries/batch",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": "2026-08-24",
            "meal": "lunch",
            "meal_photo_id": confirmed,
            "entries": [{"name": "Egg", "nutrients": {"calories": 78}}],
        },
    )
    assert saved.status_code == 201, saved.text

    async with _appdb.SessionLocal() as session:
        # Both are younger than the grace window, so a sweep now must reclaim nothing.
        assert await prune_orphan_meal_photos(session) == 0

        # Age them past it.
        old = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=48)
        for row in (await session.execute(select(MealPhoto))).scalars():
            row.created_at = old
        await session.flush()

        assert await prune_orphan_meal_photos(session) == 1
        await session.commit()

    left = await client.get(f"/families/{unit_id}/meal-photos/{confirmed}", headers=_auth(token))
    assert left.status_code == 200, "the sweep took a plate a diary row still points at"
    gone = await client.get(f"/families/{unit_id}/meal-photos/{abandoned}", headers=_auth(token))
    assert gone.status_code == 404


def test_the_orphan_sweep_is_actually_scheduled():
    """It is only a sweep if something runs it — the helper shipped unwired, and the cancel
    path's docstring promised a cron that did not exist."""
    from app.worker.main import WorkerSettings

    names = {getattr(job.coroutine, "__name__", "") for job in WorkerSettings.cron_jobs}
    assert "prune_orphan_meal_photos_job" in names


@pytest.mark.asyncio
async def test_confidence_is_refused_on_a_non_estimate(client):
    token, unit_id, self_id = await _ctx(client, "meal-conf@example.com")
    resp = await client.post(
        f"/families/{unit_id}/food-entries",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": "2026-08-24",
            "meal": "lunch",
            "name": "Toast",
            "nutrients": {"calories": 100},
            "source": "manual",
            "confidence": 0.9,
        },
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_deleting_the_last_entry_reclaims_its_photo(client):
    """The FK is SET NULL, so nothing else reclaims a photo whose last row is gone."""
    token, unit_id, self_id = await _ctx(client, "meal-reclaim@example.com")
    photo_id = (await _upload_photo(client, token, unit_id, self_id)).json()["id"]
    rows = (
        await client.post(
            f"/families/{unit_id}/food-entries/batch",
            headers=_auth(token),
            json={
                "member_id": self_id,
                "logged_on": "2026-08-24",
                "meal": "lunch",
                "meal_photo_id": photo_id,
                "entries": [{"name": "Egg", "nutrients": {"calories": 78}}],
            },
        )
    ).json()

    assert (
        await client.get(f"/families/{unit_id}/meal-photos/{photo_id}", headers=_auth(token))
    ).status_code == 200

    gone = await client.delete(
        f"/families/{unit_id}/food-entries/{rows[0]['id']}", headers=_auth(token)
    )
    assert gone.status_code == 204
    assert (
        await client.get(f"/families/{unit_id}/meal-photos/{photo_id}", headers=_auth(token))
    ).status_code == 404


@pytest.mark.asyncio
async def test_text_estimate_needs_no_ai_and_makes_no_outbound_call(client, monkeypatch):
    """Tier 1 is the default experience: no model, no configuration, no network."""
    import httpx as _httpx

    token, unit_id, self_id = await _ctx(client, "meal-text@example.com")

    def _forbidden(*args, **kwargs):
        raise AssertionError("the offline parser must not make an outbound call")

    monkeypatch.setattr(_httpx, "AsyncClient", _forbidden)
    resp = await client.post(
        f"/families/{unit_id}/food-estimate",
        headers=_auth(token),
        json={"member_id": self_id, "description": "2 eggs and toast"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [i["raw_text"] for i in body["items"]] == ["2 eggs", "toast"]
    assert all(i["source"] == "text_estimate" for i in body["items"])
    # The offline parser is not an AI model and must not claim to be.
    assert body["ai_disclosure"] == ""


class _FakeResponse:
    """Just enough of httpx.Response for the two sidecar calls below."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def _fake_httpx(payload: dict, counter: dict) -> object:
    """An httpx.AsyncClient replacement whose get/post return ``payload`` and count calls."""

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def _call(self, *args, **kwargs):
            counter["n"] += 1
            return _FakeResponse(payload)

        get = _call
        post = _call

    return lambda *a, **k: _Client()


@pytest.mark.asyncio
async def test_a_chatty_vision_model_cannot_inflate_the_proposal(monkeypatch):
    """The sidecar response is machine output, not user input. `resolve_fragments` bounds the
    CATALOG QUERIES at MAX_FRAGMENTS but still emits one item per raw item, and neither the
    sidecar nor the schema capped the list — so a photo of a menu answered with hundreds of
    "foods" made the proposal payload unbounded. The cap equals the batch-save cap, so nothing
    the user could actually confirm is cut."""

    from app.services.food_estimate import MAX_VISION_ITEMS, vision_items

    calls: dict[str, int] = {"n": 0}
    payload = {"items": [{"name": f"food {i}", "quantity": 1} for i in range(500)]}
    fake = _fake_httpx(payload, calls)

    async def _client(_timeout):
        return fake()

    monkeypatch.setattr("app.services.food_estimate.ai_service_client", _client)
    monkeypatch.setattr(
        "app.services.food_estimate.get_settings",
        lambda: type("S", (), {"ai_service_url": "http://ai.invalid", "ai_vision_timeout": 5})(),
    )

    items = await vision_items(b"jpeg", base_url="http://provider.invalid/v1", note=None)
    assert len(items) == MAX_VISION_ITEMS
    assert MAX_VISION_ITEMS == 50, "keep this equal to FoodEntryBatch.entries' own cap"


@pytest.mark.asyncio
async def test_the_vision_call_has_its_own_budget_not_the_chat_one(monkeypatch):
    """A CPU-hosted vision model took 36-44s per photo (qwen2.5vl:3b via Ollama), so the 30s
    chat-sized `ai_request_timeout` timed every estimate out into a 503 ("Photo estimation
    isn't available here"). The photo tier gets its own budget, at least the sidecar's own
    120s cap on its call to the provider (ai/main.py food_estimate)."""

    from app.config import Settings
    from app.services.food_estimate import vision_items

    seen: dict[str, object] = {}
    fake = _fake_httpx({"items": []}, {"n": 0})

    async def _client(timeout):
        seen["timeout"] = timeout
        return fake()

    monkeypatch.setattr("app.services.food_estimate.ai_service_client", _client)
    monkeypatch.setattr(
        "app.services.food_estimate.get_settings",
        lambda: type(
            "S",
            (),
            {
                "ai_service_url": "http://ai.invalid",
                "ai_request_timeout": 5,
                "ai_vision_timeout": 99,
            },
        )(),
    )

    await vision_items(b"jpeg", base_url="http://provider.invalid/v1", note=None)
    assert seen["timeout"] == 99
    assert Settings.model_fields["ai_vision_timeout"].default >= 120


@pytest.mark.asyncio
async def test_the_egress_verdict_expires(monkeypatch):
    """The cache is keyed on the URL, so an operator changing the provider changes the KEY
    rather than invalidating this — and reset_egress_cache only clears the one worker that
    served the admin write. What is left is a host whose DNS moves private -> public under an
    UNCHANGED url, after which a stale "internal" verdict lets a photo egress with the
    external-AI check and the consent gate both skipped. A TTL bounds that window."""
    from app.api import nutrition_estimate as ne
    from app.services import ai_egress

    resolutions: dict[str, int] = {"n": 0}

    def _resolve(base_url: str) -> ai_egress.EgressVerdict:
        resolutions["n"] += 1
        return ai_egress.EgressVerdict(external=False, addresses=("10.0.0.2",))  # "internal"

    monkeypatch.setattr(ai_egress, "_classify", _resolve)
    monkeypatch.setattr(
        ne, "get_ai_chat_config", _async_returning({"base_url": "http://provider.invalid/v1"})
    )
    ai_egress.reset_egress_cache()

    assert (await ne._photo_egress(None)).external is False
    assert (await ne._photo_egress(None)).external is False
    assert resolutions["n"] == 1, "resolved twice inside the TTL"

    # Once the entry ages out, the verdict is re-resolved rather than trusted forever — and
    # the same URL can now answer differently.
    monkeypatch.setattr(ai_egress, "_EGRESS_TTL_SECONDS", -1.0)
    ai_egress.reset_egress_cache()
    await ne._photo_egress(None)
    await ne._photo_egress(None)
    assert resolutions["n"] == 3, "an expired verdict was reused"
    ai_egress.reset_egress_cache()


@pytest.mark.asyncio
async def test_the_sidecar_health_probe_is_not_repeated_per_request(monkeypatch):
    """/food-estimate/status is fetched at PAGE level and both consent handlers reuse its body,
    so every one of them paid a 5s network round trip to the sidecar."""
    from app.api import nutrition_estimate as ne

    calls: dict[str, int] = {"n": 0}
    fake = _fake_httpx({"vision": True, "chat_provider": "openai"}, calls)

    async def client(timeout):
        return fake()

    monkeypatch.setattr(ne, "ai_service_client", client)
    monkeypatch.setattr(
        ne, "get_settings", lambda: type("S", (), {"ai_service_url": "http://ai.invalid"})()
    )
    ne._VISION_CACHE.clear()

    assert await ne._vision_available(None) == (True, "openai")
    assert await ne._vision_available(None) == (True, "openai")
    assert calls["n"] == 1, "the health probe ran again inside its TTL"
    ne._VISION_CACHE.clear()


@pytest.mark.parametrize(
    ("base_url", "external", "external_enabled"),
    [
        (None, False, False),  # no explicit provider URL saved in the admin AI settings
        ("http://provider.invalid/v1", True, False),  # external provider, external AI off
    ],
)
@pytest.mark.asyncio
async def test_status_never_offers_a_photo_the_estimate_would_refuse(
    client, monkeypatch, base_url, external, external_enabled
):
    """The probe exists so a client hides the camera instead of offering it and failing after
    an upload. It used to answer from the sidecar's /health alone, so a stack whose sidecar had
    a vision model but whose admin AI settings had no base_url said photo=true while every
    POST /food-estimate 503'd ("Photo estimation isn't available here") after the upload."""
    from app.api import nutrition_estimate as ne

    async def _egress(_session):
        return ne._Egress(base_url=base_url, external=external)

    monkeypatch.setattr(ne, "_photo_egress", _egress)
    monkeypatch.setattr(ne, "_vision_available", _async_returning((True, "openai")))
    monkeypatch.setattr(
        ne, "get_settings", lambda: type("S", (), {"ai_external_enabled": external_enabled})()
    )
    import uuid

    from app import db
    from app.deps import CurrentUser
    from app.models.user import User

    token, family_id, _ = await _ctx(client, "status-policy@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        from app.security.principal import Principal

        current = CurrentUser(
            user=await session.get(User, user_id), principal=Principal.user(str(user_id))
        )
        status = await ne._status_payload(session, current, family_id=uuid.UUID(family_id))
    assert status.photo is False
    assert status.consent_required is False


def _async_returning(value):
    async def _fn(*args, **kwargs):
        return value

    return _fn


@pytest.mark.asyncio
async def test_estimate_requires_exactly_one_input(client):
    token, unit_id, self_id = await _ctx(client, "meal-oneof@example.com")
    neither = await client.post(
        f"/families/{unit_id}/food-estimate",
        headers=_auth(token),
        json={"member_id": self_id},
    )
    assert neither.status_code == 422


# --------------------------------------------------------------------------------------
# Honesty at egress — the marker must not stop at the patient's own screen
# --------------------------------------------------------------------------------------


def _recent_day() -> str:
    """A day inside the report's 30-day window. A fixed date aged out of the window, after
    which the disclosure test failed and the no-disclosure test passed on an empty report."""
    import datetime

    return (datetime.datetime.now(datetime.UTC).date() - datetime.timedelta(days=1)).isoformat()


@pytest.mark.asyncio
async def test_the_physician_report_marks_estimated_rows(client):
    """A clinician reading AI-estimated calories as logged data is the framing risk this
    whole feature exists to avoid — so the marker, the per-day share and the Art. 50
    disclosure all have to reach the REPORT, not just the diary screen."""
    token, unit_id, self_id = await _ctx(client, "meal-report@example.com")
    day = _recent_day()
    for name, source, confidence in [
        ("Chicken salad", "photo_estimate", 0.6),
        ("Black coffee", "manual", None),
    ]:
        body = {
            "member_id": self_id,
            "logged_on": day,
            "meal": "lunch",
            "name": name,
            "nutrients": {"calories": 300 if source == "photo_estimate" else 100},
            "source": source,
        }
        if confidence is not None:
            body["confidence"] = confidence
        resp = await client.post(
            f"/families/{unit_id}/food-entries", headers=_auth(token), json=body
        )
        assert resp.status_code == 201, resp.text

    report = await client.get(
        f"/families/{unit_id}/members/{self_id}/report?sections=nutrition&window_days=30",
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    body = report.json()

    # The disclosure sentence names AI involvement for whoever reads the handout.
    assert body["nutrition_note"], "an estimated row must trigger the report's disclosure"
    assert "estimated" in body["nutrition_note"].lower()

    [rday] = [d for d in body["nutrition"] if d["day"] == day]
    marked = {e["name"]: e["estimated"] for e in rday["entries"]}
    assert marked == {"Chicken salad": True, "Black coffee": False}
    assert {e["name"]: e["source"] for e in rday["entries"]}["Chicken salad"] == "photo_estimate"
    # Weighted by calories, not by row count: 300 of 400 kcal.
    assert rday["estimated_share"] == pytest.approx(0.75, abs=1e-3)


@pytest.mark.asyncio
async def test_a_fully_logged_report_carries_no_disclosure(client):
    """The disclosure is conditional: claiming a model was involved when none was would be
    its own inaccuracy."""
    token, unit_id, self_id = await _ctx(client, "meal-report2@example.com")
    day = _recent_day()
    resp = await client.post(
        f"/families/{unit_id}/food-entries",
        headers=_auth(token),
        json={
            "member_id": self_id,
            "logged_on": day,
            "meal": "lunch",
            "name": "Black coffee",
            "nutrients": {"calories": 5},
            "source": "catalog",
        },
    )
    assert resp.status_code == 201
    body = (
        await client.get(
            f"/families/{unit_id}/members/{self_id}/report?sections=nutrition&window_days=30",
            headers=_auth(token),
        )
    ).json()
    assert body["nutrition_note"] == ""
    # Not vacuous: the logged day is in the report.
    assert any(d["day"] == day for d in body["nutrition"])
    assert all(not e["estimated"] for d in body["nutrition"] for e in d["entries"])
    assert all(d["estimated_share"] == 0 for d in body["nutrition"])


def test_rag_grounding_flags_an_estimated_day():
    """The assistant grounds answers in daily totals; an unmarked total gets quoted back as
    if it were measured."""
    import datetime as _dt
    import json as _json
    import uuid
    from unittest.mock import Mock

    from app.models.nutrition import FoodEntry, FoodEntrySource, Meal
    from app.rag.structured import _nutrition_lines

    def entry(source: FoodEntrySource) -> FoodEntry:
        e = FoodEntry(
            family_id=None,
            member_id=None,
            logged_on=_dt.date(2026, 8, 24),
            meal=Meal.lunch,
            position=0,
            source=source,
            payload_ciphertext=b"x",
        )
        e.id = uuid.uuid4()
        return e

    rows = [entry(FoodEntrySource.photo_estimate), entry(FoodEntrySource.manual)]
    cipher = Mock()
    cipher.decrypt_str.side_effect = [
        _json.dumps({"nutrients": {"calories": 300, "protein_g": 0, "carbs_g": 0, "fat_g": 0}}),
        _json.dumps({"nutrients": {"calories": 100, "protein_g": 0, "carbs_g": 0, "fat_g": 0}}),
    ]
    text = "; ".join(_nutrition_lines(cipher, rows))
    assert "estimated" in text
    assert "~75% estimated" in text


@pytest.mark.asyncio
async def test_external_photo_estimation_needs_the_uploaders_consent(client, monkeypatch):
    """SECURITY.md: external meal-photo estimation is gated by the UPLOADER's consent, so one
    member cannot send another member's photographs to a third party."""
    import datetime
    import uuid

    from app import db
    from app.api import nutrition_estimate as ne
    from app.config import get_settings
    from app.models.family import Role
    from app.models.nutrition import MealPhoto
    from app.models.user import User
    from app.services import food_estimate
    from tests.hub_helpers import add_login

    real = get_settings()
    monkeypatch.setattr(
        ne,
        "get_settings",
        lambda: type(
            "S", (), {"ai_service_url": "http://ai.invalid", "ai_external_enabled": True}
        )(),
    )

    async def _external(_session):
        return ne._Egress(base_url="https://vision.provider.invalid/v1", external=True)

    monkeypatch.setattr(ne, "_photo_egress", _external)
    sent: list[bytes] = []

    async def _vision(image, *, base_url, note, pinned=()):
        sent.append(image)
        return [{"name": "apple", "quantity": 1, "unit": "piece"}]

    monkeypatch.setattr(food_estimate, "vision_items", _vision)
    assert real.ai_external_enabled is False  # the patched copy is local to this module

    alice, fid, person = await _ctx(client, "g03-alice@example.com")
    bob = await add_login(client, uuid.UUID(fid), "g03-bob@example.com", Role.member)
    photo = (await _upload_photo(client, bob, fid, person)).json()["id"]

    async def consent(token, granted):
        uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        async with db.SessionLocal() as s:
            (await s.get(User, uid)).ai_photo_consent_at = (
                datetime.datetime.now(datetime.UTC) if granted else None
            )
            await s.commit()

    async def estimate(token, photo_id):
        return await client.post(
            f"/families/{fid}/food-estimate",
            headers=_auth(token),
            json={"member_id": person, "meal_photo_id": photo_id},
        )

    await consent(alice, True)
    refused = await estimate(alice, photo)  # Bob never agreed to send his photos
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "ai_photo_uploader_consent_required"
    assert sent == []

    await consent(bob, True)
    allowed = await estimate(alice, photo)
    assert allowed.status_code == 200, allowed.text
    assert len(sent) == 1

    await consent(bob, False)  # a withdrawal holds from then on
    assert (await estimate(alice, photo)).status_code == 409

    # A photo from before uploaders were recorded has no known uploader: never sent out.
    own = (await _upload_photo(client, alice, fid, person)).json()["id"]
    assert (await estimate(alice, own)).status_code == 200
    async with db.SessionLocal() as s:
        (await s.get(MealPhoto, uuid.UUID(own))).uploaded_by_user_id = None
        await s.commit()
    legacy = await estimate(alice, own)
    assert legacy.status_code == 409, legacy.text
    assert legacy.json()["detail"] == "ai_photo_uploader_consent_required"
    assert len(sent) == 2
