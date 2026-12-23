"""Caregiver overview + adherence-drop nudges."""

from __future__ import annotations

import datetime
import uuid

import pytest

from app.models.family import Family, FamilyMember
from app.models.supplement import Supplement, SupplementIntake
from app.security.principal import Principal
from app.services.caregiver import (
    caregiver_overview,
    find_adherence_drops,
    members_needing_attention,
)
from app.services.supplement import compute_adherence
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _date(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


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


@pytest.mark.asyncio
async def test_caregiver_overview_endpoint(client):
    token, unit, me = await _ctx(client, "care@example.com")

    # An overdue appointment (past, still scheduled) + an upcoming one.
    for offset, etype in ((-3, "appointment"), (5, "test")):
        r = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": me,
                "event_type": etype,
                "title": "Visit",
                "scheduled_for": _date(offset),
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    # A daily supplement with no doses logged → behind on adherence. It has to be an
    # ESTABLISHED regimen: compute_adherence reports nothing for one started today, so a
    # supplement seeded with the default started_on would be untracked rather than behind.
    r = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "name": "Metformin",
            "frequency": "daily",
            "started_on": _date(-30),
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    # A lab panel with a critical + a high result.
    r = await client.post(
        f"/families/{unit}/lab-panels",
        json={
            "member_id": me,
            "panel_type": "custom",
            "panel_name": "Chem panel",
            "collected_on": _date(-1),
            "results": [
                # The report's own critical flag, recorded by the person.
                {"analyte": "potassium", "value": 6.9, "unit": "mmol/L", "flag": "critical_high"},
                {"analyte": "ldl", "value": 4.0, "unit": "mmol/L", "ref_high": 3.0},  # high
            ],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text

    ov = await client.get(f"/families/{unit}/caregiver/overview", headers=_auth(token))
    assert ov.status_code == 200, ov.text
    body = ov.json()
    row = next(m for m in body["members"] if m["member_id"] == me)
    assert row["is_self"] is True
    assert row["overdue_reminders"] == 1
    assert row["upcoming_events"] == 1
    assert row["supplements_tracked"] == 1
    assert row["supplements_behind"] == 1
    assert row["critical_labs_recent"] == 1
    assert row["abnormal_labs_recent"] == 2  # critical_high also counts as abnormal


@pytest.mark.asyncio
async def test_caregiver_overview_flag_off_404(client, monkeypatch):
    token, unit, _ = await _ctx(client, "careflag@example.com")

    import app.db as db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="caregiver", default_enabled=False))
        await session.commit()
    r = await client.get(f"/families/{unit}/caregiver/overview", headers=_auth(token))
    assert r.status_code == 404


# --- adherence-drop nudge (unit test over a bare session) --------------------------------


def _supp(family_id, member_id, *, freq="daily", started_days_ago=10):
    return Supplement(
        family_id=family_id,
        member_id=member_id,
        kind="supplement",
        active=True,
        frequency=freq,
        started_on=datetime.date.today() - datetime.timedelta(days=started_days_ago),
        payload_ciphertext=b"",
    )


@pytest.mark.asyncio
async def test_adherence_drop_nudge_and_dedup(db_session):
    today = datetime.date.today()
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    member = FamilyMember(family_id=fam.id, display_name="Mum")
    db_session.add(member)
    await db_session.flush()

    # An established daily supplement with zero logged doses → adherence 0 → nudged.
    established = _supp(fam.id, member.id, started_days_ago=10)
    # A brand-new supplement (2 days) is NOT judged yet (too little history).
    brand_new = _supp(fam.id, member.id, started_days_ago=2)
    db_session.add_all([established, brand_new])
    await db_session.flush()

    principal = Principal.worker("caregiver-test")
    created = await find_adherence_drops(db_session, fam.id, today, principal)
    assert len(created) == 1
    assert created[0].source_record_id == established.id
    assert created[0].kind == "adherence_drop"
    assert created[0].member_id == member.id

    # A second scan within the cooldown does not re-nudge the same supplement.
    again = await find_adherence_drops(db_session, fam.id, today, principal)
    assert again == []


@pytest.mark.asyncio
async def test_adherence_not_dropped_when_taken(db_session):
    today = datetime.date.today()
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    member = FamilyMember(family_id=fam.id, display_name="Dad")
    db_session.add(member)
    await db_session.flush()
    supp = _supp(fam.id, member.id, started_days_ago=13)
    db_session.add(supp)
    await db_session.flush()
    # Log a dose for every day of the 14-day window → full adherence, no nudge.
    for d in range(14):
        db_session.add(
            SupplementIntake(
                family_id=fam.id,
                supplement_id=supp.id,
                member_id=member.id,
                taken_on=today - datetime.timedelta(days=d),
            )
        )
    await db_session.flush()
    created = await find_adherence_drops(db_session, fam.id, today, Principal.worker("t"))
    assert created == []


@pytest.mark.asyncio
async def test_adherence_drop_skips_deceased(db_session):
    """A deceased person's active medication must never nudge (it's never read/acked, so the
    cooldown lapses and it would re-fire forever)."""
    today = datetime.date.today()
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    member = FamilyMember(family_id=fam.id, display_name="Grandpa", is_deceased=True)
    db_session.add(member)
    await db_session.flush()
    db_session.add(_supp(fam.id, member.id, started_days_ago=20))  # low adherence, established
    await db_session.flush()
    created = await find_adherence_drops(db_session, fam.id, today, Principal.worker("t"))
    assert created == []


# --- lab-report OCR extraction --------------------------------------------------------

_LAB_REPORT = """
CITY PATHOLOGY — Biochemistry report
Collected: 12/06/2026
Patient DOB: 03/03/1980

Sodium            142    mmol/L    (135 - 145)
Potassium         6.9    mmol/L    (3.5 - 5.1)    HIGH
Glucose           5.2    mmol/L
LDL Cholesterol   4.1    mmol/L
HbA1c             6.1 %
Free T4           15     pmol/L    (12 - 22)
Some narrative sentence that is not a result at all.
"""


def test_extract_lab_results():
    from app.services.extract import extract_lab_results

    rows = {c.analyte: c for c in extract_lab_results(_LAB_REPORT, day_first=True)}
    assert set(rows) >= {"sodium", "potassium", "glucose_random", "ldl", "hba1c", "free_t4"}
    assert rows["sodium"].value == 142 and rows["sodium"].ref_low == 135
    assert rows["potassium"].value == 6.9 and rows["potassium"].ref_high == 5.1
    assert rows["free_t4"].value == 15  # "T4" digit isn't mistaken for the value
    assert rows["hba1c"].unit == "%"
    # The collection date is picked up (date-only, not a datetime), not the DOB line.
    assert rows["sodium"].collected_on == "2026-06-12"
    assert all(c.collected_on is None or len(c.collected_on) == 10 for c in rows.values())
    # A prose line never becomes a candidate.
    assert all(c.value not in (1980, 3) for c in rows.values())


def test_match_analyte_and_panel_guess():
    from app.services.lab_catalog import guess_panel_type, match_analyte

    assert match_analyte("Sodium") == "sodium"
    assert match_analyte("Serum Potassium") == "potassium"  # stripped qualifier
    assert match_analyte("Na") == "sodium"  # alias
    assert match_analyte("Total Cholesterol") == "total_cholesterol"
    assert match_analyte("not an analyte") is None
    assert guess_panel_type(["ldl", "hdl", "triglycerides", "total_cholesterol"]) == "lipid"
    assert guess_panel_type(["sodium"]) == "custom"  # too few to name a panel
    assert guess_panel_type(["hba1c"]) == "hba1c"  # a fully-matched single-analyte panel wins


@pytest.mark.asyncio
async def test_lab_extract_endpoint(client):
    token, unit, me = await _ctx(client, "labocr@example.com")
    # Upload the report as a .txt document (extract_text decodes text/* directly).
    r = await client.post(
        f"/families/{unit}/documents",
        files={"file": ("report.txt", _LAB_REPORT.encode(), "text/plain")},
        data={"member_id": me},
        headers=_auth(token),
    )
    assert r.status_code in (200, 201), r.text
    doc_id = (r.json()[0] if isinstance(r.json(), list) else r.json())["id"]

    ex = await client.post(f"/families/{unit}/documents/{doc_id}/lab-extract", headers=_auth(token))
    assert ex.status_code == 200, ex.text
    body = ex.json()
    analytes = {c["analyte"] for c in body["candidates"]}
    assert {"sodium", "potassium", "hba1c"} <= analytes

    # Import the confirmed analytes as one panel linked to the document → server auto-flags.
    results = [
        {
            "analyte": c["analyte"],
            "value": c["value"],
            "unit": c["unit"],
            "ref_low": c["ref_low"],
            "ref_high": c["ref_high"],
        }
        for c in body["candidates"]
        if c["analyte"] in ("sodium", "potassium")
    ]
    cr = await client.post(
        f"/families/{unit}/lab-panels",
        json={
            "member_id": me,
            "panel_type": body["panel_type_guess"],
            "panel_name": "Imported from report",
            "collected_on": body["collected_on"] or "2026-06-12",
            "document_id": doc_id,
            "results": results,
        },
        headers=_auth(token),
    )
    assert cr.status_code == 201, cr.text
    flags = {res["analyte"]: res["flag"] for res in cr.json()["results"]}
    # 6.9 against the report's printed range; "critical" comes only from the report's own flag.
    assert flags["potassium"] == "high"
    assert flags["sodium"] == "normal"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("printed", "stored", "expected"),
    [
        ("", "2026-08-14", "2026-08-14"),
        ("Collected: 12/06/2026\n", "2026-08-14", "2026-06-12"),
        ("", None, None),
    ],
)
async def test_lab_extract_dates_undated_results_with_the_documents_own_date(
    client, printed, stored, expected
):
    token, unit, me = await _ctx(client, "labdate@example.com")
    r = await client.post(
        f"/families/{unit}/documents",
        files={
            "file": ("report.txt", f"{printed}Sodium 140 mmol/L 135-145\n".encode(), "text/plain")
        },
        data={"member_id": me} | ({"document_date": stored} if stored else {}),
        headers=_auth(token),
    )
    assert r.status_code in (200, 201), r.text
    doc_id = (r.json()[0] if isinstance(r.json(), list) else r.json())["id"]
    ex = await client.post(f"/families/{unit}/documents/{doc_id}/lab-extract", headers=_auth(token))
    assert ex.status_code == 200, ex.text
    assert [c["analyte"] for c in ex.json()["candidates"]] == ["sodium"]
    assert ex.json()["collected_on"] == expected


