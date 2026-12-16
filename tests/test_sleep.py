"""Sleep entries: edit (PATCH), duplicate-night conflict, and input validation.

Covers the sleep UX priorities:

* a logged night can be edited in place (there was no update endpoint at all,
  so "edit" meant delete-and-retype, which destroyed the encrypted journal text).
* one night per person: a second POST for the same ``night_of`` conflicts
  instead of silently creating a second row that every average double-weights.
* nonsense nights (reversed/equal times, latency longer than the night, a
  future date, a 25-hour span, an unbounded journal) are rejected rather than stored
  and then charted.
"""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance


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


def _day(offset: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset)).isoformat()


def _night(member_id: str, *, offset: int = 0, **over) -> dict:
    """A well-formed 8-hour night: 23:00 → 07:00 across the ``night_of`` boundary."""
    night = datetime.date.today() + datetime.timedelta(days=offset)
    prev = night - datetime.timedelta(days=1)
    body = {
        "member_id": member_id,
        "night_of": night.isoformat(),
        "sleep_start": f"{prev.isoformat()}T23:00:00+00:00",
        "sleep_end": f"{night.isoformat()}T07:00:00+00:00",
        "quality": 4,
        "latency_min": 15,
        "awakenings": 1,
        "nocturia": 0,
        "journal": "Slept well.",
    }
    body.update(over)
    return body


# --------------------------------------------------------------------------- edit


async def test_patch_updates_payload_in_place(client):
    """Editing a night keeps its identity — same row, same id, new values."""
    token, unit, me = await _ctx(client, "sleep-patch@example.com")
    h = _auth(token)
    created = (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).json()

    r = await client.patch(
        f"/families/{unit}/sleep-entries/{created['id']}", json={"quality": 2}, headers=h
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == created["id"], "editing must not mint a new entry"
    assert body["quality"] == 2

    nights = (
        await client.get(f"/families/{unit}/sleep-entries", params={"member_id": me}, headers=h)
    ).json()
    assert len(nights) == 1, "an edit must not leave a second row behind"
    assert nights[0]["quality"] == 2


async def test_patch_preserves_untouched_fields(client):
    """A partial edit rewrites the encrypted blob — everything not sent must survive it."""
    token, unit, me = await _ctx(client, "sleep-preserve@example.com")
    h = _auth(token)
    created = (
        await client.post(
            f"/families/{unit}/sleep-entries",
            json=_night(me, journal="Late coffee at 4pm."),
            headers=h,
        )
    ).json()

    body = (
        await client.patch(
            f"/families/{unit}/sleep-entries/{created['id']}", json={"awakenings": 3}, headers=h
        )
    ).json()
    assert body["awakenings"] == 3
    assert body["journal"] == "Late coffee at 4pm."
    assert body["quality"] == created["quality"]
    assert body["latency_min"] == created["latency_min"]
    assert body["sleep_start"] == created["sleep_start"]
    assert body["duration_min"] == created["duration_min"]


async def test_patch_can_clear_a_field_explicitly(client):
    """An explicit null clears; an omitted key does not (exclude_unset semantics)."""
    token, unit, me = await _ctx(client, "sleep-clear@example.com")
    h = _auth(token)
    created = (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).json()
    body = (
        await client.patch(
            f"/families/{unit}/sleep-entries/{created['id']}", json={"journal": None}, headers=h
        )
    ).json()
    assert body["journal"] is None
    assert body["quality"] == 4, "clearing one field must not clear the others"


async def test_patch_times_change_in_bed_without_inventing_asleep(client):
    """Moving a recorded interval never establishes an asleep total."""
    token, unit, me = await _ctx(client, "sleep-rederive@example.com")
    h = _auth(token)
    created = (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).json()
    assert created["duration_min"] is None
    assert created["in_bed_min"] == 480

    night = datetime.date.today()
    body = (
        await client.patch(
            f"/families/{unit}/sleep-entries/{created['id']}",
            json={"sleep_end": f"{night.isoformat()}T06:00:00+00:00"},
            headers=h,
        )
    ).json()
    assert body["duration_min"] is None
    assert body["in_bed_min"] == 420


async def test_patch_validates_the_merged_night_not_just_the_patch(client):
    """Editing the wake time to before the (unchanged) bedtime is rejected."""
    token, unit, me = await _ctx(client, "sleep-merged@example.com")
    h = _auth(token)
    created = (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).json()
    prev = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    r = await client.patch(
        f"/families/{unit}/sleep-entries/{created['id']}",
        json={"sleep_end": f"{prev}T22:00:00+00:00"},
        headers=h,
    )
    assert r.status_code == 422, r.text


async def test_patch_cross_family_is_404(client):
    """Path family_id is authoritative — an entry id from another unit must not resolve."""
    token_a, unit_a, me_a = await _ctx(client, "sleep-owner@example.com")
    token_b, unit_b, _ = await _ctx(client, "sleep-other@example.com")
    created = (
        await client.post(
            f"/families/{unit_a}/sleep-entries", json=_night(me_a), headers=_auth(token_a)
        )
    ).json()

    r = await client.patch(
        f"/families/{unit_b}/sleep-entries/{created['id']}",
        json={"quality": 1},
        headers=_auth(token_b),
    )
    assert r.status_code == 404, r.text

    still = (
        await client.get(
            f"/families/{unit_a}/sleep-entries",
            params={"member_id": me_a},
            headers=_auth(token_a),
        )
    ).json()
    assert still[0]["quality"] == 4, "a cross-family PATCH must not have written anything"


async def test_patch_unknown_entry_is_404(client):
    token, unit, _ = await _ctx(client, "sleep-missing@example.com")
    r = await client.patch(
        f"/families/{unit}/sleep-entries/00000000-0000-0000-0000-000000000000",
        json={"quality": 3},
        headers=_auth(token),
    )
    assert r.status_code == 404


# ----------------------------------------------------------------- one night per person


async def test_duplicate_night_conflicts(client):
    """A second POST for a night already logged must not create a second row."""
    token, unit, me = await _ctx(client, "sleep-dupe@example.com")
    h = _auth(token)
    first = (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).json()

    r = await client.post(f"/families/{unit}/sleep-entries", json=_night(me, quality=1), headers=h)
    assert r.status_code == 409, r.text
    assert first["id"] in r.text, "the conflict must name the entry to edit instead"

    nights = (
        await client.get(f"/families/{unit}/sleep-entries", params={"member_id": me}, headers=h)
    ).json()
    assert len(nights) == 1
    assert nights[0]["quality"] == 4, "the original night must be left untouched"


async def test_same_night_different_people_is_allowed(client):
    """The constraint is per person, not per unit — two members share a calendar night."""
    token, unit, me = await _ctx(client, "sleep-two-people@example.com")
    h = _auth(token)
    other = (
        await client.post(f"/families/{unit}/members", json={"display_name": "Partner"}, headers=h)
    ).json()["id"]

    assert (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).status_code == 201
    assert (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(other), headers=h)
    ).status_code == 201


