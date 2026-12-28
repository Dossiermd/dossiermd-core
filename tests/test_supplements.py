"""Supplements API: structured identity (auto class + FDA UNII coding) carries through
create → out, an explicit class overrides the derived one, and coding survives an edit.
An edit clears an optional field by sending it as null; an omitted field is unchanged."""

from __future__ import annotations

import datetime
import uuid

import pytest

import app.db as _appdb
from app.services.supplement import satisfied_supplement_days
from tests.account_acceptance import valid_acceptance


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["update", "intake"])
async def test_supplement_followup_preserves_unflushed_created_payload(db_session, writer):
    from app.schemas import SupplementCreate
    from app.security.boundary import open_family_cipher
    from app.services.supplement import (
        create_supplement,
        decrypt_payload,
        log_intake,
        update_supplement,
    )
    from tests.crypto_write_cases import (
        DAY,
        PRINCIPAL,
        seed_crypto_family,
        writer_ordering_observer,
    )

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    with writer_ordering_observer(db_session, seed):
        supp = await create_supplement(
            db_session,
            family_id=seed.family_id,
            principal=PRINCIPAL,
            today=DAY,
            req=SupplementCreate(
                member_id=seed.member_id,
                name="Vitamin D",
                brand="Synthetic brand",
                dose=1000,
                dose_unit="IU",
                notes="Original note",
            ),
        )
        # No intermediate commit: voice creates the regimen and intake together.
        if writer == "update":
            await update_supplement(
                db_session, supp=supp, fields={"dose": 2000}, principal=PRINCIPAL, today=DAY
            )
        else:
            await log_intake(
                db_session, supp=supp, taken_on=DAY, source="voice", principal=PRINCIPAL
            )
        await db_session.commit()

    await db_session.refresh(supp)
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="verify supplement payload", for_write=False
    ) as cipher:
        payload = decrypt_payload(cipher, supp)
    assert payload["name"] == "Vitamin D"
    assert payload["brand"] == "Synthetic brand"
    assert payload["dose"] == (2000 if writer == "update" else 1000)
    assert payload["dose_unit"] == "IU"
    assert payload["notes"] == "Original note"


@pytest.mark.asyncio
async def test_supplement_list_reuses_read_only_cipher(db_session):
    from app.schemas import SupplementCreate
    from app.security.boundary import open_family_cipher
    from app.services.supplement import create_supplement, list_supplements
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family

    seed = await seed_crypto_family(db_session)
    await create_supplement(
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Vitamin D"),
        principal=PRINCIPAL,
        today=DAY,
    )
    await db_session.commit()
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read supplement archive", for_write=False
    ) as cipher:
        rows = await list_supplements(
            db_session,
            seed.family_id,
            seed.member_id,
            include_inactive=False,
            principal=PRINCIPAL,
            today=DAY,
            cipher=cipher,
        )
    assert [row.name for row in rows] == ["Vitamin D"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_supplement_list_locks_before_select_and_refreshes_rotated_cached_row(
    db_session, monkeypatch
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.supplement import Supplement
    from app.schemas import SupplementCreate
    from app.services.supplement import create_supplement, list_supplements
    from tests.crypto_write_cases import DAY, PRINCIPAL, seed_crypto_family
    from tests.key_change_helpers import change_family_keys

    seed = await seed_crypto_family(db_session)
    cached = await create_supplement(
        db_session,
        family_id=seed.family_id,
        req=SupplementCreate(member_id=seed.member_id, name="Vitamin D"),
        principal=PRINCIPAL,
        today=DAY,
    )
    await db_session.commit()
    old_payload = cached.payload_ciphertext
    async with AsyncSession(db_session.bind, expire_on_commit=False) as rotating:
        await change_family_keys(rotating, seed.family_id, PRINCIPAL)
        await rotating.commit()
    execute = db_session.execute
    selected = []

    async def coherent_select(statement, *args, **kwargs):
        if any(
            col.get("entity") is Supplement for col in getattr(statement, "column_descriptions", [])
        ):
            assert seed.family_id in db_session.info.get("family_crypto_locks", {})
            selected.append(True)
        return await execute(statement, *args, **kwargs)

    monkeypatch.setattr(db_session, "execute", coherent_select)
    rows = await list_supplements(db_session, seed.family_id, seed.member_id, False, PRINCIPAL, DAY)
    assert selected == [True]
    assert [row.name for row in rows] == ["Vitamin D"]
    assert cached.payload_ciphertext != old_payload


async def _context(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, me


@pytest.mark.asyncio
async def test_supplement_class_auto_derived_from_name(client):
    """The headline case: adding "Nattokinase" as free text still yields a structured class."""
    token, unit_id, me = await _context(client, "natto@example.com")
    resp = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "name": "Nattokinase", "frequency": "daily"},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert out["supplement_class"] == "enzyme"
    assert out["code_system"] is None  # no UNII supplied → not coded
    assert out["unii_code"] is None


@pytest.mark.asyncio
async def test_supplement_unii_coding_round_trips(client):
    """Picking a coded catalog row carries the UNII: code_system='unii' + the code/display
    survive the encrypted round-trip in the Out."""
    token, unit_id, me = await _context(client, "unii@example.com")
    resp = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": me,
            "name": "Nattokinase",
            "frequency": "daily",
            "unii_code": "H81695M5OP",
            "unii_display": "Nattokinase",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert out["code_system"] == "unii"
    assert out["unii_code"] == "H81695M5OP"
    assert out["unii_display"] == "Nattokinase"
    assert out["supplement_class"] == "enzyme"

    # It survives a re-list (decrypted through the boundary again).
    listed = (await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))).json()
    row = next(s for s in listed if s["id"] == out["id"])
    assert row["unii_code"] == "H81695M5OP"
    assert row["code_system"] == "unii"


