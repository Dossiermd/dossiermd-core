"""Idempotency-Key replay on the offline-replayable quick-log creates.

A replayed key answers with the original create's id
instead of double-logging; the stored row is body-free (ids only — the response
shapes carry decrypted values); cross-endpoint key reuse is a 409; no header =
behaviour unchanged.
"""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance
from tests.quota_cases import legacy_create_unit


def _workout(member_id: str) -> dict:
    return {
        "member_id": member_id,
        "performed_on": datetime.date.today().isoformat(),
        "title": "Offline strength session",
        "activity_type": "strength_training",
        "exercises": [{"name": "Squat", "sets": [{"reps": 8, "weight": 40}]}],
    }


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _idem(token: str, key: str) -> dict[str, str]:
    return {**_auth(token), "Idempotency-Key": key}


@pytest.mark.asyncio
async def test_measurement_retry_for_another_member_is_refused(client):
    import uuid

    token, family, member = await _ctx(client, "w2a-member@example.com")
    url = f"/families/{family}/measurements"
    body = dict(
        member_id=member,
        metric_type="weight",
        unit="kg",
        value=72.5,
        measured_at="2026-10-16T08:15:00Z",
    )
    headers = _idem(token, "w2a-measurement-member-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201
    refused = await client.post(url, json={**body, "member_id": str(uuid.uuid4())}, headers=headers)
    assert refused.status_code == 409
    replay = await client.post(url, json=body, headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}


@pytest.mark.asyncio
async def test_measurement_changed_body_replay_applies_nothing(client):
    token, family, member = await _ctx(client, "w2a-body@example.com")
    url = f"/families/{family}/measurements"
    body = dict(
        member_id=member,
        metric_type="weight",
        unit="kg",
        value=72.5,
        measured_at="2026-10-16T08:15:00Z",
        notes="Fictional seated reading",
    )
    headers = _idem(token, "w2a-measurement-frozen-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    # The caller loses the first answer; edited incoming values must never be applied.
    retry = await client.post(url, json={**body, "value": 73.0}, headers=headers)
    assert retry.status_code == 201
    assert retry.json() == {"id": first.json()["id"], "idempotent_replay": True}
    rows = (
        await client.get(
            url,
            params={
                "member_id": member,
                "metric_type": "weight",
                "start": "2026-10-16T00:00:00Z",
                "end": "2026-10-17T00:00:00Z",
            },
            headers=_auth(token),
        )
    ).json()
    assert [(r["id"], r["value"], r["notes"]) for r in rows] == [
        (first.json()["id"], 72.5, "Fictional seated reading")
    ]


@pytest.mark.asyncio
async def test_measurement_replay_cannot_bypass_current_role(client):
    import uuid

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.family import Membership, Role

    token, family, member = await _ctx(client, "w2a-role@example.com")
    url = f"/families/{family}/measurements"
    body = {"member_id": member, "metric_type": "weight", "unit": "kg", "value": 72.5}
    first = await client.post(url, json=body, headers=_idem(token, "w2a-role-spent-0001"))
    assert first.status_code == 201, first.text
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(family),
                    Membership.user_id == uuid.UUID(user),
                )
            )
        ).scalar_one()
        membership.role = Role.viewer
        await session.commit()
    for key in ("w2a-role-spent-0001", "w2a-role-fresh-0002"):
        refused = await client.post(url, json=body, headers=_idem(token, key))
        assert refused.status_code == 404, refused.text
        assert refused.json() == {"detail": "family not found"}
    history = await client.get(url, params={"member_id": member}, headers=_auth(token))
    assert history.status_code == 200, history.text
    assert [row["id"] for row in history.json()] == [first.json()["id"]]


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
async def test_measurement_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-m@example.com")
    body = {"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 81.5}

    first = await client.post(
        f"/families/{unit_id}/measurements", json=body, headers=_idem(token, "replay-key-0001")
    )
    assert first.status_code == 201, first.text
    created_id = first.json()["id"]

    replay = await client.post(
        f"/families/{unit_id}/measurements", json=body, headers=_idem(token, "replay-key-0001")
    )
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": created_id, "idempotent_replay": True}

    series = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert len(series) == 1  # replay did NOT create a second reading

    # A different key is a genuinely new create.
    second = await client.post(
        f"/families/{unit_id}/measurements", json=body, headers=_idem(token, "replay-key-0002")
    )
    assert second.status_code == 201 and second.json()["id"] != created_id


@pytest.mark.asyncio
async def test_key_reuse_across_endpoints_conflicts(client):
    token, unit_id, self_id = await _ctx(client, "idem-x@example.com")
    m = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80},
        headers=_idem(token, "shared-key-9999"),
    )
    assert m.status_code == 201, m.text
    d = await client.post(
        f"/families/{unit_id}/doses",
        json={"member_id": self_id, "name": "Ibuprofen", "amount": 400, "unit": "mg"},
        headers=_idem(token, "shared-key-9999"),
    )
    assert d.status_code == 409


