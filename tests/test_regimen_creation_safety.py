# ruff: noqa: F811 -- the imported pytest fixture is injected by parameter name.
"""Known positive dose pairs and explicit/legacy unknown amounts."""

import datetime
import json
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

import app.db as db
from app.audit.log import AUDIT_FIXED_REASON
from app.models.audit import AuditAction, AuditLog
from app.models.supplement import Supplement
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from tests.quota_cases import legacy_create_unit
from tests.regimen_creation_cases import creation_case  # noqa: F401 -- pytest fixture

DOSE_DETAIL = {
    "code": "regimen_dose_invalid",
    "message": "Enter an amount and unit, or choose Dose not known.",
}


@pytest.mark.parametrize("kind", ["medication", "supplement"])
@pytest.mark.parametrize(
    ("dose", "unit"),
    [(0, "mg"), (-1, "mg"), (5, None), (None, "mg"), (5, "   "), (5, "")],
)
async def test_create_requires_known_pair_or_both_null(creation_case, kind, dose, unit):
    case = creation_case
    response = await case.client.post(
        case.url,
        json=case.body(kind=kind, supplement_class="other", dose=dose, dose_unit=unit),
        headers=case.auth("creation-dose-invalid"),
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": DOSE_DETAIL}
    listed = await case.client.get(case.url, headers=case.auth())
    assert listed.json() == []


async def test_explicit_unknown_and_trimmed_custom_unit_round_trip(creation_case):
    case = creation_case
    unknown = await case.create(dose=None, dose_unit=None)
    assert unknown["dose"] is None
    assert unknown["dose_unit"] is None
    known = await case.create(name="Different medicine", dose=0.0001, dose_unit="  drops  ")
    assert known["dose"] == 0.0001
    assert known["dose_unit"] == "drops"
    listed = (await case.client.get(case.url, headers=case.auth())).json()
    assert {row["id"]: (row["dose"], row["dose_unit"]) for row in listed} == {
        unknown["id"]: (None, None),
        known["id"]: (0.0001, "drops"),
    }


async def test_legacy_create_omitting_both_dose_fields_is_unknown(creation_case):
    case = creation_case
    body = case.body()
    del body["dose"], body["dose_unit"]
    response = await case.client.post(case.url, json=body, headers=case.auth())
    assert response.status_code == 201, response.text
    assert response.json()["dose"] is None
    assert response.json()["dose_unit"] is None


@pytest.mark.parametrize("raw_dose", ["NaN", "Infinity", "-Infinity", "1e309"])
@pytest.mark.parametrize("method", ["post", "patch"])
async def test_nonfinite_create_is_typed_422(creation_case, raw_dose, method):
    case = creation_case
    url = case.url
    if method == "patch":
        original = await case.create()
        url += "/" + original["id"]
    body = case.body(dose="RAW_DOSE") if method == "post" else {"dose": "RAW_DOSE"}
    response = await case.client.request(
        method,
        url,
        content=json.dumps(body).replace('"RAW_DOSE"', raw_dose),
        headers={**case.auth("nonfinite-key"), "Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": DOSE_DETAIL}


async def test_patch_validates_effective_pair_and_can_clear_both(creation_case):
    case = creation_case
    original = await case.create()
    url = case.url + "/" + original["id"]
    for patch in (
        {"dose": 0},
        {"dose": -1},
        {"dose": None},
        {"dose_unit": None},
        {"dose_unit": " "},
    ):
        refused = await case.client.patch(url, json=patch, headers=case.auth())
        assert refused.status_code == 422, refused.text
        assert refused.json() == {"detail": DOSE_DETAIL}
    edited = await case.client.patch(url, json={"dose": 2.5}, headers=case.auth())
    assert edited.status_code == 200, edited.text
    assert (edited.json()["dose"], edited.json()["dose_unit"]) == (2.5, "mg")
    unit = await case.client.patch(url, json={"dose_unit": "  drops  "}, headers=case.auth())
    assert unit.status_code == 200, unit.text
    assert (unit.json()["dose"], unit.json()["dose_unit"]) == (2.5, "drops")
    cleared = await case.client.patch(
        url, json={"dose": None, "dose_unit": None}, headers=case.auth()
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["dose"] is None
    assert cleared.json()["dose_unit"] is None
    half_pair = await case.client.patch(url, json={"dose_unit": "mg"}, headers=case.auth())
    assert half_pair.status_code == 422, half_pair.text
    assert half_pair.json() == {"detail": DOSE_DETAIL}
    repaired = await case.client.patch(
        url, json={"dose": 0.0001, "dose_unit": "mg"}, headers=case.auth()
    )
    assert repaired.status_code == 200, repaired.text
    assert (repaired.json()["dose"], repaired.json()["dose_unit"]) == (0.0001, "mg")


@pytest.mark.parametrize(("dose", "unit"), [(5, None), (None, "mg"), (0, "mg")])
async def test_legacy_incomplete_pair_is_unchanged_on_notes_edit(creation_case, dose, unit):
    case = creation_case
    original = await case.create()
    # Historical import/restore can contain pairs no longer accepted by interactive creation.
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(original["id"]))
        async with open_family_cipher(
            session, uuid.UUID(case.family_id), Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            supp.payload_ciphertext = cipher.encrypt_str(
                json.dumps({"name": "Ramipril", "dose": dose, "dose_unit": unit}),
                context=supp.aad_context("payload_ciphertext"),
            )
        await session.commit()
    for patch in ({"notes": "updated"}, {"dose": dose, "dose_unit": unit, "notes": "echoed"}):
        edited = await case.client.patch(
            case.url + "/" + original["id"], json=patch, headers=case.auth()
        )
        assert edited.status_code == 200, edited.text
        assert (edited.json()["dose"], edited.json()["dose_unit"]) == (dose, unit)
        assert edited.json()["notes"] == patch["notes"]
    repaired = await case.client.patch(
        case.url + "/" + original["id"],
        json={"dose": 2.5, "dose_unit": "  mg  "},
        headers=case.auth(),
    )
    assert repaired.status_code == 200, repaired.text
    assert (repaired.json()["dose"], repaired.json()["dose_unit"]) == (2.5, "mg")


async def _audit_count(case):
    """Without the log of opened family keys, which a refused request keeps."""
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.family_id == uuid.UUID(case.family_id),
                AuditLog.action != AuditAction.key_unwrap,
            )
        )


async def test_invalid_pair_has_no_receipt_span_reminder_or_publish(creation_case, monkeypatch):
    case = creation_case
    published = AsyncMock()
    monkeypatch.setattr("app.api.supplement.publish_change", published)
    before, audits = await case.counts(), await _audit_count(case)
    response = await case.client.post(
        case.url,
        json=case.body(dose=0, reminder_times=["08:00"]),
        headers=case.auth("no-invalid-receipt"),
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": DOSE_DETAIL}
    assert await case.counts() == before
    assert await _audit_count(case) == audits
    published.assert_not_awaited()
    # The same key remains usable after refusal: no provisional receipt escaped rollback.
    accepted = await case.client.post(
        case.url,
        json=case.body(reminder_times=["08:00"]),
        headers=case.auth("no-invalid-receipt"),
    )
    assert accepted.status_code == 201, accepted.text
    assert await case.counts() == (1, 1, 1, 1)
    published.reset_mock()
    before, audits = await case.counts(), await _audit_count(case)
    original = accepted.json()
    async with db.SessionLocal() as session:
        ciphertext = (await session.get(Supplement, uuid.UUID(original["id"]))).payload_ciphertext
    refused = await case.client.patch(
        case.url + "/" + original["id"],
        json={"dose_unit": None, "active": False, "exclude_from_processing": True},
        headers=case.auth(),
    )
    assert refused.status_code == 422, refused.text
    assert refused.json() == {"detail": DOSE_DETAIL}
    assert await case.counts() == before
    assert await _audit_count(case) == audits
    async with db.SessionLocal() as session:
        supp = await session.get(Supplement, uuid.UUID(original["id"]))
        assert supp.payload_ciphertext == ciphertext
        assert supp.active is True
        assert supp.exclude_from_processing is False
    published.assert_not_awaited()


async def test_nonnumeric_dose_keeps_ordinary_validation_shape(creation_case):
    case = creation_case
    for method in ("post", "patch"):
        url = case.url
        if method == "patch":
            original = await case.create()
            url += "/" + original["id"]
        response = await case.client.request(
            method, url, json=case.body(dose="not a number"), headers=case.auth()
        )
        assert response.status_code == 422, response.text
        assert isinstance(response.json()["detail"], list)
        assert response.json()["detail"][0]["loc"] == ["body", "dose"]
        assert "input" not in response.json()["detail"][0]


# All requests use independent original keys unless explicitly replaying one.

ZONE_CASES = [
    ("America/New_York", "2026-09-08T00:30:00+00:00", "2026-09-07", True),
    ("Pacific/Auckland", "2026-09-07T12:30:00+00:00", "2026-09-07", False),
    ("Europe/London", "2026-03-28T23:30:00+00:00", "2026-03-28", True),
    ("Europe/London", "2026-03-29T23:30:00+00:00", "2026-03-29", False),
    ("Europe/London", "2026-10-24T23:30:00+00:00", "2026-10-24", False),
    ("Europe/London", "2026-10-25T00:30:00+00:00", "2026-10-25", True),
    ("Europe/London", "2026-10-25T01:30:00+00:00", "2026-10-25", True),
    ("Asia/Kathmandu", "2026-09-07T18:14:00+00:00", "2026-09-07", True),
    ("Asia/Kathmandu", "2026-09-07T18:15:00+00:00", "2026-09-07", False),
]


def test_name_normalization_is_exact():
    from app.services.supplement import normalize_regimen_name

    assert normalize_regimen_name("  Ｒａｍｉｐｒｉｌ  ") == "ramipril"
    assert normalize_regimen_name("Straße  TABLET") == normalize_regimen_name("STRASSE tablet")
    for left, right in [
        ("Drug-A", "Drug A"),
        ("café", "cafe"),
        ("Drug 5", "Drug 10"),
        ("Drug", "Other"),
    ]:
        assert normalize_regimen_name(left) != normalize_regimen_name(right)


async def test_normalized_name_reviews_another_strength(creation_case):
    case = creation_case
    existing = await case.create()
    before = await case.counts()
    proposed = case.body(name="  Ｒａｍｉｐｒｉｌ  ", dose=10)
    refused = await case.client.post(
        case.url, json=proposed, headers=case.auth("duplicate-review-key")
    )
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "regimen_duplicate_review_required"
    assert [r["id"] for r in detail["candidates"]] == [existing["id"]]
    assert detail["candidates"][0]["dose"] == 5
    assert await case.counts() == before
    confirmed = {**proposed, "confirm_duplicate": True, "review_version": detail["review_version"]}
    accepted = await case.client.post(
        case.url, json=confirmed, headers=case.auth("duplicate-review-key")
    )
    assert accepted.status_code == 201, accepted.text
    replay = await case.client.post(
        case.url, json=confirmed, headers=case.auth("duplicate-review-key")
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == accepted.json()["id"]
    assert (await case.counts())[0] == 2
    assert "_creation_request" not in accepted.text


async def test_same_key_changed_amount_is_not_id_only_success(creation_case):
    case = creation_case
    await case.client.post(case.url, json=case.body(), headers=case.auth("same-create-key"))
    changed = await case.client.post(
        case.url, json=case.body(dose=10), headers=case.auth("same-create-key")
    )
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "regimen_intent_changed"
    assert (await case.counts())[0] == 1


async def _own_catalogue(case) -> list[dict]:
    rows = await case.client.get(
        f"/families/{case.family_id}/supplement-catalog", headers=case.auth()
    )
    assert rows.status_code == 200, rows.text
    return [
        {k: row[k] for k in ("kind", "name", "default_dose", "default_unit", "form", "category")}
        for row in rows.json()
        if row["is_custom"]
    ]


async def test_the_catalogue_item_is_stored_with_the_entry_it_came_from(creation_case):
    case = creation_case
    await case.create()
    assert await _own_catalogue(case) == []
    # The first try stops at the duplicate review: nothing is stored, the catalogue included.
    refused = await case.client.post(
        case.url, json=case.body(save_to_catalog=True), headers=case.auth("catalogue-key")
    )
    assert refused.status_code == 409
    assert await _own_catalogue(case) == []
    corrected = case.body(
        name="Lisinopril", dose=10, dose_unit=" mg ", form="tablet", save_to_catalog=True
    )
    for _ in range(2):  # the second is a retry after a lost answer
        added = await case.client.post(case.url, json=corrected, headers=case.auth("catalogue-key"))
        assert added.status_code == 201, added.text
    assert await _own_catalogue(case) == [
        {
            "kind": "medication",
            "name": "Lisinopril",
            "default_dose": 10,
            "default_unit": "mg",
            "form": "tablet",
            "category": "ace_inhibitor",
        }
    ]


async def test_a_private_item_leaves_no_copy_in_the_familys_catalogue(creation_case):
    case = creation_case
    added = await case.client.post(
        case.url,
        json=case.body(name="Lisinopril", exclude_from_processing=True, save_to_catalog=True),
        headers=case.auth("private-catalogue-key"),
    )
    assert added.status_code == 201, added.text
    assert await _own_catalogue(case) == []


async def test_an_item_turned_private_takes_its_copy_out_of_the_catalogue(creation_case):
    case = creation_case
    for name in ("Lisinopril", "Metformin"):
        added = await case.client.post(
            case.url,
            json=case.body(name=name, save_to_catalog=True),
            headers=case.auth(f"copy-{name}"),
        )
        assert added.status_code == 201, added.text
        if name == "Lisinopril":
            item = added.json()["id"]
    # Renamed first: the copy still has the name the item was added under.
    for n, change in enumerate(({"name": "Lisinopril 10"}, {"exclude_from_processing": True})):
        edited = await case.client.patch(
            f"{case.url}/{item}", json=change, headers=case.auth(f"turned-private-{n}")
        )
        assert edited.status_code == 200, edited.text
    assert [row["name"] for row in await _own_catalogue(case)] == ["Metformin"]


def test_an_unticked_catalogue_box_leaves_the_stored_intent_as_it_was():
    from app.schemas import SupplementCreate
    from app.services.supplement import _create_intent

    req = SupplementCreate(member_id=uuid.uuid4(), name="Lisinopril")
    assert not {"save_to_catalog", "supply"} & _create_intent(req).keys()
    ticked = req.model_copy(update={"save_to_catalog": True})
    assert _create_intent(ticked)["save_to_catalog"] is True


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize(("zone", "instant", "end", "included"), ZONE_CASES)
async def test_candidate_course_expiry_uses_each_schedule_day(
    creation_case, monkeypatch, restart, zone, instant, end, included
):
    import app.api.supplement as route

    case = creation_case
    target = None
    if restart:
        target = await case.create(name="Stopped target")
        assert (
            await case.client.patch(
                f"{case.url}/{target['id']}",
                json={"active": False, "name": "Ramipril"},
                headers=case.auth(),
            )
        ).status_code == 200
    end_day = datetime.date.fromisoformat(end)
    start = (end_day - datetime.timedelta(days=1)).isoformat()
    existing = await case.create(
        is_course=True,
        started_on=start,
        ended_on=end,
        schedule={
            "pattern": "daily",
            "slots": [{"time": "08:00"}],
            "tz": zone,
            "anchor_date": start,
            "remind": False,
        },
    )
    monkeypatch.setattr(route, "_now", lambda: datetime.datetime.fromisoformat(instant))
    before = await case.counts()
    response = await case.client.request(
        "PATCH" if restart else "POST",
        f"{case.url}/{target['id']}" if restart else case.url,
        json={"active": True} if restart else case.body(dose=10),
        headers=case.auth("zone-create-key"),
    )
    assert response.status_code == (409 if included else 200 if restart else 201), response.text
    if included:
        assert [r["id"] for r in response.json()["detail"]["candidates"]] == [existing["id"]]
        assert await case.counts() == before


async def test_review_expires_at_candidate_local_midnight(creation_case, monkeypatch):
    import app.api.supplement as route

    case = creation_case
    await case.create(
        is_course=True,
        ended_on="2026-09-07",
        schedule={
            "pattern": "daily",
            "slots": [{"time": "08:00"}],
            "tz": "Asia/Kathmandu",
            "remind": False,
        },
    )
    monkeypatch.setattr(
        route, "_now", lambda: datetime.datetime(2026, 9, 7, 18, 14, tzinfo=datetime.UTC)
    )
    review = await case.client.post(
        case.url, json=case.body(dose=10), headers=case.auth("midnight-review-key")
    )
    assert review.status_code == 409
    before = await case.counts()
    monkeypatch.setattr(
        route, "_now", lambda: datetime.datetime(2026, 9, 7, 18, 15, tzinfo=datetime.UTC)
    )
    confirmed = {
        **case.body(dose=10),
        "confirm_duplicate": True,
        "review_version": review.json()["detail"]["review_version"],
    }
    stale = await case.client.post(
        case.url, json=confirmed, headers=case.auth("midnight-review-key")
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    assert stale.json()["detail"]["candidates"] == []
    assert await case.counts() == before
    confirmed["review_version"] = stale.json()["detail"]["review_version"]
    assert (
        await case.client.post(case.url, json=confirmed, headers=case.auth("midnight-review-key"))
    ).status_code == 201


@pytest.mark.parametrize(
    "change",
    [
        {"dose": 10},
        {"dose_unit": "g"},
        {"name": "Different"},
        {"kind": "supplement", "supplement_class": "other"},
        {"is_course": True, "ended_on": "2026-10-01"},
        {"exclude_from_processing": True},
        {"schedule": {"pattern": "as_needed"}},
        {"brand": "Fictional"},
        {"started_on": "2026-09-08"},
    ],
)
async def test_review_version_binds_intent(creation_case, change):
    case = creation_case
    await case.create()
    review = await case.client.post(case.url, json=case.body(), headers=case.auth())
    assert review.status_code == 409
    before = await case.counts()
    changed = await case.client.post(
        case.url,
        json={
            **case.body(**change),
            "confirm_duplicate": True,
            "review_version": review.json()["detail"]["review_version"],
        },
        headers=case.auth("changed-review-key"),
    )
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    assert await case.counts() == before


@pytest.mark.parametrize(
    "mutation", ["rename", "dose", "stop", "delete", "add", "tamper", "missing", "rotate"]
)
async def test_review_version_binds_candidate_revisions(creation_case, mutation):
    case = creation_case
    existing = await case.create()
    review = await case.client.post(case.url, json=case.body(dose=10), headers=case.auth())
    assert review.status_code == 409
    version = review.json()["detail"]["review_version"]
    if mutation in {"rename", "dose", "stop"}:
        body = (
            {"name": "Renamed"}
            if mutation == "rename"
            else {"dose": 7}
            if mutation == "dose"
            else {"active": False}
        )
        assert (
            await case.client.patch(f"{case.url}/{existing['id']}", json=body, headers=case.auth())
        ).status_code == 200
    elif mutation == "delete":
        assert (
            await case.client.delete(f"{case.url}/{existing['id']}", headers=case.auth())
        ).status_code == 204
    elif mutation == "add":
        assert (
            await case.client.post(
                case.url,
                json={**case.body(dose=10), "confirm_duplicate": True, "review_version": version},
                headers=case.auth("another-create-key"),
            )
        ).status_code == 201
    elif mutation == "rotate":
        from tests.key_change_helpers import change_family_keys

        async with db.SessionLocal() as session:
            await change_family_keys(session, uuid.UUID(case.family_id), Principal.worker("test"))
            await session.commit()
    else:
        version = "tampered" if mutation == "tamper" else None
    before = await case.counts()
    stale = await case.client.post(
        case.url,
        json={**case.body(dose=10), "confirm_duplicate": True, "review_version": version},
        headers=case.auth("stale-review-key"),
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    assert await case.counts() == before


async def test_same_key_replay_precedes_new_duplicate_scan(creation_case, monkeypatch):
    import app.api.supplement as route

    case = creation_case
    original = await case.client.post(
        case.url, json=case.body(), headers=case.auth("immutable-create-key")
    )
    ident = original.json()["id"]
    for changes in ({"name": "Renamed", "dose": 7}, {"active": False}):
        assert (
            await case.client.patch(f"{case.url}/{ident}", json=changes, headers=case.auth())
        ).status_code == 200
        before = await case.counts()
        published = AsyncMock()
        monkeypatch.setattr(route, "publish_change", published)
        replay = await case.client.post(
            case.url, json=case.body(), headers=case.auth("immutable-create-key")
        )
        assert replay.status_code == 201
        assert replay.json()["id"] == ident
        assert replay.json()["name"] == "Renamed"
        assert await case.counts() == before
        published.assert_not_awaited()
    assert (await case.client.delete(f"{case.url}/{ident}", headers=case.auth())).status_code == 204
    deleted = await case.client.post(
        case.url, json=case.body(), headers=case.auth("immutable-create-key")
    )
    assert deleted.status_code == 404


@pytest.mark.parametrize("ended_course", [False, True])
async def test_restart_reviews_before_any_period_or_reminder_change(creation_case, ended_course):
    case = creation_case
    course = {"is_course": True, "started_on": "2026-09-01", "ended_on": "2026-09-06"}
    target = await case.create(name="Target", **(course if ended_course else {}))
    edit = {"name": "Ramipril"}
    if not ended_course:
        edit["active"] = False
    assert (
        await case.client.patch(f"{case.url}/{target['id']}", json=edit, headers=case.auth())
    ).status_code == 200
    await case.create()
    before = await case.counts()
    response = await case.client.patch(
        f"{case.url}/{target['id']}", json={"active": True}, headers=case.auth()
    )
    assert response.status_code == 409
    assert await case.counts() == before
    body = {
        "active": True,
        "confirm_duplicate": True,
        "review_version": response.json()["detail"]["review_version"],
    }
    accepted = await case.client.patch(f"{case.url}/{target['id']}", json=body, headers=case.auth())
    assert accepted.status_code == 200, accepted.text
    assert len(accepted.json()["spans"]) == 2
    counts = await case.counts()
    repeated = await case.client.patch(f"{case.url}/{target['id']}", json=body, headers=case.auth())
    assert repeated.status_code == 200
    assert await case.counts() == counts


async def test_candidate_scope_and_course_end(creation_case):
    case = creation_case
    # Each ineligible shape is inserted through normal APIs; no fuzzy identity shortcuts.
    stopped = await case.create()
    assert (
        await case.client.patch(
            f"{case.url}/{stopped['id']}", json={"active": False}, headers=case.auth()
        )
    ).status_code == 200
    await case.create(is_course=True, started_on="2026-09-01", ended_on="2026-09-06")
    await case.create(kind="supplement", supplement_class="other")
    other_person = await case.client.post(
        f"/families/{case.family_id}/members",
        json={"display_name": "Other person"},
        headers=case.auth(),
    )
    await case.create(member_id=other_person.json()["id"])
    unit = await legacy_create_unit(
        case.client,
        "/units",
        json={"name": "Other unit", "password": "correct horse battery staple"},
        headers=case.auth(),
    )
    people = (
        await case.client.get(f"/families/{unit.json()['id']}/members", headers=case.auth())
    ).json()
    assert (
        await case.client.post(
            f"/families/{unit.json()['id']}/supplements",
            json=case.body(member_id=people[0]["id"]),
            headers=case.auth(),
        )
    ).status_code == 201
    included = await case.create(is_course=True, started_on="2026-09-07", ended_on="2026-09-07")
    response = await case.client.post(case.url, json=case.body(dose=10), headers=case.auth())
    assert response.status_code == 409
    assert [r["id"] for r in response.json()["detail"]["candidates"]] == [included["id"]]


async def test_candidate_scan_captures_one_instant(creation_case, monkeypatch):
    import app.api.supplement as route
    from app.services.supplement import decrypt_payload

    case = creation_case
    template = await case.create(name="Not a match")
    # A real encrypted fixture with ordered UUIDs puts the sole match after the first page.
    async with db.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(template["id"]))
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            payload = decrypt_payload(cipher, row)
            for n in range(1, 103):
                seeded = Supplement(
                    id=uuid.UUID(int=n),
                    family_id=row.family_id,
                    member_id=row.member_id,
                    kind=row.kind,
                    active=True,
                    frequency="daily",
                    schedule={
                        "pattern": "daily",
                        "slots": [{"time": "08:00"}],
                        "tz": "Asia/Kathmandu",
                        "anchor_date": "2026-09-07",
                        "remind": False,
                    },
                    is_course=True,
                    started_on=datetime.date(2026, 9, 7),
                    ended_on=datetime.date(2026, 9, 7),
                    payload_ciphertext=b"",
                )
                seeded.payload_ciphertext = cipher.encrypt_str(
                    json.dumps({**payload, "name": "Ramipril" if n == 102 else f"Unrelated {n}"}),
                    context=seeded.aad_context("payload_ciphertext"),
                )
                session.add(seeded)
        await session.commit()
    calls = []

    def now():
        calls.append(True)
        return datetime.datetime(2026, 9, 7, 18, 14 if len(calls) == 1 else 15, tzinfo=datetime.UTC)

    monkeypatch.setattr(route, "_now", now)
    response = await case.client.post(case.url, json=case.body(), headers=case.auth())
    assert response.status_code == 409
    assert [r["id"] for r in response.json()["detail"]["candidates"]] == [str(uuid.UUID(int=102))]
    assert len(calls) == 1


@pytest.mark.parametrize("expired", [False, True])
async def test_zoneless_candidate_preserves_server_local_fallback(
    creation_case, monkeypatch, expired
):
    import app.api.supplement as route

    case = creation_case
    at = datetime.datetime(
        2026, 9, 7, 23, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=-4))
    )
    day = at.astimezone().date()
    end = day - datetime.timedelta(days=int(expired))
    await case.create(is_course=True, ended_on=end.isoformat())
    monkeypatch.setattr(route, "_now", lambda: at)
    result = await case.client.post(case.url, json=case.body(dose=10), headers=case.auth())
    assert result.status_code == (201 if expired else 409)


async def test_old_receipt_without_snapshot_uses_original_start(creation_case):
    case = creation_case
    body = case.body()
    body.pop("started_on")
    original = await case.client.post(case.url, json=body, headers=case.auth("legacy-create-key"))
    assert original.status_code == 201
    async with db.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(original.json()["id"]))
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            from app.services.supplement import decrypt_payload

            payload = decrypt_payload(cipher, row)
            payload.pop("_creation_request", None)
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    replay = await case.client.post(case.url, json=body, headers=case.auth("legacy-create-key"))
    assert replay.status_code == 201, replay.text
    conflict = await case.client.post(
        case.url, json={**body, "dose": 10}, headers=case.auth("legacy-create-key")
    )
    assert conflict.status_code == 409


async def test_private_duplicate_candidates_require_direct_authority(creation_case):
    case = creation_case
    private = await case.create(exclude_from_processing=True)
    response = await case.client.post(case.url, json=case.body(dose=10), headers=case.auth())
    assert response.status_code == 409
    assert response.json()["detail"]["candidates"][0]["id"] == private["id"]
    from tests.test_supplements import _context

    token, _, _ = await _context(case.client, "foreign-creation@example.com")
    denied = await case.client.post(
        case.url, json=case.body(), headers={"Authorization": f"Bearer {token}"}
    )
    assert denied.status_code == 403
    assert "review_version" not in denied.text


async def test_membership_is_rechecked_after_waiting_for_lock(creation_case, monkeypatch):
    import app.api.supplement as route
    from app.models.family import Membership, Role

    case = creation_case
    real = route.acquire_family_crypto_lock

    async def revoked(session, family_id, **kwargs):
        await real(session, family_id, **kwargs)
        # Model the winner committing a demotion while this request awaited its lock.
        from sqlalchemy import update

        await session.execute(
            update(Membership).where(Membership.family_id == family_id).values(role=Role.viewer)
        )
        await session.flush()

    monkeypatch.setattr(route, "acquire_family_crypto_lock", revoked)
    response = await case.client.post(
        case.url, json=case.body(), headers=case.auth("revoked-create-key")
    )
    assert response.status_code == 403
    assert (await case.counts())[0] == 0


async def test_same_key_compares_every_original_request_field(creation_case, monkeypatch):
    import app.api.supplement as route

    case = creation_case
    body = case.body()
    body.pop("started_on")
    first = await case.client.post(case.url, json=body, headers=case.auth("all-intent-fields-key"))
    assert first.status_code == 201
    before = await case.counts()
    person = await case.client.post(
        f"/families/{case.family_id}/members",
        json={"display_name": "Another person"},
        headers=case.auth(),
    )
    assert person.status_code == 201
    changes = [
        {"member_id": person.json()["id"]},
        {"name": "Other"},
        {"dose": 10},
        {"dose_unit": "g"},
        {"brand": "Fictional"},
        {"form": "tablet"},
        {"timing": "morning"},
        {"intake_timing": "with_food"},
        {"route": "oral"},
        {"prescriber": "Fictional clinic"},
        {"source_url": "https://example.com/medicine"},
        {"notes": "New"},
        {"storage": "Cool"},
        {"nutrients": {"iron": 1}},
        {"supplement_class": "other"},
        {"unii_code": "fictional"},
        {"unii_display": "Fictional"},
        {"exclude_from_processing": True},
        {"frequency": "weekly"},
        {"schedule": {"pattern": "as_needed"}},
        {"is_course": True},
        {"started_on": "2026-09-08"},
        {"ended_on": "2026-09-08"},
        {"reminder_times": ["08:00"]},
        {"reminder_days_before": 1},
        {"kind": "supplement", "supplement_class": "other"},
    ]
    for change in changes:
        response = await case.client.post(
            case.url, json={**body, **change}, headers=case.auth("all-intent-fields-key")
        )
        assert response.status_code == 409, (change, response.text)
        assert response.json()["detail"]["code"] == "regimen_intent_changed"
    monkeypatch.setattr(route, "_now", lambda: datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC))
    replay = await case.client.post(case.url, json=body, headers=case.auth("all-intent-fields-key"))
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]
    assert await case.counts() == before