@pytest.mark.asyncio
async def test_supplement_class_explicit_override(client):
    """An explicit class wins over the name-derived one, and an edit can change it."""
    token, unit_id, me = await _context(client, "override@example.com")
    resp = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": me,
            "name": "Mystery Blend",  # would derive "other"
            "frequency": "daily",
            "supplement_class": "botanical",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    supp = resp.json()
    assert supp["supplement_class"] == "botanical"

    # Editing the class updates it (Tier-0 field).
    edited = await client.patch(
        f"/families/{unit_id}/supplements/{supp['id']}",
        json={"supplement_class": "enzyme"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["supplement_class"] == "enzyme"


# --- intake day: derived from taken_at (offline replay / widget drain) -----------


async def _daily_supplement(client, email: str):
    token, unit_id, me = await _context(client, email)
    resp = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "name": "Vitamin D", "frequency": "daily"},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return token, unit_id, resp.json()["id"]


async def _log(client, token, unit_id, sid, body):
    resp = await client.post(
        f"/families/{unit_id}/supplements/{sid}/log", json=body, headers=_auth(token)
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_an_intake_replayed_after_midnight_files_under_its_taken_at_day(client):
    """A dose captured offline (or tapped on a widget) yesterday and replayed today sends
    only taken_at. It must file under yesterday, not satisfy today's reminder."""
    token, unit_id, sid = await _daily_supplement(client, "replay@example.com")
    today = datetime.date.today()
    local_tz = datetime.datetime.now().astimezone().tzinfo
    at = datetime.datetime.combine(today - datetime.timedelta(days=1), datetime.time(10, 0))
    at = at.replace(tzinfo=local_tz)
    out = await _log(client, token, unit_id, sid, {"taken_at": at.isoformat()})
    assert out["taken_on"] == at.astimezone().date().isoformat()
    assert out["taken_on"] != today.isoformat()
    async with _appdb.SessionLocal() as session:
        assert await satisfied_supplement_days(session, {(uuid.UUID(sid), today)}) == set()


@pytest.mark.asyncio
async def test_an_explicit_taken_on_still_wins(client):
    token, unit_id, sid = await _daily_supplement(client, "explicit@example.com")
    today = datetime.date.today()
    day = today - datetime.timedelta(days=3)
    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
    out = await _log(
        client, token, unit_id, sid, {"taken_on": day.isoformat(), "taken_at": at.isoformat()}
    )
    assert out["taken_on"] == day.isoformat()


@pytest.mark.asyncio
async def test_a_future_taken_at_is_clamped_to_today(client):
    """A skewed client clock can't file a dose under a day that hasn't happened."""
    token, unit_id, sid = await _daily_supplement(client, "future@example.com")
    at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=3)
    out = await _log(client, token, unit_id, sid, {"taken_at": at.isoformat()})
    assert out["taken_on"] == datetime.date.today().isoformat()


@pytest.mark.asyncio
async def test_a_taken_at_without_a_time_zone_is_refused(client):
    """No client can place such a dose in time, so it would count as incomplete for good."""
    token, unit_id, sid = await _daily_supplement(client, "naive@example.com")
    url = f"/families/{unit_id}/supplements/{sid}/log"
    r = await client.post(url, json={"taken_at": "2026-11-27T08:00:00"}, headers=_auth(token))
    assert r.status_code == 422, r.text
    listed = f"/families/{unit_id}/supplement-intakes?start=2026-11-01"
    assert (await client.get(listed, headers=_auth(token))).json() == []
    out = await _log(client, token, unit_id, sid, {"taken_at": "2026-11-27T08:00:00+00:00"})
    assert out["taken_at"].startswith("2026-11-27T08:00:00")


@pytest.mark.asyncio
async def test_an_intake_with_no_day_or_time_files_under_today(client):
    token, unit_id, sid = await _daily_supplement(client, "plain@example.com")
    out = await _log(client, token, unit_id, sid, {})
    assert out["taken_on"] == datetime.date.today().isoformat()


# --- Account-day intake reads (day_timezone) ---------------------------


async def _account_day_rows(client):
    token, unit_id, sid = await _daily_supplement(client, "accountday@example.com")
    rows = {
        # A remote taken_on paired with a later instant: the instant decides the day.
        "mismatched": {"taken_on": "2026-01-01", "taken_at": "2026-10-16T09:00:00Z"},
        # London's next midnight (BST) is exclusive.
        "next_midnight": {"taken_on": "2026-10-16", "taken_at": "2026-10-16T23:00:00Z"},
        "date_only": {"taken_on": "2026-10-16"},
        # 00:30 London on the 16th, though taken_on says the 15th.
        "after_midnight": {"taken_on": "2026-10-15", "taken_at": "2026-10-15T23:30:00Z"},
        # 00:15 in Kathmandu on the 16th; 19:30 on the 15th in London.
        "kathmandu": {"taken_on": "2026-10-15", "taken_at": "2026-10-15T18:30:00Z"},
    }
    ids = {}
    for name, body in rows.items():
        ids[(await _log(client, token, unit_id, sid, body))["id"]] = name
    return token, unit_id, ids


async def _read(client, token, unit_id, **params):
    return await client.get(
        f"/families/{unit_id}/supplement-intakes", params=params, headers=_auth(token)
    )


@pytest.mark.asyncio
async def test_intakes_by_account_day_use_the_instant_in_that_zone(client):
    token, unit_id, ids = await _account_day_rows(client)
    day = {"start": "2026-10-16", "end": "2026-10-16"}
    london = await _read(client, token, unit_id, **day, day_timezone="Europe/London")
    assert london.status_code == 200, london.text
    assert {ids[r["id"]] for r in london.json()} == {"mismatched", "date_only", "after_midnight"}
    kathmandu = await _read(client, token, unit_id, **day, day_timezone="Asia/Kathmandu")
    assert {ids[r["id"]] for r in kathmandu.json()} == {
        "mismatched",
        "date_only",
        "after_midnight",
        "kathmandu",
    }
    # Without a zone the legacy taken_on filter is unchanged.
    legacy = await _read(client, token, unit_id, **day)
    assert {ids[r["id"]] for r in legacy.json()} == {"next_midnight", "date_only"}


@pytest.mark.asyncio
async def test_an_account_day_read_spans_the_25_hour_london_fall_back_day(client):
    # 2026-10-25 in London runs 2026-10-24T23:00Z (BST midnight) to 2026-10-26T00:00Z (GMT
    # midnight): 25 hours, with the start inclusive and the next midnight exclusive.
    token, unit_id, sid = await _daily_supplement(client, "accountday-dst@example.com")
    rows = {
        "before": {"taken_on": "2026-10-24", "taken_at": "2026-10-24T22:59:59Z"},
        "start": {"taken_on": "2026-10-24", "taken_at": "2026-10-24T23:00:00Z"},
        "hour_25": {"taken_on": "2026-10-25", "taken_at": "2026-10-25T23:30:00Z"},
        "next_midnight": {"taken_on": "2026-10-25", "taken_at": "2026-10-26T00:00:00Z"},
    }
    ids = {}
    for name, body in rows.items():
        ids[(await _log(client, token, unit_id, sid, body))["id"]] = name
    london = await _read(
        client, token, unit_id, start="2026-10-25", end="2026-10-25", day_timezone="Europe/London"
    )
    assert london.status_code == 200, london.text
    assert {ids[r["id"]] for r in london.json()} == {"start", "hour_25"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-10-16", "end": "2026-10-16", "day_timezone": "Mars/Base"},
        {"start": "2026-10-16", "day_timezone": "Europe/London"},
        {"end": "2026-10-16", "day_timezone": "Europe/London"},
        {"start": "2026-10-17", "end": "2026-10-16", "day_timezone": "Europe/London"},
    ],
)
async def test_an_account_day_read_needs_explicit_bounds_and_a_real_zone(client, params):
    token, unit_id, _ = await _daily_supplement(client, "accountday422@example.com")
    resp = await _read(client, token, unit_id, **params)
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "intake_day_window_invalid"