@pytest.mark.asyncio
async def test_dose_sleep_and_supplement_replays(client):
    token, unit_id, self_id = await _ctx(client, "idem-all@example.com")

    dose = await client.post(
        f"/families/{unit_id}/doses",
        json={"member_id": self_id, "name": "Ibuprofen", "amount": 400, "unit": "mg"},
        headers=_idem(token, "dose-key-0001"),
    )
    assert dose.status_code == 201, dose.text
    dose_replay = await client.post(
        f"/families/{unit_id}/doses",
        json={"member_id": self_id, "name": "Ibuprofen", "amount": 400, "unit": "mg"},
        headers=_idem(token, "dose-key-0001"),
    )
    assert dose_replay.json() == {"id": dose.json()["id"], "idempotent_replay": True}
    doses = (await client.get(f"/families/{unit_id}/doses", headers=_auth(token))).json()
    assert len(doses) == 1

    night = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    sleep = await client.post(
        f"/families/{unit_id}/sleep-entries",
        json={"member_id": self_id, "night_of": night, "duration_min": 420, "quality": 4},
        headers=_idem(token, "sleep-key-0001"),
    )
    assert sleep.status_code == 201, sleep.text
    sleep_replay = await client.post(
        f"/families/{unit_id}/sleep-entries",
        json={"member_id": self_id, "night_of": night, "duration_min": 420, "quality": 4},
        headers=_idem(token, "sleep-key-0001"),
    )
    assert sleep_replay.json() == {"id": sleep.json()["id"], "idempotent_replay": True}
    nights = (await client.get(f"/families/{unit_id}/sleep-entries", headers=_auth(token))).json()
    assert len(nights) == 1

    supp = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": self_id, "name": "Vitamin D", "frequency": "daily"},
        headers=_auth(token),
    )
    assert supp.status_code == 201, supp.text
    supp_id = supp.json()["id"]
    log = await client.post(
        f"/families/{unit_id}/supplements/{supp_id}/log",
        json={},
        headers=_idem(token, "supp-key-0001"),
    )
    assert log.status_code == 201, log.text
    log_replay = await client.post(
        f"/families/{unit_id}/supplements/{supp_id}/log",
        json={},
        headers=_idem(token, "supp-key-0001"),
    )
    assert log_replay.json() == {"id": log.json()["id"], "idempotent_replay": True}
    intakes = (
        await client.get(
            f"/families/{unit_id}/supplement-intakes",
            params={"supplement_id": supp_id},
            headers=_auth(token),
        )
    ).json()
    assert len(intakes) == 1