@pytest.mark.asyncio
async def test_lab_extract_gives_a_printed_limit_as_text(client):
    token, unit, me = await _ctx(client, "lablimit@example.com")
    r = await client.post(
        f"/families/{unit}/documents",
        files={"file": ("report.txt", b"CRP < 0.5 mg/L (<5)\n", "text/plain")},
        data={"member_id": me},
        headers=_auth(token),
    )
    assert r.status_code in (200, 201), r.text
    doc_id = (r.json()[0] if isinstance(r.json(), list) else r.json())["id"]
    ex = await client.post(f"/families/{unit}/documents/{doc_id}/lab-extract", headers=_auth(token))
    (row,) = ex.json()["candidates"]
    assert (row["value"], row["value_text"], row["unit"], row["ref_text"], row["report_flag"]) == (
        None,
        "< 0.5",
        "mg/L",
        "< 5",
        None,
    )


def test_compute_adherence_window():
    today = datetime.date(2026, 7, 11)
    supp = Supplement(
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        kind="supplement",
        active=True,
        frequency="twice_daily",
        started_on=today - datetime.timedelta(days=30),
        payload_ciphertext=b"",
    )
    # 14-day window, twice-daily → expected 28 doses; 14 logged → 0.5.
    assert compute_adherence(supp, {today: 14}, today, spans=(), window=14) == pytest.approx(0.5)
    # as_needed has no measurable schedule.
    supp.frequency = "as_needed"
    assert compute_adherence(supp, {today: 5}, today, spans=()) is None