async def test_review_binds_person_actor_family_operation_and_target(creation_case):
    case = creation_case
    stopped = await case.create(name="Stopped")
    assert (
        await case.client.patch(
            f"{case.url}/{stopped['id']}",
            json={"active": False, "name": "Ramipril"},
            headers=case.auth(),
        )
    ).status_code == 200
    await case.create()
    refusal = await case.client.post(case.url, json=case.body(), headers=case.auth())
    assert refusal.status_code == 409
    version = refusal.json()["detail"]["review_version"]
    restart = await case.client.patch(
        f"{case.url}/{stopped['id']}",
        json={"active": True, "confirm_duplicate": True, "review_version": version},
        headers=case.auth(),
    )
    assert restart.status_code == 409
    assert restart.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    person = await case.client.post(
        f"/families/{case.family_id}/members",
        json={"display_name": "Other person"},
        headers=case.auth(),
    )
    other = await case.client.post(
        case.url,
        json={
            **case.body(member_id=person.json()["id"]),
            "confirm_duplicate": True,
            "review_version": version,
        },
        headers=case.auth(),
    )
    assert other.status_code == 409
    assert other.json()["detail"]["candidates"] == []
    from tests.test_supplements import _context

    token, fid, mid = await _context(case.client, "foreign-review@example.com")
    foreign = await case.client.post(
        f"/families/{fid}/supplements",
        json={**case.body(member_id=mid), "confirm_duplicate": True, "review_version": version},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert foreign.status_code == 409
    assert foreign.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    # The same family and clinical intent still cannot reuse another actor's review.
    from app.models.family import FamilyMember, Membership, Role

    async with db.SessionLocal() as session:
        foreign_person = await session.get(FamilyMember, uuid.UUID(mid))
        session.add(
            Membership(
                family_id=uuid.UUID(case.family_id),
                user_id=foreign_person.user_id,
                role=Role.member,
            )
        )
        await session.commit()
    actor = await case.client.post(
        case.url,
        json={**case.body(), "confirm_duplicate": True, "review_version": version},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert actor.status_code == 409
    assert actor.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    second_target = await case.create(name="Other stopped target")
    assert (
        await case.client.patch(
            f"{case.url}/{second_target['id']}",
            json={"active": False, "name": "Ramipril"},
            headers=case.auth(),
        )
    ).status_code == 200
    target = await case.client.patch(
        f"{case.url}/{second_target['id']}",
        json={
            "active": True,
            "confirm_duplicate": True,
            "review_version": restart.json()["detail"]["review_version"],
        },
        headers=case.auth(),
    )
    assert target.status_code == 409
    assert target.json()["detail"]["code"] == "regimen_duplicate_review_changed"


@pytest.mark.parametrize("changes", [{"ended_on": "2026-09-20"}, {"is_course": False}])
async def test_finished_course_becoming_live_opens_new_period(creation_case, changes):
    case = creation_case
    row = await case.create(is_course=True, ended_on="2026-09-06", started_on="2026-09-01")
    response = await case.client.patch(f"{case.url}/{row['id']}", json=changes, headers=case.auth())
    assert response.status_code == 200
    assert response.json()["spans"] == [
        {"started_on": "2026-09-01", "ended_on": "2026-09-06"},
        {"started_on": "2026-09-07", "ended_on": changes.get("ended_on")},
    ]


@pytest.mark.parametrize(("zone", "instant", "end", "included"), ZONE_CASES)
async def test_restart_target_uses_its_own_course_day(
    creation_case, monkeypatch, zone, instant, end, included
):
    import app.api.supplement as route

    case = creation_case
    start = (datetime.date.fromisoformat(end) - datetime.timedelta(days=1)).isoformat()
    target = await case.create(
        is_course=True,
        started_on=start,
        ended_on=end,
        schedule={
            "pattern": "daily",
            "slots": [{"time": "08:00"}],
            "tz": zone,
            "anchor_date": start,
            "remind": False,
        },
    )
    other = await case.create(name="Other live medicine")
    assert (
        await case.client.patch(
            f"{case.url}/{other['id']}", json={"name": "Ramipril"}, headers=case.auth()
        )
    ).status_code == 200
    monkeypatch.setattr(route, "_now", lambda: datetime.datetime.fromisoformat(instant))
    before = await case.counts()
    response = await case.client.patch(
        f"{case.url}/{target['id']}", json={"active": True}, headers=case.auth()
    )
    # Already-live targets are ordinary edits; an expired course is a new activation.
    assert response.status_code == (200 if included else 409), response.text
    if not included:
        assert response.json()["detail"]["candidates"][0]["id"] == other["id"]
        assert await case.counts() == before


async def test_old_receipt_compares_legacy_schedule_and_derived_class(creation_case):
    from app.services.supplement import decrypt_payload

    case = creation_case
    body = case.body(reminder_times=["08:00"])
    body.pop("started_on")
    body.pop("supplement_class")
    first = await case.client.post(
        case.url, json=body, headers=case.auth("legacy-scheduled-receipt")
    )
    assert first.status_code == 201
    async with db.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(first.json()["id"]))
        async with open_family_cipher(
            session, row.family_id, Principal.worker("test"), reason=AUDIT_FIXED_REASON
        ) as cipher:
            payload = decrypt_payload(cipher, row)
            payload.pop("_creation_request")
            payload.pop("supplement_class", None)
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
        row.schedule = None
        await session.commit()
    response = await case.client.post(
        case.url, json=body, headers=case.auth("legacy-scheduled-receipt")
    )
    assert response.status_code == 201, response.text
    assert response.json()["id"] == first.json()["id"]


@pytest.mark.parametrize("denial", ["viewer", "removed", "demo"])
@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_duplicate_review_keeps_ordinary_write_denials(
    creation_case, monkeypatch, denial, method
):
    import app.services.supplement as service
    from app.models.family import Membership, Role
    from app.models.user import User

    case = creation_case
    await case.create(exclude_from_processing=True)
    stopped = await case.create(name="Stopped target")
    assert (
        await case.client.patch(
            f"{case.url}/{stopped['id']}",
            json={"active": False, "name": "Ramipril"},
            headers=case.auth(),
        )
    ).status_code == 200
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(Membership.family_id == uuid.UUID(case.family_id))
        )
        if denial == "removed":
            await session.delete(membership)
        elif denial == "viewer":
            membership.role = Role.viewer
        else:
            user = await session.get(User, membership.user_id)
            user.is_demo = True
        await session.commit()
    before = await case.counts()

    def forbidden_decrypt(*args, **kwargs):
        pytest.fail("a refused writer decrypted a duplicate candidate")

    monkeypatch.setattr(service, "decrypt_payload", forbidden_decrypt)
    response = await case.client.request(
        method,
        case.url if method == "POST" else f"{case.url}/{stopped['id']}",
        json=case.body() if method == "POST" else {"active": True},
        headers=case.auth("denied-duplicate-review"),
    )
    assert response.status_code == 403, response.text
    assert "review_version" not in response.text
    assert "Ramipril" not in response.text
    assert await case.counts() == before