@pytest.mark.asyncio
async def test_no_header_is_unchanged_and_bad_key_ignored(client):
    token, unit_id, self_id = await _ctx(client, "idem-none@example.com")
    body = {"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 80}
    a = await client.post(f"/families/{unit_id}/measurements", json=body, headers=_auth(token))
    b = await client.post(f"/families/{unit_id}/measurements", json=body, headers=_auth(token))
    assert a.status_code == 201 and b.status_code == 201
    # Out-of-grammar keys are ignored (treated as absent), never an error.
    c = await client.post(
        f"/families/{unit_id}/measurements",
        json=body,
        headers={**_auth(token), "Idempotency-Key": "bad key!"},
    )
    assert c.status_code == 201


@pytest.mark.asyncio
async def test_workout_response_loss_replay_creates_one_hierarchy(client):
    token, unit_id, member_id = await _ctx(client, "idem-workout@example.com")
    url = f"/families/{unit_id}/workout-sessions"
    body = _workout(member_id)
    headers = _idem(token, "workout-response-lost-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    # The device may never receive the first response. Its durable retry uses the same key.
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}
    rows = (await client.get(url, headers=_auth(token))).json()
    assert len(rows) == 1
    assert len(rows[0]["exercises"]) == 1
    assert len(rows[0]["exercises"][0]["sets"]) == 1
    assert rows[0]["exercises"][0]["sets"][0]["reps"] == 8
    assert rows[0]["exercises"][0]["sets"][0]["weight"] == 40
    second = await client.post(url, json=body, headers=_idem(token, "workout-new-key-0002"))
    assert second.status_code == 201 and second.json()["id"] != first.json()["id"]


@pytest.mark.asyncio
async def test_workout_receipt_and_resource_roll_back_together(client, monkeypatch):
    from sqlalchemy import select

    import app.api.exercise as endpoint
    import app.db as db
    from app.models.idempotency import IdempotencyKey

    token, unit_id, member_id = await _ctx(client, "idem-workout-rollback@example.com")
    create = endpoint.create_workout_session
    saw_reservation = False

    async def fail_after_create(session, **kwargs):
        nonlocal saw_reservation
        saw_reservation = (
            await session.execute(select(IdempotencyKey))
        ).scalar_one_or_none() is not None
        await create(session, **kwargs)
        raise RuntimeError("injected failure before commit")

    url = f"/families/{unit_id}/workout-sessions"
    headers = _idem(token, "workout-rollback-key-0001")
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, "create_workout_session", fail_after_create)
        failed = await client.post(url, json=_workout(member_id), headers=headers)
        assert failed.status_code == 500
        assert failed.json() == {"detail": "Internal Server Error"}
    assert saw_reservation, "reserve the retry key before creating the workout"
    assert (await client.get(url, headers=_auth(token))).json() == []
    async with db.SessionLocal() as session:
        assert (await session.execute(select(IdempotencyKey))).scalars().all() == []
    retry = await client.post(url, json=_workout(member_id), headers=headers)
    assert retry.status_code == 201, retry.text
    replay = await client.post(url, json=_workout(member_id), headers=headers)
    assert replay.json() == {"id": retry.json()["id"], "idempotent_replay": True}


@pytest.mark.asyncio
async def test_workout_key_cannot_replay_another_endpoint_or_bypass_member_access(client):
    token, unit_id, member_id = await _ctx(client, "idem-workout-access@example.com")
    other_token, other_unit, other_member = await _ctx(client, "idem-workout-other@example.com")
    headers = _idem(token, "workout-access-key-0001")
    url = f"/families/{unit_id}/workout-sessions"
    first = await client.post(url, json=_workout(member_id), headers=headers)
    assert first.status_code == 201, first.text
    wrong_member = await client.post(url, json=_workout(other_member), headers=headers)
    assert wrong_member.status_code == 409
    wrong_family = await client.post(
        f"/families/{other_unit}/workout-sessions", json=_workout(other_member), headers=headers
    )
    assert wrong_family.status_code in (403, 404)
    cross_endpoint = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": member_id, "metric_type": "weight", "unit": "kg", "value": 80},
        headers=headers,
    )
    assert cross_endpoint.status_code == 409
    second_unit = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second_unit.status_code == 201, second_unit.text
    second_unit_id = second_unit.json()["id"]
    member = await client.post(
        f"/families/{second_unit_id}/members",
        json={"display_name": "Another person"},
        headers=_auth(token),
    )
    assert member.status_code == 201, member.text
    cross_unit = await client.post(
        f"/families/{second_unit_id}/workout-sessions",
        json=_workout(member.json()["id"]),
        headers=headers,
    )
    assert cross_unit.status_code == 409
    # The same opaque key belongs to a different user and may create their own workout.
    other = await client.post(
        f"/families/{other_unit}/workout-sessions",
        json=_workout(other_member),
        headers=_idem(other_token, "workout-access-key-0001"),
    )
    assert other.status_code == 201, other.text


@pytest.mark.asyncio
async def test_workout_rejected_body_does_not_consume_key(client):
    token, unit_id, member_id = await _ctx(client, "idem-workout-validation@example.com")
    url = f"/families/{unit_id}/workout-sessions"
    headers = _idem(token, "workout-validation-key-0001")
    rejected = await client.post(
        url, json={**_workout(member_id), "performed_on": "invalid"}, headers=headers
    )
    assert rejected.status_code == 422
    first = await client.post(url, json=_workout(member_id), headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=_workout(member_id), headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}