def test_adherence_is_unknown_until_there_is_enough_history():
    """A medication created two minutes ago reported "100% (30d)" -- and its mirror, 0% on day
    one, crossed the non-adherence signal threshold and drove a caregiver tile.
    _active_days correctly stops penalising the days before it existed, which is exactly what
    leaves the denominator at 1."""
    today = datetime.date(2026, 7, 11)

    def supp(frequency: str, started_days_ago: int) -> Supplement:
        return Supplement(
            family_id=uuid.uuid4(),
            member_id=uuid.uuid4(),
            kind="medication",
            active=True,
            frequency=frequency,
            started_on=today - datetime.timedelta(days=started_days_ago),
            payload_ciphertext=b"",
        )

    # Day one: one dose logged is not 100% adherence, and zero is not 0%.
    assert compute_adherence(supp("daily", 0), {today: 1}, today, spans=()) is None
    assert compute_adherence(supp("daily", 0), {today: 0}, today, spans=()) is None
    # A weekly medication three days in has expected == 0.43 -- above zero, so the old
    # `expected <= 0` guard let it through and reported 0%.
    assert compute_adherence(supp("weekly", 2), {today: 0}, today, spans=()) is None
    # Four-times-a-day clears the expected-doses floor on day one but not the days floor.
    assert compute_adherence(supp("thrice_daily", 0), {today: 3}, today, spans=()) is None
    # Established regimens are unaffected -- the fix is a floor, not a change of definition.
    assert compute_adherence(supp("daily", 29), {today: 30}, today, spans=()) == pytest.approx(1.0)
    assert compute_adherence(supp("daily", 29), {today: 15}, today, spans=()) == pytest.approx(0.5)
    # Schedule-aware since the dose schedules (0156, merged 2026-09-30): a weekly item anchored
    # on its start day holds exactly 5 dose days in these 30 (days -29, -22, -15, -8, -1), not
    # the old per-frequency 30/7 = 4.29, so 4 doses read 0.8.
    assert compute_adherence(supp("weekly", 29), {today: 4}, today, spans=()) == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_unscored_regimen_is_tracked_and_finished_course_is_not(db_session):
    """A monthly medication has at most 2 expected doses in the overview's widest window, under
    compute_adherence's minimum-history floor -- so it has no figure. It must still be COUNTED:
    the tile reads `supplements_tracked == 0` as "no regimen", which is a false claim about
    someone who takes a monthly medication. "Tracked" is whether we are tracking it, not
    whether we have a percentage for it. Being BEHIND still needs a real figure."""
    today = datetime.date.today()
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    member = FamilyMember(family_id=fam.id, display_name="Gran")
    db_session.add(member)
    await db_session.flush()

    monthly = _supp(fam.id, member.id, freq="custom", started_days_ago=60)
    monthly.schedule = {
        "pattern": "monthly",
        "month_day": 1,
        "anchor_date": monthly.started_on.isoformat(),
        "slots": [{"time": "09:00", "label": None}],
    }
    # Neither of these belongs in the denominator: as_needed has no schedule to miss, and a
    # course that finished last month keeps active=True but was not in force in the window.
    as_needed = _supp(fam.id, member.id, freq="as_needed", started_days_ago=60)
    finished_course = _supp(fam.id, member.id, freq="daily", started_days_ago=90)
    finished_course.is_course = True
    finished_course.ended_on = today - datetime.timedelta(days=30)
    db_session.add_all([monthly, as_needed, finished_course])
    await db_session.flush()

    principal = Principal.worker("caregiver-test")
    overview = await caregiver_overview(db_session, fam.id, principal, today=today)
    row = next(r for r in overview.members if r.member_id == member.id)
    assert row.supplements_tracked == 1  # the monthly one, and only it
    assert row.supplements_behind == 0  # no figure -> cannot be behind
    assert row.supplement_adherence is None  # and nothing to render as a percentage

    # And it raises no nudge: one missed dose out of two expected is not a trend.
    assert await find_adherence_drops(db_session, fam.id, today, principal) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "every, started, taken, expected",
    [
        # (adherence, window, behind); offsets are days ago.
        (7, 22, (22, 15, 8, 1), (1.0, 28, 0)),
        (7, 22, (22, 15, 1), (0.75, 28, 1)),
        # A dose due today and not yet taken is not a missed one; a taken one counts.
        (7, 21, (21, 14, 7), (1.0, 28, 0)),
        (7, 21, (21, 14, 7, 0), (1.0, 28, 0)),
        (7, 14, (14, 7), (None, None, 0)),
        (14, 28, (28, 14), (None, None, 0)),
        (14, 29, (29, 15, 1), (None, None, 0)),
        # One missed dose reads as behind on every day of the week (the dose 14 + n days ago).
        *[
            (7, 56 + n, tuple(n + 7 * i for i in range(9) if i != 2 and n + 7 * i), (a, 28, 1))
            for n, a in enumerate((2 / 3, 0.75, 0.75, 0.75, 0.75, 0.75, 0.75))
        ],
        # A regimen 14 days can score keeps that window, so a recent lapse still shows.
        (1, 60, tuple(range(4, 61)), (10 / 13, 14, 1)),
    ],
    ids=[
        "weekly",
        "weekly-missed-one",
        "weekly-due-today",
        "weekly-taken-today",
        "weekly-too-new",
        "fortnightly-due-today",
        "fortnightly",
        *[f"weekly-missed-one-day-{n}" for n in range(7)],
        "daily-just-stopped",
    ],
)
async def test_sparse_regimen_is_scored_over_the_wider_window(
    db_session, every, started, taken, expected
):
    """14 days hold 2 weekly doses, under the 3-dose minimum, so a weekly medication never got a
    figure on the overview. It is now scored over 28 days, and the row says so."""
    today = datetime.date.today()
    fam = Family(name="Unit", is_personal=True)
    db_session.add(fam)
    await db_session.flush()
    member = FamilyMember(family_id=fam.id, display_name="Gran")
    db_session.add(member)
    await db_session.flush()
    supp = _supp(fam.id, member.id, freq="daily", started_days_ago=started)
    if every > 1:
        supp.frequency = "custom"
        supp.schedule = {
            "pattern": "interval",
            "every": every,
            "anchor_date": supp.started_on.isoformat(),
            "slots": [{"time": "09:00", "label": None}],
        }
    db_session.add(supp)
    await db_session.flush()
    db_session.add_all(
        SupplementIntake(
            family_id=fam.id,
            supplement_id=supp.id,
            member_id=member.id,
            taken_on=today - datetime.timedelta(days=days_ago),
        )
        for days_ago in taken
    )
    await db_session.flush()

    principal = Principal.worker("caregiver-test")
    overview = await caregiver_overview(db_session, fam.id, principal, today=today)
    row = overview.members[0]
    adherence, window, behind = expected
    assert row.supplement_adherence == pytest.approx(adherence)
    assert row.supplement_adherence_window_days == window
    assert (row.supplements_tracked, row.supplements_behind) == (1, behind)
    # The weekly digest email counts the same people.
    assert await members_needing_attention(db_session, fam.id, today) == behind