# Every optional Tier-1 payload field, a value to store, and what it reads back as once cleared
# (`nutrients` falls back to the name-derived map, empty for "Metformin").
_CLEARABLE = [
    ("timing", "morning", None),
    ("brand", "Acme", None),
    ("form", "tablet", None),
    ("intake_timing", "with_food", None),
    ("route", "oral", None),
    ("prescriber", "Dr Patel", None),
    ("source_url", "https://example.com/metformin", None),
    ("notes", "with water", None),
    ("storage", "Keep cool", None),
    ("nutrients", {"vitamin_c_mg": 90.0}, {}),
    ("unii_code", "H81695M5OP", None),
    ("unii_display", "Nattokinase", None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("key", "value", "cleared"), _CLEARABLE)
async def test_explicit_null_clears_an_optional_field(client, key, value, cleared):
    """An edit clears a field by sending it as null. The edit dialogs send `timing: null` once a
    dose says when, and null for a field the user emptied; a stale "morning" used to survive
    that PATCH and read "… at bedtime (22:00) · Morning" on every client."""
    token, unit_id, me = await _context(client, f"clear-{key}@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "name": "Metformin", "frequency": "daily", key: value},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()[key] == value
    edited = await client.patch(
        f"/families/{unit_id}/supplements/{created.json()['id']}",
        json={key: None},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()[key] == cleared
    assert edited.json()["name"] == "Metformin"
    listed = (await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))).json()
    assert next(s for s in listed if s["id"] == created.json()["id"])[key] == cleared


@pytest.mark.asyncio
async def test_omitted_fields_are_unchanged_and_null_name_rejects_the_patch(client):
    """Required-name null rejects the entire edit; omitted optional fields stay unchanged."""
    token, unit_id, me = await _context(client, "keep@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": me,
            "name": "Metformin",
            "frequency": "daily",
            "brand": "Acme",
            "timing": "morning",
            "notes": "old",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    rejected = await client.patch(
        f"/families/{unit_id}/supplements/{created.json()['id']}",
        json={"name": None, "notes": "new"},
        headers=_auth(token),
    )
    assert rejected.status_code == 422, rejected.text
    listed = await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))
    assert listed.json() == [created.json()]
    edited = await client.patch(
        f"/families/{unit_id}/supplements/{created.json()['id']}",
        json={"notes": "new"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    out = edited.json()
    assert (out["name"], out["brand"], out["timing"], out["notes"]) == (
        "Metformin",
        "Acme",
        "morning",
        "new",
    )


@pytest.mark.asyncio
async def test_clearing_intake_timing_drops_a_legacy_with_food_flag(client):
    """A row saved before `intake_timing` existed stores a `with_food` bool, which reads back as
    "with_food". Clearing the food relationship must drop that too, or it comes straight back."""
    import json
    import uuid

    import app.db as db
    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.supplement import decrypt_payload

    token, unit_id, me = await _context(client, "withfood@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": me, "name": "Iron", "frequency": "daily"},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    supp_id = created.json()["id"]
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(supp_id))
        assert supp is not None
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.worker("test"), reason="synthetic legacy row"
        ) as cipher:
            payload = decrypt_payload(cipher, supp)
            payload.pop("intake_timing", None)
            payload["with_food"] = True
            supp.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=supp.aad_context("payload_ciphertext")
            )
        await session.commit()
    listed = (await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))).json()
    assert next(s for s in listed if s["id"] == supp_id)["intake_timing"] == "with_food"

    edited = await client.patch(
        f"/families/{unit_id}/supplements/{supp_id}",
        json={"intake_timing": None},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["intake_timing"] is None


@pytest.mark.parametrize(
    "kind,choice,expected",
    [
        ("medication", None, "other"),
        ("supplement", None, "vitamin"),
        ("medication", "ace_inhibitor", "ace_inhibitor"),
        ("supplement", "enzyme", "enzyme"),
    ],
)
async def test_kind_class_defaults(client, kind, choice, expected):
    token, family, member = await _context(client, "class-default@example.com")
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "kind": kind, "name": "Vitamin D", "supplement_class": choice},
    )
    assert response.status_code == 201, response.text
    assert response.json()["supplement_class"] == expected