@pytest.mark.asyncio
async def test_queued_receipts_survive_a_long_offline_period(client):
    """Every durable-queue kind keeps its receipt, not only workouts.

    The queue has no expiry — a holiday, a hospital stay or travel with no data can leave
    an entry queued for months — so a receipt that expires first IS the duplicate row it
    was added to prevent. Before this rule only `workout:%` was retained, and the
    measurement half of this test logged the reading twice.
    """
    import uuid

    from sqlalchemy import select, update

    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.models.user import User
    from app.services.idempotency import prune_idempotency_keys

    email = "idem-workout-long-offline@example.com"
    token, unit_id, member_id = await _ctx(client, email)
    url = f"/families/{unit_id}/workout-sessions"
    headers = _idem(token, "workout-long-offline-0001")
    first = await client.post(url, json=_workout(member_id), headers=headers)
    assert first.status_code == 201, first.text
    measurement_headers = _idem(token, "measurement-long-offline-0001")
    reading = {"member_id": member_id, "metric_type": "weight", "unit": "kg", "value": 80}
    measurement = await client.post(
        f"/families/{unit_id}/measurements", json=reading, headers=measurement_headers
    )
    assert measurement.status_code == 201, measurement.text
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id).where(User.email == email))).scalar_one()
        # A receipt that is NOT durable-queue protection still expires — the seven-day
        # window stays for anything that adopts the header without a queue behind it.
        session.add(
            IdempotencyKey(
                user_id=user_id,
                key="retired-kind-key-0001",
                endpoint="retired_kind",
                resource_id=uuid.uuid4(),
            )
        )
        await session.commit()
        await session.execute(
            update(IdempotencyKey).values(
                created_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=30)
            )
        )
        await session.commit()
        assert await prune_idempotency_keys(session) == 1  # the retired kind, nothing else
    replay = await client.post(url, json=_workout(member_id), headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}
    measurement_replay = await client.post(
        f"/families/{unit_id}/measurements", json=reading, headers=measurement_headers
    )
    assert measurement_replay.json() == {
        "id": measurement.json()["id"],
        "idempotent_replay": True,
    }
    series = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": member_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert len(series) == 1


@pytest.mark.asyncio
async def test_prune_retains_every_queue_kind(client):
    """Exhaustive over the registry the prune filter is built from.

    Driving all fifteen kinds through HTTP would be fifteen fixtures for one rule; this
    iterates ``QUEUE_KINDS`` instead, so a kind added later is covered the day it is
    registered. What ties the registry to the endpoints is
    ``test_every_idempotent_endpoint_uses_a_queue_kind`` below.
    """
    import uuid

    from sqlalchemy import select, update

    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.models.user import User
    from app.services.idempotency import QUEUE_KINDS, prune_idempotency_keys, queue_endpoint

    email = "idem-registry@example.com"
    await _ctx(client, email)
    family_id = uuid.uuid4()
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id).where(User.email == email))).scalar_one()
        for index, kind in enumerate(sorted(QUEUE_KINDS)):
            session.add(
                IdempotencyKey(
                    user_id=user_id,
                    key=f"registry-key-{index:04d}",
                    endpoint=queue_endpoint(kind, family_id),
                    resource_id=uuid.uuid4(),
                )
            )
        await session.commit()
        # 100 days: inside QUEUE_RETENTION_DAYS, well outside the ordinary seven. The
        # number matters now that the long window is BOUNDED — at 400 these would all be
        # pruned, which is what test_prune_bounds_queue_receipts_at_a_year pins.
        await session.execute(
            update(IdempotencyKey).values(
                created_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=100)
            )
        )
        await session.commit()
        assert await prune_idempotency_keys(session) == 0
        kept = (await session.execute(select(IdempotencyKey.endpoint))).scalars().all()
    assert sorted(kept) == sorted(queue_endpoint(k, family_id) for k in QUEUE_KINDS)