async def test_relogging_after_delete_is_allowed(client):
    """The constraint must not outlive the row it guarded."""
    token, unit, me = await _ctx(client, "sleep-redo@example.com")
    h = _auth(token)
    created = (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).json()
    assert (
        await client.delete(f"/families/{unit}/sleep-entries/{created['id']}", headers=h)
    ).status_code == 204
    assert (
        await client.post(f"/families/{unit}/sleep-entries", json=_night(me), headers=h)
    ).status_code == 201


# ------------------------------------------------------------------- input validation


async def test_rejects_reversed_times(client):
    """Waking before going to bed used to clamp to a silent 0-minute night."""
    token, unit, me = await _ctx(client, "sleep-reversed@example.com")
    night = datetime.date.today().isoformat()
    prev = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(
            me,
            sleep_start=f"{night}T07:00:00+00:00",
            sleep_end=f"{prev}T23:00:00+00:00",
            latency_min=None,
        ),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_rejects_equal_times(client):
    """Identical bed and wake times are a typo, not a zero-length night."""
    token, unit, me = await _ctx(client, "sleep-equal@example.com")
    night = datetime.date.today().isoformat()
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(
            me,
            sleep_start=f"{night}T23:00:00+00:00",
            sleep_end=f"{night}T23:00:00+00:00",
            latency_min=None,
        ),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_rejects_span_over_24h(client):
    """The derived duration bypassed the schema's own ge=0/le=1440 bound."""
    token, unit, me = await _ctx(client, "sleep-longspan@example.com")
    night = datetime.date.today()
    start = night - datetime.timedelta(days=2)
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(
            me,
            sleep_start=f"{start.isoformat()}T23:00:00+00:00",
            sleep_end=f"{night.isoformat()}T07:00:00+00:00",
            latency_min=None,
        ),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_rejects_latency_longer_than_the_night(client):
    """600 minutes to fall asleep in an 8-hour night flipped the page's headline verdict."""
    token, unit, me = await _ctx(client, "sleep-latency@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(me, latency_min=600),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_rejects_latency_longer_than_an_entered_duration(client):
    """Without bed and wake times the entered total is the night: the clients refuse a
    longer latency in both modes, and the server keeps the same rule."""
    token, unit, me = await _ctx(client, "sleep-latency-duration@example.com")
    root, h = f"/families/{unit}/sleep-entries", _auth(token)
    bad = _night(me, sleep_start=None, sleep_end=None, duration_min=480, latency_min=481)
    r = await client.post(root, json=bad, headers=h)
    assert r.status_code == 422, r.text
    assert "longer than the night itself" in r.text
    ok = _night(me, sleep_start=None, sleep_end=None, duration_min=480, latency_min=480)
    r = await client.post(root, json=ok, headers=h)
    assert r.status_code == 201, r.text


async def test_rejects_future_night(client):
    """Only the web date picker blocked this, client-side; mobile did not."""
    token, unit, me = await _ctx(client, "sleep-future@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries", json=_night(me, offset=3), headers=_auth(token)
    )
    assert r.status_code == 422, r.text


async def test_tonight_is_not_in_the_future(client):
    """Guard the off-by-one: the night you woke up this morning is today."""
    token, unit, me = await _ctx(client, "sleep-today@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries", json=_night(me, offset=0), headers=_auth(token)
    )
    assert r.status_code == 201, r.text


async def test_naive_and_aware_mix_does_not_500(client):
    """Mixing a naive and an aware timestamp raised an uncaught TypeError in the
    duration derivation. It must be normalised, then judged on its merits."""
    token, unit, me = await _ctx(client, "sleep-mixedtz@example.com")
    night = datetime.date.today()
    prev = night - datetime.timedelta(days=1)
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(
            me,
            sleep_start=f"{prev.isoformat()}T23:00:00",  # naive
            sleep_end=f"{night.isoformat()}T07:00:00+00:00",  # aware
        ),
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["duration_min"] is None
    assert r.json()["in_bed_min"] == 480


async def test_naive_and_aware_mix_still_validates(client):
    token, unit, me = await _ctx(client, "sleep-mixedtz-bad@example.com")
    night = datetime.date.today()
    prev = night - datetime.timedelta(days=1)
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(
            me,
            sleep_start=f"{night.isoformat()}T07:00:00",  # naive, later
            sleep_end=f"{prev.isoformat()}T23:00:00+00:00",  # aware, earlier
            latency_min=None,
        ),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_journal_is_length_bounded(client):
    """``journal`` had no ceiling, and is decrypted on every list call in the window."""
    token, unit, me = await _ctx(client, "sleep-journal@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(me, journal="x" * 10_001),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_tz_offset_round_trips(client):
    """The offset the clock times were entered in rides the encrypted payload, so a
    night logged abroad still reads back as the bedtime that was typed."""
    token, unit, me = await _ctx(client, "sleep-tz@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(me, tz_offset_min=120),
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["tz_offset_min"] == 120

    nights = (
        await client.get(
            f"/families/{unit}/sleep-entries", params={"member_id": me}, headers=_auth(token)
        )
    ).json()
    assert nights[0]["tz_offset_min"] == 120


async def test_tz_offset_is_bounded(client):
    token, unit, me = await _ctx(client, "sleep-tz-bad@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json=_night(me, tz_offset_min=5000),
        headers=_auth(token),
    )
    assert r.status_code == 422, r.text


async def test_duration_only_night_is_accepted(client):
    """ "I slept about seven hours" — no clock times. The schema always allowed it;
    no client could send it."""
    token, unit, me = await _ctx(client, "sleep-duronly@example.com")
    r = await client.post(
        f"/families/{unit}/sleep-entries",
        json={
            "member_id": me,
            "night_of": _day(0),
            "duration_min": 420,
            "quality": 3,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    assert r.json()["duration_min"] == 420
    assert r.json()["sleep_start"] is None


async def test_bed_wake_is_not_asleep_and_explicit_edit_is_reported(client):
    token, family, member = await _ctx(client, "sleep-semantics@example.com")
    root, h = f"/families/{family}/sleep-entries", _auth(token)
    r = await client.post(root, headers=h, json=_night(member, latency_min=60, awakenings=4))
    assert r.status_code == 201, r.text
    n = r.json()
    assert (n["in_bed_min"], n["duration_min"], n["duration_basis"]) == (480, None, "unknown")
    r = await client.patch(f"{root}/{n['id']}", headers=h, json={"duration_min": 420})
    assert r.status_code == 200, r.text
    assert (r.json()["duration_min"], r.json()["duration_basis"]) == (420, "reported")
    assert r.json()["journal"] == "Slept well."
    r = await client.patch(f"{root}/{n['id']}", headers=h, json={"duration_min": 481})
    assert r.status_code == 422
    assert "Time asleep can't be longer than time in bed." in r.text
    saved = (await client.get(root, headers=h)).json()[0]
    assert saved["duration_min"] == 420
    r = await client.patch(f"{root}/{n['id']}", headers=h, json={"duration_min": None})
    assert (r.json()["duration_min"], r.json()["duration_basis"]) == (None, "unknown")


def test_legacy_read_withholds_total_without_mutating_original():
    from app.services.sleep import eligible_asleep_minutes, in_bed_minutes, sleep_payload_for_read

    raw = {
        "sleep_start": "2026-07-01T23:00:00Z",
        "sleep_end": "2026-07-02T07:00:00Z",
        "duration_min": 480,
        "latency_min": 60,
        "awakenings": 4,
        "journal": "keep",
    }
    p = sleep_payload_for_read(raw)
    assert (p["duration_min"], p["duration_basis"], p["legacy_duration_min"]) == (
        None,
        "unknown",
        480,
    )
    assert in_bed_minutes(p) == 480
    assert eligible_asleep_minutes(p) is None
    assert raw["duration_min"] == 480 and "duration_basis" not in raw


@pytest.mark.parametrize(
    "start,end,want",
    [
        ("2026-03-28T23:00Z", "2026-03-29T07:00+01:00", 420),
        ("2026-10-24T23:00+01:00", "2026-10-25T07:00Z", 540),
        ("2026-10-24T23:00+05:45", "2026-10-25T07:00+05:45", 480),
        ("2026-10-24T23:00", "2026-10-25T07:00Z", 480),
    ],
)
def test_sleep_interval_uses_absolute_instants(start, end, want):
    from app.models.measurement import ObservationSource
    from app.services.sleep import in_bed_minutes, prepare_sleep_payload

    p = prepare_sleep_payload(
        night_of=datetime.date(2026, 10, 25),
        payload={"sleep_start": start, "sleep_end": end, "latency_min": 60},
        source=ObservationSource.manual,
        source_app=None,
        origin="patient",
        today=datetime.date(2026, 10, 26),
    )
    assert in_bed_minutes(p) == want and p["duration_min"] is None


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), 1441])
def test_sleep_core_rejects_invalid_new_totals(value):
    from app.models.measurement import ObservationSource
    from app.services.sleep import prepare_sleep_payload

    with pytest.raises(ValueError):
        prepare_sleep_payload(
            night_of=datetime.date(2024, 1, 2),
            payload={"duration_min": value},
            source=ObservationSource.manual,
            source_app=None,
            origin="patient",
        )


@pytest.mark.parametrize(
    "stages,want",
    [
        (
            [
                {"stage": "light", "start": "2024-01-01T23:00Z", "end": "2024-01-02T06:00Z"},
                {"stage": "awake", "start": "2024-01-02T06:00Z", "end": "2024-01-02T07:00Z"},
            ],
            420,
        ),
        (
            [
                {"stage": "light", "start": "2024-01-01T23:00Z", "end": "2024-01-02T06:00Z"},
                {"stage": "rem", "start": "2024-01-02T05:00Z", "end": "2024-01-02T07:00Z"},
            ],
            None,
        ),
        ([{"stage": "light", "start": "bad", "end": "2024-01-02T07:00Z"}], None),
        ([{"stage": "light", "start": "2024-01-01T22:00Z", "end": "2024-01-02T06:00Z"}], None),
        ([{"stage": "deep", "start": "2024-01-02T07:00Z", "end": "2024-01-01T23:00Z"}], None),
    ],
)
def test_stage_evidence_is_all_or_nothing(stages, want):
    from app.services.sleep import device_stage_minutes

    assert (
        device_stage_minutes(
            {"sleep_start": "2024-01-01T23:00Z", "sleep_end": "2024-01-02T07:00Z", "stages": stages}
        )
        == want
    )


@pytest.mark.parametrize(
    "with_stages,want,basis", [(True, 420, "device"), (False, None, "unknown")]
)
async def test_previous_health_upload_span_needs_independent_stages(
    client, with_stages, want, basis
):
    token, family, member = await _ctx(client, f"sleep-old-phone-{with_stages}@example.com")
    body = _night(member, source="health_app", source_app="Health Connect", duration_min=480)
    if with_stages:
        start = datetime.datetime.fromisoformat(body["sleep_start"])
        split = start + datetime.timedelta(hours=7)
        body["stages"] = [
            {"stage": "light", "start": start.isoformat(), "end": split.isoformat()},
            {"stage": "awake", "start": split.isoformat(), "end": body["sleep_end"]},
        ]
    r = await client.post(f"/families/{family}/sleep-entries", headers=_auth(token), json=body)
    assert r.status_code == 201, r.text
    assert (r.json()["duration_min"], r.json()["duration_basis"]) == (want, basis)
    assert "vendor_sha256" not in r.json()


async def test_manual_cannot_claim_device_and_invalid_basis_is_422(client):
    token, family, member = await _ctx(client, "sleep-forged-basis@example.com")
    for basis in ("device", "invented"):
        r = await client.post(
            f"/families/{family}/sleep-entries",
            headers=_auth(token),
            json=_night(member, duration_min=420, duration_basis=basis),
        )
        assert r.status_code == 422, r.text


async def test_duration_only_and_note_time_patch_preserve_reported_total(client):
    token, family, member = await _ctx(client, "sleep-reported-only@example.com")
    root, h = f"/families/{family}/sleep-entries", _auth(token)
    r = await client.post(
        root,
        headers=h,
        json=_night(member, sleep_start=None, sleep_end=None, duration_min=420, latency_min=30),
    )
    assert r.status_code == 201, r.text
    n = r.json()
    assert (n["duration_min"], n["duration_basis"], n["in_bed_min"]) == (420, "reported", None)
    r = await client.patch(
        f"{root}/{n['id']}",
        headers=h,
        json={
            "sleep_start": _night(member)["sleep_start"],
            "sleep_end": _night(member)["sleep_end"],
        },
    )
    assert r.status_code == 200, r.text
    assert (r.json()["duration_min"], r.json()["duration_basis"]) == (420, "reported")
    r = await client.patch(
        f"{root}/{n['id']}",
        headers=h,
        json={"night_of": _day(-1), "sleep_end": _night(member)["sleep_start"]},
    )
    assert r.status_code == 422
    saved = (await client.get(root, headers=h)).json()[0]
    assert saved["night_of"] == n["night_of"] and saved["duration_min"] == 420


async def test_legacy_note_edit_is_unknown_and_device_patient_edit_is_reported(client):
    import json
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.sleep import SleepEntry
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.connector_activity import upsert_pulled_night
    from app.services.sleep import decrypt_sleep
    from tests.test_connector_activity import ids, night

    token, family, member = await _ctx(client, "sleep-edit-legacy@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        await upsert_pulled_night(s, night=night(), **ids(family, member))
        e = await s.scalar(select(SleepEntry))
        eid = e.id
        async with open_family_cipher(
            s, fid, Principal.worker("test"), reason="legacy edit fixture"
        ) as c:
            p = decrypt_sleep(c, e)
            p.pop("duration_basis")
            e.payload_ciphertext = c.encrypt_str(
                json.dumps(p), context=e.aad_context("payload_ciphertext")
            )
        await s.commit()
    root, h = f"/families/{family}/sleep-entries/{eid}", _auth(token)
    edited = await client.patch(root, headers=h, json={"journal": "patient note"})
    assert edited.status_code == 200, edited.text
    n = edited.json()
    assert (n["duration_min"], n["duration_basis"], n["source"], n["source_app"]) == (
        None,
        "unknown",
        "device",
        "Oura",
    )
    supplied = await client.patch(root, headers=h, json={"duration_min": 170})
    assert supplied.status_code == 200, supplied.text
    assert supplied.json()["duration_basis"] == "reported"
    async with db.SessionLocal() as s:
        async with open_family_cipher(
            s, fid, Principal.worker("test"), reason="verify legacy edit"
        ) as c:
            saved = decrypt_sleep(c, await s.get(SleepEntry, eid))
            assert saved["legacy_duration_min"] == 180 and saved["journal"] == "patient note"
            assert saved["stages"] == p["stages"] and saved["vendor_sha256"] == p["vendor_sha256"]


async def test_current_sensor_impossible_total_and_manual_device_patch_are_refused(client):
    token, family, member = await _ctx(client, "sleep-invalid-sensor@example.com")
    root, h = f"/families/{family}/sleep-entries", _auth(token)
    r = await client.post(
        root,
        headers=h,
        json=_night(member, source="health_app", duration_basis="device", duration_min=481),
    )
    assert r.status_code == 422
    n = (await client.post(root, headers=h, json=_night(member))).json()
    r = await client.patch(
        f"{root}/{n['id']}", headers=h, json={"duration_min": 420, "duration_basis": "device"}
    )
    assert r.status_code == 422


@pytest.mark.parametrize(
    "start,patch",
    [
        # A patient-typed total on a phone night must not be promoted to recorded asleep.
        ("reported_on_device_row", {"duration_basis": "device"}),
        # Patching the source label first is no way around the manual device refusal.
        ("manual_reported", {"source": "device", "duration_basis": "device"}),
        # Clearing the basis must not silently demote a recorded total to reported.
        ("device", {"duration_basis": None}),
        ("device", {"duration_basis": "reported"}),
        # A patient never records a device total, whatever the row's source label says.
        ("reported_on_device_row", {"duration_min": 400, "duration_basis": "device"}),
    ],
)
async def test_patient_patch_never_changes_basis_without_its_total(client, start, patch):
    """A basis-only PATCH relabelled a stored total."""
    import uuid

    token, family, member = await _ctx(client, f"sleep-basis-only-{uuid.uuid4().hex}@example.com")
    root, h = f"/families/{family}/sleep-entries", _auth(token)
    body = (
        _night(member, duration_min=420)
        if start == "manual_reported"
        else _night(
            member,
            source="health_app",
            source_app="Health Connect",
            duration_min=420,
            duration_basis="device",
        )
    )
    r = await client.post(root, headers=h, json=body)
    assert r.status_code == 201, r.text
    n = r.json()
    if start == "reported_on_device_row":
        r = await client.patch(f"{root}/{n['id']}", headers=h, json={"duration_min": 410})
        assert r.status_code == 200, r.text
    before = (await client.get(root, headers=h)).json()[0]
    assert before["duration_basis"] == ("device" if start == "device" else "reported")
    r = await client.patch(f"{root}/{n['id']}", headers=h, json=patch)
    assert r.status_code == 422, r.text
    after = (await client.get(root, headers=h)).json()[0]
    assert {k: after[k] for k in ("duration_min", "duration_basis", "source")} == {
        k: before[k] for k in ("duration_min", "duration_basis", "source")
    }


@pytest.mark.parametrize("edit,want", [("note", "device"), ("times", "unknown")])
async def test_unrepaired_cloud_night_stays_pending_across_non_total_edits(client, edit, want):
    """A note-only PATCH stored ``unknown``, which the repair reads as
    current, so the vendor fingerprint establishing the total was never evaluated. The edit
    still reads conservatively; the repair then judges the evidence (a time edit makes the
    fingerprint stale)."""
    import json
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.sleep import SleepEntry
    from app.security.boundary import open_family_cipher
    from app.services.connector_activity import upsert_pulled_night
    from app.services.sleep import decrypt_sleep
    from app.services.sleep_semantics_repair import REPAIR_PRINCIPAL, backfill_sleep_semantics
    from tests.test_connector_activity import ids, night

    token, family, member = await _ctx(client, f"sleep-pending-{edit}@example.com")
    fid = uuid.UUID(family)
    async with db.SessionLocal() as s:
        await upsert_pulled_night(s, night=night(), **ids(family, member))
        e = await s.scalar(select(SleepEntry))
        eid = e.id
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="legacy fixture") as c:
            p = decrypt_sleep(c, e)
            p.pop("duration_basis")
            e.payload_ciphertext = c.encrypt_str(
                json.dumps(p), context=e.aad_context("payload_ciphertext")
            )
        await s.commit()
    patch = (
        {"journal": "patient note"}
        if edit == "note"
        else {"sleep_end": "2024-01-16T05:00:00+00:00", "journal": "patient note"}
    )
    root, h = f"/families/{family}/sleep-entries", _auth(token)
    r = await client.patch(f"{root}/{eid}", headers=h, json=patch)
    assert r.status_code == 200, r.text
    assert (r.json()["duration_min"], r.json()["duration_basis"]) == (None, "unknown")
    assert r.json()["legacy_duration_min"] == 180
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify pending") as c:
            raw = decrypt_sleep(c, await s.get(SleepEntry, eid))
        assert raw.get("duration_basis") is None and raw["duration_min"] == 180
        assert raw["journal"] == "patient note" and raw["vendor_sha256"] == p["vendor_sha256"]
        await s.rollback()
        assert (await backfill_sleep_semantics(s, fid, REPAIR_PRINCIPAL))["processed"] == 1
    saved = (
        await client.get(root, headers=h, params={"start": "2024-01-01", "end": "2024-01-31"})
    ).json()[0]
    assert (saved["duration_min"], saved["duration_basis"]) == (
        180 if want == "device" else None,
        want,
    )
    assert saved["legacy_duration_min"] == 180 and saved["journal"] == "patient note"


async def test_archive_creation_defers_flush_and_per_night_audit(client):
    """Archive import through the creation core cost one flush and
    one sleep_create audit per night; the importer batches flushes and audits once."""
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditAction, AuditLog
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.sleep import create_sleep_entry

    _, family, member = await _ctx(client, "sleep-archive-batch@example.com")
    fid, principal = uuid.UUID(family), Principal.worker("archive-test")
    raw = _night(member, duration_min=420, duration_basis="reported")
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, principal, reason="archive fixture") as cipher:
            entry = await create_sleep_entry(
                s,
                family_id=fid,
                member_id=uuid.UUID(member),
                night_of=datetime.date.fromisoformat(raw["night_of"]),
                payload=raw,
                principal=principal,
                origin="archive",
                cipher=cipher,
            )
        assert entry.id is not None and entry in s.new
        await s.commit()
        assert (
            await s.scalar(
                select(AuditLog.id).where(
                    AuditLog.family_id == fid, AuditLog.action == AuditAction.sleep_create
                )
            )
            is None
        )


def test_legacy_projection_preserves_existing_legacy_and_inconsistent_known_total():
    from app.services.sleep import eligible_asleep_minutes, sleep_payload_for_read

    original = {"duration_min": 600, "duration_basis": "future", "legacy_duration_min": 500}
    projected = sleep_payload_for_read(original)
    assert projected["legacy_duration_min"] == 500 and projected["duration_min"] is None
    known = {
        "duration_min": 600,
        "duration_basis": "device",
        "sleep_start": "2024-01-01T23:00Z",
        "sleep_end": "2024-01-02T07:00Z",
        "latency_min": 60,
    }
    assert sleep_payload_for_read(known)["duration_min"] == 600
    assert eligible_asleep_minutes(known) is None


def test_preparation_normalizes_naive_wire_timestamp_to_utc():
    from app.models.measurement import ObservationSource
    from app.services.sleep import prepare_sleep_payload

    raw = {"sleep_start": "2024-01-01T23:00", "sleep_end": "2024-01-02T07:00Z"}
    p = prepare_sleep_payload(
        night_of=datetime.date(2024, 1, 2),
        payload=raw,
        source=ObservationSource.manual,
        source_app=None,
        origin="patient",
    )
    start = datetime.datetime.fromisoformat(p["sleep_start"])
    assert start.utcoffset() == datetime.timedelta(0)
    assert raw["sleep_start"] == "2024-01-01T23:00"


@pytest.mark.parametrize("source", ["voice", "home_test", "lab_import"])
async def test_non_sensor_source_never_promotes_a_reported_total(client, source):
    token, family, member = await _ctx(client, f"sleep-source-{source}@example.com")
    r = await client.post(
        f"/families/{family}/sleep-entries",
        headers=_auth(token),
        json=_night(member, source=source, duration_min=420),
    )
    assert r.status_code == 201, r.text
    assert (r.json()["duration_min"], r.json()["duration_basis"]) == (420, "reported")


def test_archive_unknown_total_is_retained_as_legacy():
    from app.models.measurement import ObservationSource
    from app.services.sleep import prepare_sleep_payload

    p = prepare_sleep_payload(
        night_of=datetime.date(2024, 1, 2),
        payload={"duration_min": 600, "duration_basis": "unknown"},
        source=ObservationSource.manual,
        source_app=None,
        origin="archive",
    )
    assert p["duration_min"] is None and p["legacy_duration_min"] == 600


async def test_unrelated_edit_preserves_explicit_archived_basis_even_with_manual_source(client):
    import uuid

    from app import db
    from app.security.principal import Principal
    from app.services.sleep import create_sleep_entry

    token, family, member = await _ctx(client, "sleep-archive-edit@example.com")
    raw = _night(member, duration_min=420, duration_basis="device")
    async with db.SessionLocal() as s:
        entry = await create_sleep_entry(
            s,
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            night_of=datetime.date.fromisoformat(raw["night_of"]),
            payload=raw,
            principal=Principal.worker("archive-test"),
            origin="archive",
        )
        eid = entry.id
        await s.commit()
    root, h = f"/families/{family}/sleep-entries/{eid}", _auth(token)
    for patch in ({"journal": "changed note"}, {"sleep_end": f"{raw['night_of']}T08:00:00Z"}):
        r = await client.patch(root, headers=h, json=patch)
        assert r.status_code == 200, r.text
        assert (r.json()["duration_min"], r.json()["duration_basis"], r.json()["source"]) == (
            420,
            "device",
            "manual",
        )


@pytest.mark.parametrize("clock_form", ["utc", "offset", "naive"])
async def test_previous_native_editor_can_save_note_on_inconsistent_import(client, clock_form):
    import uuid

    from app import db
    from app.models.sleep import SleepEntry
    from app.security.principal import Principal
    from app.services.sleep import create_sleep_entry

    token, family, member = await _ctx(client, f"sleep-native-echo-{clock_form}@example.com")
    raw = _night(member, duration_min=600, duration_basis="device")
    async with db.SessionLocal() as s:
        entry = await create_sleep_entry(
            s,
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            night_of=datetime.date.fromisoformat(raw["night_of"]),
            payload=raw,
            principal=Principal.worker("archive-test"),
            origin="archive",
        )
        eid = entry.id
        await s.commit()

    # SleepScreen.kt edit save / SleepScreen.swift onUpdate: timed mode omits the
    # nil duration and re-sends every other editor field, even for a note-only edit.
    patch = {
        k: raw[k]
        for k in (
            "night_of",
            "sleep_start",
            "sleep_end",
            "quality",
            "latency_min",
            "awakenings",
            "nocturia",
            "journal",
        )
    }
    for key in ("sleep_start", "sleep_end"):
        stamp = datetime.datetime.fromisoformat(patch[key])
        if clock_form == "offset":
            stamp = stamp.astimezone(datetime.timezone(datetime.timedelta(hours=1)))
        elif clock_form == "naive":
            stamp = stamp.replace(tzinfo=None)
        patch[key] = stamp.isoformat()
    patch["journal"] = "Changed in the installed native editor."
    root, h = f"/families/{family}/sleep-entries/{eid}", _auth(token)
    r = await client.patch(root, headers=h, json=patch)
    assert r.status_code == 200, r.text
    assert (r.json()["duration_min"], r.json()["duration_basis"], r.json()["in_bed_min"]) == (
        600,
        "device",
        480,
    )
    assert r.json()["journal"] == patch["journal"]

    async with db.SessionLocal() as s:
        before = (await s.get(SleepEntry, eid)).payload_ciphertext
    # A real interval change still validates the merged night and leaves it intact.
    patch["sleep_end"] = f"{raw['night_of']}T06:00:00Z"
    r = await client.patch(root, headers=h, json=patch)
    assert r.status_code == 422, r.text
    async with db.SessionLocal() as s:
        assert (await s.get(SleepEntry, eid)).payload_ciphertext == before


@pytest.mark.parametrize("corruption", ["empty", "authentication", "array", "malformed_json"])
async def test_patch_unreadable_sleep_is_409_and_preserves_ciphertext(client, corruption):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditAction, AuditLog
    from app.models.sleep import SleepEntry
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _ctx(client, f"sleep-patch-unreadable-{corruption}@example.com")
    root, h = f"/families/{family}/sleep-entries", _auth(token)
    r = await client.post(root, headers=h, json=_night(member))
    assert r.status_code == 201, r.text
    eid = uuid.UUID(r.json()["id"])
    async with db.SessionLocal() as s:
        entry = await s.get(SleepEntry, eid)
        if corruption in ("empty", "authentication"):
            broken = b"" if corruption == "empty" else b"broken"
        else:
            async with open_family_cipher(
                s, uuid.UUID(family), Principal.worker("test"), reason="unreadable sleep fixture"
            ) as c:
                broken = c.encrypt_str(
                    "[]" if corruption == "array" else "{broken",
                    context=entry.aad_context("payload_ciphertext"),
                )
        entry.payload_ciphertext = broken
        await s.commit()
    r = await client.patch(f"{root}/{eid}", headers=h, json={"journal": "must not replace history"})
    assert r.status_code == 409, r.text
    assert r.json() == {"detail": {"code": "sleep_data_unreadable"}}
    assert r.headers["cache-control"] == "no-store"
    async with db.SessionLocal() as s:
        assert (await s.get(SleepEntry, eid)).payload_ciphertext == broken
        assert (
            await s.scalar(
                select(AuditLog.id).where(
                    AuditLog.family_id == uuid.UUID(family),
                    AuditLog.action == AuditAction.sleep_update,
                )
            )
            is None
        )


def test_sleep_response_retains_labelled_legacy_total():
    import uuid

    from app.api.sleep import _out
    from app.models.measurement import ObservationSource
    from app.models.sleep import SleepEntry

    row = SleepEntry(
        id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        night_of=datetime.date(2026, 7, 2),
        source=ObservationSource.device,
    )
    out = _out(
        row,
        {
            "duration_min": 480,
            "sleep_start": "2026-07-01T23:00:00Z",
            "sleep_end": "2026-07-02T07:00:00Z",
        },
    )
    assert out.model_dump()["legacy_duration_min"] == 480
    assert out.duration_min is None and out.duration_basis == "unknown"


def test_assistant_sleep_text_states_only_eligible_asleep_time():
    """The assistant never reads a legacy or bed/wake-only night's span as sleep."""
    import datetime as dt
    import json as _json
    from types import SimpleNamespace

    from app.rag.structured import _sleep_text

    class Cipher:
        def decrypt_str(self, blob, context):
            return blob

    def night(day, payload):
        return SimpleNamespace(
            night_of=dt.date(2026, 10, day),
            payload_ciphertext=_json.dumps(payload),
            aad_context=lambda column: f"record:x|{column}",
        )

    nights = [
        night(1, {"duration_min": 420, "duration_basis": "reported", "quality": 4}),
        night(2, {"duration_min": 480, "quality": 3}),  # legacy: no basis
        night(
            3,
            {
                "sleep_start": "2026-10-02T23:00:00+00:00",
                "sleep_end": "2026-10-03T07:00:00+00:00",
                "duration_basis": "unknown",
                "quality": 2,
            },
        ),
    ]
    text = _sleep_text(Cipher(), nights)
    assert "2026-10-01 7h00m, quality 4/5" in text
    assert "2026-10-02 quality 3/5" in text and "8h00m" not in text
    assert "2026-10-03 quality 2/5" in text
    assert "average 7h00m" in text