@pytest.mark.parametrize(
    "kind,invalid",
    [
        ("medication", "vitamin"),
        ("supplement", "ace_inhibitor"),
        ("medication", "future_code"),
        ("supplement", "future_code"),
        ("medication", ""),
    ],
)
async def test_invalid_explicit_class_create_and_changed_write_are_typed_422(client, kind, invalid):
    token, family, member = await _context(client, "class-refusal@example.com")
    body = {"member_id": member, "kind": kind, "name": "Example"}
    response = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={**body, "supplement_class": invalid},
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": {"code": "regimen_class_invalid"}}
    created = await client.post(f"/families/{family}/supplements", headers=_auth(token), json=body)
    assert created.status_code == 201, created.text
    response = await client.patch(
        f"/families/{family}/supplements/{created.json()['id']}",
        headers=_auth(token),
        json={"supplement_class": invalid},
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": {"code": "regimen_class_invalid"}}


@pytest.mark.parametrize("legacy", ["vitamin", "future_code", None])
async def test_legacy_medication_class_survives_unrelated_and_echoed_edits(client, legacy):
    token, family, member = await _context(client, "legacy-class@example.com")
    created = await client.post(
        f"/families/{family}/supplements",
        headers=_auth(token),
        json={"member_id": member, "kind": "medication", "name": "Vitamin D"},
    )
    sid = created.json()["id"]
    await _set_stored_class(uuid.UUID(sid), legacy)
    for patch in [
        {"name": "Vitamin D renamed"},
        {"supplement_class": legacy, "notes": "Unrelated"},
    ]:
        response = await client.patch(
            f"/families/{family}/supplements/{sid}", headers=_auth(token), json=patch
        )
        assert response.status_code == 200, response.text
        assert response.json()["supplement_class"] == (legacy or "other")
    assert await _stored_class(uuid.UUID(sid)) == legacy


async def _stored_class(sid: uuid.UUID) -> str | None:
    """The class as stored: it rides the encrypted payload, never a plaintext column."""
    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.supplement import decrypt_payload

    async with _appdb.SessionLocal() as session:
        row = await session.get(Supplement, sid)
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            return decrypt_payload(cipher, row).get("supplement_class")


async def _set_stored_class(sid: uuid.UUID, value: str | None) -> None:
    import json

    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.supplement import decrypt_payload

    async with _appdb.SessionLocal() as session:
        row = await session.get(Supplement, sid)
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            payload = decrypt_payload(cipher, row)
            payload["supplement_class"] = value
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