def test_phones_stop_resending_before_the_receipt_is_pruned():
    """A phone that resends an entry after its receipt is gone saves it twice."""
    import inspect
    import pathlib
    import re

    from app.services.idempotency import QUEUE_RETENTION_DAYS, prune_idempotency_keys

    root = pathlib.Path(__file__).parent.parent
    day = 86_400_000
    form_days = inspect.signature(prune_idempotency_keys).parameters["older_than_days"].default

    def limit(path: str, name: str) -> int:
        found = re.search(rf"\b{name}(?:: Int64)? = ([\d_L* ]+)", (root / path).read_text())
        assert found, f"{name} not found in {path}"
        product = 1
        for factor in found.group(1).replace("L", "").split("*"):
            product *= int(factor)
        return product

    for path in (
        "android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt",
        "ios/DossierMD/Data/Offline/OfflinePolicy.swift",
    ):
        # An age can come out too low by the clock step the phones allow.
        slack = limit(path, "CLOCK_STEP_BACK_MS")
        assert limit(path, "QUEUE_RETRY_MAX_AGE_MS") + slack < QUEUE_RETENTION_DAYS * day
        assert limit(path, "FORM_RETRY_MAX_AGE_MS") + slack <= form_days * day


@pytest.mark.asyncio
async def test_prune_bounds_queue_receipts_at_a_year(client):
    """The long window is a BOUND, not free retention.

    The Android client mints the key before the FIRST attempt and sends it on the online
    call too, so every quick-log writes a receipt — not only the replayed ones. Kept
    forever that is thousands of permanent rows a year for one active tracker, to protect
    a queue entry that in practice replays within hours.
    """
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.models.user import User
    from app.services.idempotency import form_endpoint, prune_idempotency_keys, queue_endpoint

    email = "idem-prune-bound@example.com"
    await _ctx(client, email)
    family_id = uuid.uuid4()
    now = datetime.datetime.now(datetime.UTC)
    aged = {
        "queue-100-days": (queue_endpoint("measurement", family_id), 100),
        "queue-400-days": (queue_endpoint("measurement", family_id), 400),
        "bare-6-days": ("retired_kind", 6),
        "bare-8-days": ("retired_kind", 8),
        "form-6-days": (form_endpoint("care_provider", family_id), 6),
        "form-8-days": (form_endpoint("care_provider", family_id), 8),
        # In both registries: the queue may still replay it.
        "both-8-days": (form_endpoint("supplement", family_id), 8),
        # A kind taken out of the registries since: kept too long, never forever.
        "unregistered-100-days": (f"retired_kind:{family_id.hex}", 100),
        "unregistered-400-days": (f"retired_kind:{family_id.hex}", 400),
    }
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id).where(User.email == email))).scalar_one()
        for key, (endpoint, age_days) in aged.items():
            session.add(
                IdempotencyKey(
                    user_id=user_id,
                    key=key,
                    endpoint=endpoint,
                    resource_id=uuid.uuid4(),
                    created_at=now - datetime.timedelta(days=age_days),
                )
            )
        await session.commit()
        assert await prune_idempotency_keys(session) == 4
        kept = (await session.execute(select(IdempotencyKey.key))).scalars().all()
    assert sorted(kept) == [
        "bare-6-days",
        "both-8-days",
        "form-6-days",
        "queue-100-days",
        "unregistered-100-days",
    ]


