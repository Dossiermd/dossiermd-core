"""Critical paths: everyday tracking (group A) — the daily quick-log surfaces.

One happy path per feature (deep edge cases live in the per-feature test_*.py):

1.  Measurements — log a weight reading → list it back (value decrypts).
2.  Doses + annotations — log an insulin dose + a chart annotation → list.
3.  Supplements — create a supplement → log an intake → list intakes.
4.  Medications — create a medication → list with the kind filter.
5.  Sleep — log a night → list.
6.  Nutrition — log a food entry → read the day; set a nutrition goal.
7.  Lifestyle — set social history + a weight goal → read back.
8.  Journal — upsert today's entry → read back.
9.  Stand test — log a stand test → list + peak delta.
10. Data quality — the Tier-0 data-quality summary → 200 with the expected shape.
"""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance
from tests.integration.helpers import PASSWORD, auth, register
from tests.invitation_helpers import complete_invite_signup


def _today() -> str:
    return datetime.date.today().isoformat()


@pytest.mark.asyncio
async def test_measurement_log_and_list_decrypts(client):
    """measurement.py: log a weight reading; it lists back with the decrypted value."""
    ctx = await register(client)
    r = await client.post(
        f"/families/{ctx.family_id}/measurements",
        json={"member_id": ctx.self_member_id, "metric_type": "weight", "unit": "kg", "value": 80},
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    series = (
        await client.get(
            f"/families/{ctx.family_id}/measurements",
            params={"member_id": ctx.self_member_id, "metric_type": "weight"},
            headers=ctx.h,
        )
    ).json()
    assert [m["value"] for m in series] == [80.0]  # decrypted through the boundary
    assert series[0]["unit"] == "kg"


@pytest.mark.asyncio
async def test_dose_and_annotation_round_trip(client):
    """measurement.py (/doses + /measurement-annotations): log an insulin dose and a
    chart annotation; both decrypt back on list."""
    ctx = await register(client)
    dose = await client.post(
        f"/families/{ctx.family_id}/doses",
        json={
            "member_id": ctx.self_member_id,
            "name": "Insulin (rapid)",
            "amount": 8,
            "unit": "units",
            "kind": "insulin",
        },
        headers=ctx.h,
    )
    assert dose.status_code == 201, dose.text
    insulin = (
        await client.get(
            f"/families/{ctx.family_id}/doses",
            params={"member_id": ctx.self_member_id, "kind": "insulin"},
            headers=ctx.h,
        )
    ).json()
    assert [d["name"] for d in insulin] == ["Insulin (rapid)"]
    assert insulin[0]["amount"] == 8

    ann = await client.post(
        f"/families/{ctx.family_id}/measurement-annotations",
        json={
            "member_id": ctx.self_member_id,
            "metric_type": "blood_glucose",
            "at": "2026-06-01T09:00:00Z",
            "note": "Started insulin",
        },
        headers=ctx.h,
    )
    assert ann.status_code == 201, ann.text
    listed = (
        await client.get(
            f"/families/{ctx.family_id}/measurement-annotations",
            params={"member_id": ctx.self_member_id, "metric_type": "blood_glucose"},
            headers=ctx.h,
        )
    ).json()
    assert [a["note"] for a in listed] == ["Started insulin"]


@pytest.mark.asyncio
async def test_supplement_create_log_intake(client):
    """supplement.py: create a supplement, log an intake, list the intakes."""
    ctx = await register(client)
    supp = await client.post(
        f"/families/{ctx.family_id}/supplements",
        json={"member_id": ctx.self_member_id, "name": "Vitamin D", "frequency": "daily"},
        headers=ctx.h,
    )
    assert supp.status_code == 201, supp.text
    sid = supp.json()["id"]

    logged = await client.post(
        f"/families/{ctx.family_id}/supplements/{sid}/log",
        json={"taken_on": _today()},
        headers=ctx.h,
    )
    assert logged.status_code == 201, logged.text

    intakes = (
        await client.get(
            f"/families/{ctx.family_id}/supplement-intakes",
            params={"supplement_id": sid},
            headers=ctx.h,
        )
    ).json()
    assert len(intakes) == 1
    assert intakes[0]["supplement_id"] == sid


@pytest.mark.asyncio
async def test_medication_create_and_kind_filter(client):
    """supplement.py (kind=medication): a medication is created and returned only by the
    kind=medication filter, carrying its med-specific fields."""
    ctx = await register(client)
    med = await client.post(
        f"/families/{ctx.family_id}/supplements",
        json={
            "member_id": ctx.self_member_id,
            "kind": "medication",
            "name": "Metformin",
            "dose": 500,
            "dose_unit": "mg",
            "route": "oral",
            "prescriber": "Dr Lee",
            "frequency": "twice_daily",
        },
        headers=ctx.h,
    )
    assert med.status_code == 201, med.text
    assert med.json()["kind"] == "medication"

    meds = (
        await client.get(
            f"/families/{ctx.family_id}/supplements",
            params={"kind": "medication"},
            headers=ctx.h,
        )
    ).json()
    assert [s["name"] for s in meds] == ["Metformin"]
    assert meds[0]["route"] == "oral" and meds[0]["prescriber"] == "Dr Lee"


@pytest.mark.asyncio
async def test_sleep_log_and_list(client):
    """sleep.py: log a night; it lists back with the decrypted duration/quality."""
    ctx = await register(client)
    r = await client.post(
        f"/families/{ctx.family_id}/sleep-entries",
        json={
            "member_id": ctx.self_member_id,
            "night_of": _today(),
            "duration_min": 420,
            "quality": 4,
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    nights = (
        await client.get(
            f"/families/{ctx.family_id}/sleep-entries",
            params={"member_id": ctx.self_member_id},
            headers=ctx.h,
        )
    ).json()
    assert len(nights) == 1
    assert nights[0]["duration_min"] == 420 and nights[0]["quality"] == 4


@pytest.mark.asyncio
async def test_nutrition_food_entry_and_goal(client):
    """nutrition.py: log a food entry (encrypted) → read the day; set the daily goal."""
    ctx = await register(client)
    entry = await client.post(
        f"/families/{ctx.family_id}/food-entries",
        json={
            "member_id": ctx.self_member_id,
            "logged_on": _today(),
            "meal": "breakfast",
            "name": "Porridge",
            "nutrients": {"calories": 300, "protein_g": 10},
        },
        headers=ctx.h,
    )
    assert entry.status_code == 201, entry.text

    day = (
        await client.get(
            f"/families/{ctx.family_id}/food-entries",
            params={"member_id": ctx.self_member_id},
            headers=ctx.h,
        )
    ).json()
    assert [e["name"] for e in day] == ["Porridge"]
    assert day[0]["nutrients"]["calories"] == 300

    goal = await client.put(
        f"/families/{ctx.family_id}/nutrition-goal",
        params={"member_id": ctx.self_member_id},
        json={"calorie_target": 2000, "protein_g": 100, "carbs_g": 250, "fat_g": 67},
        headers=ctx.h,
    )
    assert goal.status_code == 200, goal.text
    assert goal.json()["calorie_target"] == 2000


@pytest.mark.asyncio
async def test_lifestyle_social_history_and_weight_goal(client):
    """lifestyle.py: set social history (Tier-1) + a weight goal (Tier-0, adult), read back."""
    ctx = await register(client)
    sh = await client.put(
        f"/families/{ctx.family_id}/members/{ctx.self_member_id}/social-history",
        json={
            "smoking_status": "former",
            "smoking_quit_date": "2024-01-01",
            "alcohol_units_per_week": 6,
        },
        headers=ctx.h,
    )
    assert sh.status_code == 200, sh.text
    got_sh = (
        await client.get(
            f"/families/{ctx.family_id}/members/{ctx.self_member_id}/social-history",
            headers=ctx.h,
        )
    ).json()
    assert got_sh["smoking_status"] == "former"
    assert got_sh["alcohol_units_per_week"] == 6

    wg = await client.put(
        f"/families/{ctx.family_id}/members/{ctx.self_member_id}/weight-goal",
        json={"target_value": 78, "unit": "kg", "start_value": 86, "active": True},
        headers=ctx.h,
    )
    assert wg.status_code == 200, wg.text
    got_wg = (
        await client.get(
            f"/families/{ctx.family_id}/members/{ctx.self_member_id}/weight-goal",
            headers=ctx.h,
        )
    ).json()
    assert got_wg["target_value"] == 78 and got_wg["unit"] == "kg"


@pytest.mark.asyncio
async def test_journal_upsert_and_read(client):
    """journal.py: upsert today's diary entry (Tier-1) → read it back decrypted."""
    ctx = await register(client)
    put = await client.put(
        f"/families/{ctx.family_id}/journal-entries",
        json={
            "member_id": ctx.self_member_id,
            "entry_date": _today(),
            "text": "Felt good today.",
            "mood": 4,
            "tags": ["travel"],
        },
        headers=ctx.h,
    )
    assert put.status_code == 200, put.text

    listed = (
        await client.get(
            f"/families/{ctx.family_id}/journal-entries",
            params={"member_id": ctx.self_member_id},
            headers=ctx.h,
        )
    ).json()
    assert len(listed) == 1
    assert listed[0]["text"] == "Felt good today." and listed[0]["mood"] == 4


@pytest.mark.asyncio
async def test_journal_is_private_until_its_author_shares_it(client, *, mail):
    """journal.py (visibility): a diary is private to its author — a co-member is 403'd —
    until the author opts in, and even then sharing grants READ only.
    Edge cases in tests/test_journal_visibility.py."""
    ctx = await register(client)
    await client.put(
        f"/families/{ctx.family_id}/journal-entries",
        json={
            "member_id": ctx.self_member_id,
            "entry_date": _today(),
            "text": "Private words.",
        },
        headers=ctx.h,
    )

    invite = await client.post(
        f"/units/{ctx.family_id}/invitations",
        json={"email": "co-journal@example.com", "role": "member"},
        headers=ctx.h,
    )
    assert invite.status_code == 201, invite.text
    joined = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "display_name": "Co",
            "country": "GB",
        },
    )
    assert joined.status_code == 201, joined.text
    co = auth(joined.json()["access_token"])

    def read():
        return client.get(
            f"/families/{ctx.family_id}/journal-entries",
            params={"member_id": ctx.self_member_id},
            headers=co,
        )

    denied = await read()
    assert denied.status_code == 403, denied.text
    assert "Private words." not in denied.text

    shared = await client.patch(
        f"/families/{ctx.family_id}/members/{ctx.self_member_id}/journal-visibility",
        json={"journal_visibility": "family"},
        headers=ctx.h,
    )
    assert shared.status_code == 200, shared.text

    allowed = await read()
    assert allowed.status_code == 200, allowed.text
    [row] = allowed.json()  # its words stay sealed with the author's own key
    assert row["text"] == "" and row["encrypted_text"]

    # …but reading is not writing.
    wrote = await client.put(
        f"/families/{ctx.family_id}/journal-entries",
        json={
            "member_id": ctx.self_member_id,
            "entry_date": _today(),
            "text": "Not your diary.",
        },
        headers=co,
    )
    assert wrote.status_code == 403, wrote.text


@pytest.mark.asyncio
async def test_stand_test_create_and_list(client):
    """triggers.py (/stand-tests): log an active-stand test → it lists back with the
    server-computed orthostatic peak delta."""
    ctx = await register(client)
    now = datetime.datetime.now(tz=datetime.UTC)
    r = await client.post(
        f"/families/{ctx.family_id}/stand-tests",
        json={
            "member_id": ctx.self_member_id,
            "taken_at": now.isoformat(),
            "supine_hr": 70,
            "readings": [{"minute": 1, "hr": 110}, {"minute": 10, "hr": 105}],
            "symptoms": ["lightheaded"],
            "fluids": True,
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["peak_delta"] == 40  # 110 − 70
    assert r.json()["sustained_delta"] == 35  # the ≥10-min reading (105) − 70

    listed = (await client.get(f"/families/{ctx.family_id}/stand-tests", headers=ctx.h)).json()
    assert len(listed) == 1


@pytest.mark.asyncio
async def test_data_quality_summary_shape(client):
    """data_quality.py: the Tier-0 summary returns per-member domain freshness (a logged
    reading shows up in the member's measurements domain) + the pending/overdue counts."""
    ctx = await register(client)
    await client.post(
        f"/families/{ctx.family_id}/measurements",
        json={"member_id": ctx.self_member_id, "metric_type": "weight", "unit": "kg", "value": 80},
        headers=ctx.h,
    )
    r = await client.get(f"/families/{ctx.family_id}/data-quality", headers=ctx.h)
    assert r.status_code == 200, r.text
    body = r.json()
    for key in ("documents_pending", "documents_failed", "documents_skipped", "overdue_events"):
        assert isinstance(body[key], int)
    me = next(m for m in body["members"] if m["member_id"] == ctx.self_member_id)
    assert me["domains"]["measurements"]["count"] >= 1