@pytest.mark.asyncio
async def test_legacy_bare_receipt_still_replays(client):
    """A pre-0158 receipt the migration could not scope must not answer 409.

    0158 backfills the family from the resource row, so a receipt whose reading has since
    been deleted — or compacted into a MeasurementChunk, which removes it from
    `measurements` — keeps its bare `measurement` name. The queue entry replayed after the
    deploy would then be a 409 the client files as "Needs review" for an entry that
    already landed."""
    from sqlalchemy import update

    import app.db as db
    from app.models.idempotency import IdempotencyKey

    token, unit_id, self_id = await _ctx(client, "idem-legacy-bare@example.com")
    body = {"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 79}
    headers = _idem(token, "legacy-bare-key-0001")
    first = await client.post(f"/families/{unit_id}/measurements", json=body, headers=headers)
    assert first.status_code == 201, first.text
    async with db.SessionLocal() as session:  # rewind the row to its pre-0158 shape
        await session.execute(update(IdempotencyKey).values(endpoint="measurement"))
        await session.commit()

    replay = await client.post(f"/families/{unit_id}/measurements", json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}
    series = (
        await client.get(
            f"/families/{unit_id}/measurements",
            params={"member_id": self_id, "metric_type": "weight"},
            headers=_auth(token),
        )
    ).json()
    assert len(series) == 1

    # The kind part must match EXACTLY — a genuinely different endpoint is still a 409.
    other = await client.post(
        f"/families/{unit_id}/doses",
        json={"member_id": self_id, "name": "Ibuprofen", "amount": 400, "unit": "mg"},
        headers=headers,
    )
    assert other.status_code == 409


@pytest.mark.asyncio
async def test_bare_receipt_match_is_exact_never_a_prefix(client):
    """The transitional match compares the kind part EXACTLY, which no endpoint can prove.

    ``_receipt`` says so in a comment, but the two kinds that exist today
    (`measurement` vs `dose`) differ in their first character, so every HTTP-driven case
    passes under a sloppy ``startswith`` too. A prefix comparison would hand a legacy bare
    `dose` receipt to the FIRST request of any kind registered later whose name starts with
    it — answering a create that never happened with somebody else's resource id. Driven
    directly because the offending endpoint is one ``QUEUE_KINDS`` does not have yet.
    """
    import uuid

    from fastapi import HTTPException
    from sqlalchemy import select
    from starlette.requests import Request as StarletteRequest

    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.models.user import User
    from app.services.idempotency import _receipt

    email = "idem-bare-prefix@example.com"
    await _ctx(client, email)
    key = "bare-dose-prefix-0001"
    request = StarletteRequest({"type": "http", "headers": [(b"idempotency-key", key.encode())]})
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id).where(User.email == email))).scalar_one()
        session.add(
            IdempotencyKey(
                user_id=user_id,
                key=key,
                endpoint="dose",  # the pre-0158 bare spelling
                resource_id=uuid.uuid4(),
            )
        )
        await session.commit()
        # `dose_something` is a DIFFERENT kind, not a longer spelling of this one.
        with pytest.raises(HTTPException) as conflict:
            await _receipt(session, request, user_id, f"dose_something:{uuid.uuid4().hex}")
        assert conflict.value.status_code == 409
        # …while its own kind still replays, so the exactness is not just a blanket refusal.
        replay = await _receipt(session, request, user_id, f"dose:{uuid.uuid4().hex}")
    assert replay is not None


def test_every_idempotent_endpoint_uses_a_queue_kind():
    """A kind an endpoint passes but the registry does not know would silently fall back
    to the seven-day window — the exact hole this workstream closed."""
    import pathlib
    import re

    from app.services.idempotency import QUEUE_KINDS

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    api = root / "api"
    used: set[str] = set()
    # The patient MCP's write tools key their receipts through reserve_key (app/mcp_patient).
    for path in (*api.rglob("*.py"), *(root / "mcp_patient").rglob("*.py")):
        used.update(re.findall(r'queue_endpoint\(\s*"([a-z_]+)"', path.read_text()))
    supplement_route = (api / "supplement.py").read_text()
    assert 'form_endpoint("supplement", family_id)' in supplement_route
    assert used | {"supplement"} == set(QUEUE_KINDS)


@pytest.mark.asyncio
async def test_measurement_key_cannot_replay_against_another_unit(client):
    """The discriminator carries the family for every kind, not only workouts.

    Before that, this answered 201 with the FIRST unit's measurement id: a receipt whose
    row lives in a unit the caller was not writing to."""
    token, unit_id, member_id = await _ctx(client, "idem-unit-scope@example.com")
    body = {"member_id": member_id, "metric_type": "weight", "unit": "kg", "value": 80}
    headers = _idem(token, "measurement-unit-scope-0001")
    first = await client.post(f"/families/{unit_id}/measurements", json=body, headers=headers)
    assert first.status_code == 201, first.text
    second_unit = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second_unit.status_code == 201, second_unit.text
    other_unit_id = second_unit.json()["id"]
    other_member = await client.post(
        f"/families/{other_unit_id}/members",
        json={"display_name": "Another person"},
        headers=_auth(token),
    )
    assert other_member.status_code == 201, other_member.text
    cross_unit = await client.post(
        f"/families/{other_unit_id}/measurements",
        json={**body, "member_id": other_member.json()["id"]},
        headers=headers,
    )
    assert cross_unit.status_code == 409


# The four quick-log creates that used to write their receipt AFTER their own commit.
_RESERVED_QUICK_LOGS = {
    "measurement": ("app.api.measurement", "create_measurement"),
    "dose": ("app.api.measurement", "create_dose"),
    "sleep_entry": ("app.api.sleep", "create_sleep_entry"),
    "supplement_intake": ("app.api.supplement", "log_intake"),
}


async def _quick_log(client, kind: str, email: str) -> tuple[str, str, dict, str, dict]:
    """(token, create url, body, list url, list params) for one of ``_RESERVED_QUICK_LOGS``."""
    token, unit_id, member_id = await _ctx(client, email)
    base = f"/families/{unit_id}"
    if kind == "measurement":
        reading = {"member_id": member_id, "metric_type": "weight", "unit": "kg", "value": 80}
        return (
            token,
            f"{base}/measurements",
            reading,
            f"{base}/measurements",
            {"member_id": member_id, "metric_type": "weight"},
        )
    if kind == "dose":
        dose = {"member_id": member_id, "name": "Ibuprofen", "amount": 400, "unit": "mg"}
        return token, f"{base}/doses", dose, f"{base}/doses", {}
    if kind == "sleep_entry":
        night = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        entry = {"member_id": member_id, "night_of": night, "duration_min": 420}
        return token, f"{base}/sleep-entries", entry, f"{base}/sleep-entries", {}
    supp = await client.post(
        f"{base}/supplements",
        json={"member_id": member_id, "name": "Vitamin D", "frequency": "daily"},
        headers=_auth(token),
    )
    assert supp.status_code == 201, supp.text
    supp_id = supp.json()["id"]
    return (
        token,
        f"{base}/supplements/{supp_id}/log",
        {},
        f"{base}/supplement-intakes",
        {"supplement_id": supp_id},
    )


@pytest.mark.parametrize("kind", sorted(_RESERVED_QUICK_LOGS))
@pytest.mark.asyncio
async def test_quick_log_reserves_its_key_before_creating(client, monkeypatch, kind):
    """The receipt used to be written after the create had committed, so the Android
    6 s write deadline abandoning a slow original, plus its immediate replay under the same
    key, could create twice while the original was still running — the replay's lookup
    found no receipt yet. Reserving the key first, in the resource's own transaction, lets
    the unique constraint serialize the two (the concurrent case runs on the pg lane)."""
    import importlib

    from sqlalchemy import select

    import app.db as db
    from app.models.idempotency import IdempotencyKey

    token, url, body, list_url, params = await _quick_log(
        client, kind, f"idem-reserve-{kind}@example.com"
    )
    module_name, attr = _RESERVED_QUICK_LOGS[kind]
    module = importlib.import_module(module_name)
    create = getattr(module, attr)
    saw_reservation = False

    async def fail_after_create(session, **kwargs):
        nonlocal saw_reservation
        saw_reservation = (
            await session.execute(select(IdempotencyKey))
        ).scalar_one_or_none() is not None
        await create(session, **kwargs)
        raise RuntimeError("injected failure before commit")

    headers = _idem(token, f"reserve-{kind.replace('_', '-')}-0001")
    with monkeypatch.context() as patch:
        patch.setattr(module, attr, fail_after_create)
        failed = await client.post(url, json=body, headers=headers)
        assert failed.status_code == 500
        assert failed.json() == {"detail": "Internal Server Error"}
    assert saw_reservation, "reserve the retry key before creating, in the same transaction"
    # The failed create took its reservation down with it: nothing half-remembered.
    assert (await client.get(list_url, params=params, headers=_auth(token))).json() == []
    async with db.SessionLocal() as session:
        assert (await session.execute(select(IdempotencyKey))).scalars().all() == []
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": retry.json()["id"], "idempotent_replay": True}
    rows = (await client.get(list_url, params=params, headers=_auth(token))).json()
    assert [row["id"] for row in rows] == [retry.json()["id"]]


@pytest.mark.pg
@pytest.mark.parametrize("kind", sorted(_RESERVED_QUICK_LOGS))
@pytest.mark.asyncio
async def test_concurrent_same_key_quick_logs_make_one_row(pg_client, monkeypatch, kind):
    import asyncio
    import uuid

    import app.services.idempotency as service

    token, url, body, list_url, params = await _quick_log(
        pg_client, kind, f"idem-race-{kind}-{uuid.uuid4().hex}@example.com"
    )
    headers = _idem(token, f"race-{kind.replace('_', '-')}-0001")
    # Measurement freezes its profile families in the dependency before row locks.
    # Synchronize before that freeze; other quick logs still race reservations.
    if kind == "measurement":
        from app.api import measurement as target

        hook = "lock_profile_families"
    else:
        target = service
        hook = "_receipt"
    original = getattr(target, hook)
    both_checked = asyncio.Event()
    checked = 0

    async def concurrent_initial_lookup(*args, **kwargs):
        nonlocal checked
        result = await original(*args, **kwargs) if kind != "measurement" else None
        if kind != "measurement" and result is not None:
            return result
        checked += 1
        if checked <= 2:
            if checked == 2:
                both_checked.set()
            await asyncio.wait_for(both_checked.wait(), timeout=10)
        return await original(*args, **kwargs) if kind == "measurement" else result

    monkeypatch.setattr(target, hook, concurrent_initial_lookup)
    first, replay = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=body, headers=headers),
            pg_client.post(url, json=body, headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == replay.status_code == 201, (first.text, replay.text)
    assert first.json()["id"] == replay.json()["id"]
    assert sum(bool(r.json().get("idempotent_replay")) for r in (first, replay)) == 1
    rows = (await pg_client.get(list_url, params=params, headers=_auth(token))).json()
    assert len(rows) == 1


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_workout_replays_share_one_committed_resource(pg_client, monkeypatch):
    import asyncio
    import uuid

    import app.services.idempotency as service

    token, unit_id, member_id = await _ctx(pg_client, f"idem-race-{uuid.uuid4().hex}@example.com")
    url = f"/families/{unit_id}/workout-sessions"
    headers = _idem(token, "workout-concurrent-key-0001")
    lookup = service._receipt
    both_checked = asyncio.Event()
    checked = 0

    async def concurrent_initial_lookup(*args, **kwargs):
        nonlocal checked
        result = await lookup(*args, **kwargs)
        if result is None:
            checked += 1
            if checked == 2:
                both_checked.set()
            await asyncio.wait_for(both_checked.wait(), timeout=10)
        return result

    # Force both independent DB connections past the initial empty lookup before
    # either reserves the key: the DB constraint, not timing or a process mutex, wins.
    monkeypatch.setattr(service, "_receipt", concurrent_initial_lookup)
    first, replay = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=_workout(member_id), headers=headers),
            pg_client.post(url, json=_workout(member_id), headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == replay.status_code == 201, (first.text, replay.text)
    assert first.json()["id"] == replay.json()["id"]
    assert sum(bool(r.json().get("idempotent_replay")) for r in (first, replay)) == 1
    rows = (await pg_client.get(url, headers=_auth(token))).json()
    assert len(rows) == 1
    assert len(rows[0]["exercises"]) == len(rows[0]["exercises"][0]["sets"]) == 1


async def test_supplement_create_receipts_keep_queue_retention(client):
    from sqlalchemy import select, update

    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.models.supplement import Supplement
    from app.services.idempotency import QUEUE_RETENTION_DAYS, prune_idempotency_keys
    from tests.regimen_creation_cases import CreationCase
    from tests.test_supplements import _context

    token, fid, mid = await _context(client, "regimen-retention@example.com")
    case = CreationCase(client, token, fid, mid)
    response = await client.post(
        case.url, json=case.body(), headers=case.auth("supplement-long-retention")
    )
    assert response.status_code == 201
    async with db.SessionLocal() as session:
        receipt = await session.scalar(
            select(IdempotencyKey).where(IdempotencyKey.key == "supplement-long-retention")
        )
        assert set(receipt.__table__.columns.keys()) == {
            "id",
            "user_id",
            "key",
            "endpoint",
            "resource_id",
            "response_status",
            "created_at",
            "updated_at",
        }
        assert not any(
            "name" in col.name or "hash" in col.name or "review" in col.name
            for col in Supplement.__table__.columns
        )
        receipt.created_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=8)
        await session.commit()
        assert await prune_idempotency_keys(session) == 0
        await session.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.id == receipt.id)
            .values(
                created_at=datetime.datetime.now(datetime.UTC)
                - datetime.timedelta(days=QUEUE_RETENTION_DAYS + 1)
            )
        )
        await session.commit()
        assert await prune_idempotency_keys(session) == 1
