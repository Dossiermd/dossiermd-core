"""Idempotency-Key replay on the quick-log kinds the mobile offline queue is gaining.

Same contract as tests/test_idempotency.py: a replayed key
answers ``{id, idempotent_replay: true}`` with the original status and creates or
re-applies nothing; a different key is an ordinary request; the receipt is body-free
and commits in the SAME transaction as the row (a failed create leaves no receipt).

Two families of endpoint:

* plain creates — ``food-entries``, ``meal-presets/{id}/log``, ``stand-tests``,
  ``episodes``, ``newborn-logs``, ``pregnancy-logs``: a replay must not double-log.
* per-(person, day) upserts — ``daily-checkins``, ``cycle-logs``, ``intimacy-log``,
  ``journal-entries`` (PUT): replaying the same body is naturally a no-op, but the
  receipt still matters. Without it a LATE replay (the phone reconnects after the
  person edited the day on another device) would re-apply the stale body and
  resurrect the old content — last-write-wins cuts both ways.
"""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance
from tests.quota_cases import legacy_create_unit

TODAY = datetime.date.today().isoformat()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _idem(token: str, key: str) -> dict[str, str]:
    return {**_auth(token), "Idempotency-Key": key}


def _recent(minutes_ago: int = 60) -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=minutes_ago)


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


async def _assert_plain_create_replays(client, token, url, body, list_url, key, *, params=None):
    """(a) first call creates, (b) replay answers the receipt and creates nothing,
    (c) a different key creates a second row."""
    first = await client.post(url, json=body, headers=_idem(token, key))
    assert first.status_code == 201, first.text
    created_id = first.json()["id"]

    replay = await client.post(url, json=body, headers=_idem(token, key))
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": created_id, "idempotent_replay": True}
    rows = (await client.get(list_url, params=params, headers=_auth(token))).json()
    assert len(rows) == 1, rows

    second = await client.post(url, json=body, headers=_idem(token, f"{key}-other"))
    assert second.status_code == 201, second.text
    assert second.json()["id"] != created_id
    rows = (await client.get(list_url, params=params, headers=_auth(token))).json()
    assert len(rows) == 2, rows
    return created_id


# --- plain creates -----------------------------------------------------------


@pytest.mark.asyncio
async def test_food_entry_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-food@example.com")
    url = f"/families/{unit_id}/food-entries"
    body = {
        "member_id": self_id,
        "logged_on": TODAY,
        "meal": "breakfast",
        "name": "Porridge",
        "nutrients": {"calories": 300},
    }
    await _assert_plain_create_replays(
        client, token, url, body, url, "food-key-0001", params={"member_id": self_id}
    )


@pytest.mark.asyncio
async def test_meal_preset_log_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-preset@example.com")
    preset = await client.post(
        f"/families/{unit_id}/meal-presets",
        json={
            "member_id": self_id,
            "name": "Usual breakfast",
            "meal": "breakfast",
            "nutrients": {"calories": 450, "protein_g": 24},
        },
        headers=_auth(token),
    )
    assert preset.status_code == 201, preset.text
    url = f"/families/{unit_id}/meal-presets/{preset.json()['id']}/log"
    body = {"member_id": self_id, "logged_on": TODAY}
    await _assert_plain_create_replays(
        client,
        token,
        url,
        body,
        f"/families/{unit_id}/food-entries",
        "preset-key-0001",
        params={"member_id": self_id},
    )


@pytest.mark.asyncio
async def test_stand_test_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-stand@example.com")
    url = f"/families/{unit_id}/stand-tests"
    body = {
        "member_id": self_id,
        "taken_at": _recent().isoformat(),
        "supine_hr": 70,
        "readings": [{"minute": 1, "hr": 110}, {"minute": 10, "hr": 105}],
        "symptoms": ["lightheaded"],
        "fluids": True,
    }
    await _assert_plain_create_replays(client, token, url, body, url, "stand-key-0001")


@pytest.mark.asyncio
async def test_episode_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-episode@example.com")
    url = f"/families/{unit_id}/episodes"
    body = {
        "member_id": self_id,
        "started_at": _recent().isoformat(),
        "kind": "migraine",
        "severity": 7,
        "notes": "left side",
    }
    await _assert_plain_create_replays(client, token, url, body, url, "episode-key-0001")


@pytest.mark.asyncio
async def test_newborn_log_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-newborn@example.com")
    url = f"/families/{unit_id}/newborn-logs"
    body = {
        "member_id": self_id,
        "kind": "bottle",
        "started_at": _recent().isoformat(),
        "volume_ml": 90,
    }
    await _assert_plain_create_replays(client, token, url, body, url, "newborn-key-0001")


@pytest.mark.asyncio
async def test_pregnancy_log_replay_does_not_double_log(client):
    token, unit_id, self_id = await _ctx(client, "idem-pregnancy@example.com")
    due = (datetime.date.today() + datetime.timedelta(days=120)).isoformat()
    preg = await client.post(
        f"/families/{unit_id}/pregnancies",
        json={"member_id": self_id, "due_date": due},
        headers=_auth(token),
    )
    assert preg.status_code == 201, preg.text
    pid = preg.json()["id"]
    url = f"/families/{unit_id}/pregnancy-logs"
    started = _recent()
    body = {
        "pregnancy_id": pid,
        "kind": "kick_session",
        "started_at": started.isoformat(),
        "ended_at": (started + datetime.timedelta(minutes=20)).isoformat(),
        "count": 10,
    }
    await _assert_plain_create_replays(
        client, token, url, body, url, "preg-key-0001", params={"pregnancy_id": pid}
    )


# --- per-(person, day) upserts ------------------------------------------------


@pytest.mark.asyncio
async def test_daily_checkin_replay_does_not_re_apply_a_stale_body(client):
    token, unit_id, self_id = await _ctx(client, "idem-checkin@example.com")
    url = f"/families/{unit_id}/daily-checkins"
    base = {"member_id": self_id, "logged_on": TODAY}

    queued = {**base, "stress": 4, "toggles": {"alcohol": True}}
    first = await client.post(url, json=queued, headers=_idem(token, "checkin-key-0001"))
    assert first.status_code == 201, first.text
    row_id = first.json()["id"]
    # The person edits the same day on another device in the meantime.
    edit = await client.post(url, json={**base, "stress": 2}, headers=_auth(token))
    assert edit.status_code == 201 and edit.json()["id"] == row_id  # per-day upsert
    # The stale queued body replays: receipt only, the edit stands.
    replay = await client.post(url, json=queued, headers=_idem(token, "checkin-key-0001"))
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": row_id, "idempotent_replay": True}
    rows = (await client.get(url, headers=_auth(token))).json()
    assert len(rows) == 1 and rows[0]["stress"] == 2 and rows[0]["toggles"] == {}
    # A different key is an ordinary upsert of that day — still one row.
    other = await client.post(
        url, json={**base, "stress": 5}, headers=_idem(token, "checkin-key-0002")
    )
    assert other.status_code == 201 and other.json()["id"] == row_id
    assert len((await client.get(url, headers=_auth(token))).json()) == 1


@pytest.mark.asyncio
async def test_cycle_log_replay_does_not_re_apply_a_stale_body(client):
    token, unit_id, self_id = await _ctx(client, "idem-cycle@example.com")
    url = f"/families/{unit_id}/cycle-logs"
    base = {"member_id": self_id, "logged_on": TODAY}

    key = _idem(token, "cycle-key-0001")
    first = await client.post(url, json={**base, "flow": "medium"}, headers=key)
    assert first.status_code == 201, first.text
    row_id = first.json()["id"]
    edit = await client.post(
        url,
        json={**base, "flow": "heavy", "expected_updated_at": first.json()["updated_at"]},
        headers=_auth(token),
    )
    assert edit.status_code == 201 and edit.json()["id"] == row_id
    replay = await client.post(url, json={**base, "flow": "medium"}, headers=key)
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": row_id, "idempotent_replay": True}
    rows = (await client.get(url, params={"member_id": self_id}, headers=_auth(token))).json()
    assert len(rows) == 1 and rows[0]["flow"] == "heavy"
    other = await client.post(
        url,
        json={**base, "flow": "light", "expected_updated_at": rows[0]["updated_at"]},
        headers=_idem(token, "cycle-key-0002"),
    )
    assert other.status_code == 201 and other.json()["id"] == row_id


@pytest.mark.asyncio
async def test_intimacy_log_replay_does_not_re_apply_a_stale_body(client):
    token, unit_id, self_id = await _ctx(client, "idem-intimacy@example.com")
    url = f"/families/{unit_id}/intimacy-log"
    base = {"member_id": self_id, "logged_on": TODAY}

    key = _idem(token, "intimacy-key-0001")
    first = await client.post(url, json={**base, "sexual_activity": "protected"}, headers=key)
    assert first.status_code == 201, first.text
    row_id = first.json()["id"]
    edit = await client.post(
        url, json={**base, "sexual_activity": "unprotected"}, headers=_auth(token)
    )
    assert edit.status_code == 201 and edit.json()["id"] == row_id
    replay = await client.post(url, json={**base, "sexual_activity": "protected"}, headers=key)
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": row_id, "idempotent_replay": True}
    rows = (
        await client.get(
            f"/families/{unit_id}/cycle-logs", params={"member_id": self_id}, headers=_auth(token)
        )
    ).json()
    assert len(rows) == 1 and rows[0]["sexual_activity"] == "unprotected"


@pytest.mark.asyncio
async def test_journal_put_replay_answers_200_and_keeps_the_newer_edit(client):
    token, unit_id, self_id = await _ctx(client, "idem-journal@example.com")
    url = f"/families/{unit_id}/journal-entries"
    base = {"member_id": self_id, "entry_date": TODAY}

    key = _idem(token, "journal-key-0001")
    first = await client.put(url, json={**base, "text": "First draft."}, headers=key)
    assert first.status_code == 200, first.text
    row_id = first.json()["id"]
    body = {**base, "text": "Second thoughts.", "expected_updated_at": first.json()["updated_at"]}
    edit = await client.put(url, json=body, headers=_auth(token))
    assert edit.status_code == 200 and edit.json()["id"] == row_id
    replay = await client.put(url, json={**base, "text": "First draft."}, headers=key)
    # The receipt carries the ORIGINAL status — a PUT upsert answers 200, not 201.
    assert replay.status_code == 200, replay.text
    assert replay.json() == {"id": row_id, "idempotent_replay": True}
    rows = (await client.get(url, params={"member_id": self_id}, headers=_auth(token))).json()
    assert len(rows) == 1 and rows[0]["text"] == "Second thoughts."


@pytest.mark.asyncio
async def test_journal_rejected_empty_entry_does_not_consume_key(client):
    token, unit_id, self_id = await _ctx(client, "idem-journal-empty@example.com")
    url = f"/families/{unit_id}/journal-entries"
    base = {"member_id": self_id, "entry_date": TODAY}
    headers = _idem(token, "jo-empty-1")
    rejected = await client.put(url, json={**base, "text": "   "}, headers=headers)
    assert rejected.status_code == 422
    first = await client.put(url, json={**base, "text": "Now with words."}, headers=headers)
    assert first.status_code == 200, first.text
    replay = await client.put(url, json={**base, "text": "Now with words."}, headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}


# --- retention: the receipt must outlive the queue entry it protects -----------


async def _age_and_prune(days: int = 30) -> int:
    """Age every receipt past the legacy window and run the cron's prune."""
    import datetime as dt

    from sqlalchemy import update

    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.services.idempotency import prune_idempotency_keys

    async with db.SessionLocal() as session:
        await session.execute(
            update(IdempotencyKey).values(
                created_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
            )
        )
        await session.commit()
        return await prune_idempotency_keys(session)


@pytest.mark.asyncio
async def test_plain_create_still_replays_after_the_legacy_window(client):
    """A queue entry can sit for longer than seven days — a holiday, a hospital stay,
    travel with no data. Its receipt used to be pruned first, so the replay logged the
    food a second time."""
    token, unit_id, self_id = await _ctx(client, "idem-food-window@example.com")
    url = f"/families/{unit_id}/food-entries"
    body = {"member_id": self_id, "logged_on": TODAY, "name": "Porridge", "nutrients": {}}
    headers = _idem(token, "food-window-key-1")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text

    assert await _age_and_prune() == 0

    replay = await client.post(url, json=body, headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}
    rows = (await client.get(url, params={"member_id": self_id}, headers=_auth(token))).json()
    assert len(rows) == 1, rows


@pytest.mark.asyncio
async def test_upsert_cannot_re_apply_a_stale_body_after_the_legacy_window(client):
    """The worse half of an expired receipt: for a per-day upsert the late replay does
    not add a row, it overwrites the entry the person rewrote on another device."""
    token, unit_id, self_id = await _ctx(client, "idem-journal-window@example.com")
    url = f"/families/{unit_id}/journal-entries"
    base = {"member_id": self_id, "entry_date": TODAY}
    headers = _idem(token, "journal-window-key-1")
    first = await client.put(url, json={**base, "text": "Queued on the plane."}, headers=headers)
    assert first.status_code == 200, first.text
    row_id = first.json()["id"]
    body = {**base, "text": "Rewritten at home.", "expected_updated_at": first.json()["updated_at"]}
    edit = await client.put(url, json=body, headers=_auth(token))
    assert edit.status_code == 200 and edit.json()["id"] == row_id

    assert await _age_and_prune() == 0

    replay = await client.put(url, json={**base, "text": "Queued on the plane."}, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {"id": row_id, "idempotent_replay": True}
    rows = (await client.get(url, params={"member_id": self_id}, headers=_auth(token))).json()
    assert len(rows) == 1 and rows[0]["text"] == "Rewritten at home."


# --- shared invariants ---------------------------------------------------------


@pytest.mark.asyncio
async def test_quicklog_key_cannot_replay_against_another_unit(client):
    """Every discriminator carries the family, so a client replaying against the wrong
    unit is the 409 a bug deserves — never the other unit's receipt."""
    token, unit_id, self_id = await _ctx(client, "idem-ql-unit@example.com")
    body = {"member_id": self_id, "logged_on": TODAY, "name": "Toast", "nutrients": {}}
    headers = _idem(token, "food-unit-scope-1")
    first = await client.post(f"/families/{unit_id}/food-entries", json=body, headers=headers)
    assert first.status_code == 201, first.text
    other_unit = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert other_unit.status_code == 201, other_unit.text
    other_unit_id = other_unit.json()["id"]
    member = await client.post(
        f"/families/{other_unit_id}/members",
        json={"display_name": "Another person"},
        headers=_auth(token),
    )
    assert member.status_code == 201, member.text
    cross_unit = await client.post(
        f"/families/{other_unit_id}/food-entries",
        json={**body, "member_id": member.json()["id"]},
        headers=headers,
    )
    assert cross_unit.status_code == 409


@pytest.mark.asyncio
async def test_key_reuse_across_quicklog_endpoints_conflicts(client):
    token, unit_id, self_id = await _ctx(client, "idem-ql-x@example.com")
    food = await client.post(
        f"/families/{unit_id}/food-entries",
        json={"member_id": self_id, "logged_on": TODAY, "name": "Toast", "nutrients": {}},
        headers=_idem(token, "shared-ql-key-1"),
    )
    assert food.status_code == 201, food.text
    stand = await client.post(
        f"/families/{unit_id}/stand-tests",
        json={"member_id": self_id, "taken_at": _recent().isoformat(), "supine_hr": 70},
        headers=_idem(token, "shared-ql-key-1"),
    )
    assert stand.status_code == 409
    checkin = await client.post(
        f"/families/{unit_id}/daily-checkins",
        json={"member_id": self_id, "logged_on": TODAY, "stress": 3},
        headers=_idem(token, "shared-ql-key-1"),
    )
    assert checkin.status_code == 409


@pytest.mark.asyncio
async def test_food_entry_receipt_and_row_roll_back_together(client, monkeypatch):
    from sqlalchemy import select

    import app.api.nutrition as endpoint
    import app.db as db
    from app.models.idempotency import IdempotencyKey

    token, unit_id, self_id = await _ctx(client, "idem-food-rollback@example.com")
    create = endpoint.create_food_entry
    saw_reservation = False

    async def fail_after_create(session, **kwargs):
        nonlocal saw_reservation
        saw_reservation = (
            await session.execute(select(IdempotencyKey))
        ).scalar_one_or_none() is not None
        await create(session, **kwargs)
        raise RuntimeError("injected failure before commit")

    url = f"/families/{unit_id}/food-entries"
    body = {"member_id": self_id, "logged_on": TODAY, "name": "Soup", "nutrients": {}}
    headers = _idem(token, "food-rollback-key-1")
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, "create_food_entry", fail_after_create)
        failed = await client.post(url, json=body, headers=headers)
        assert failed.status_code == 500
        assert failed.json() == {"detail": "Internal Server Error"}
    assert saw_reservation, "reserve the retry key before creating the row"
    listed = await client.get(url, params={"member_id": self_id}, headers=_auth(token))
    assert listed.json() == []
    async with db.SessionLocal() as session:
        assert (await session.execute(select(IdempotencyKey))).scalars().all() == []
    retry = await client.post(url, json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.json() == {"id": retry.json()["id"], "idempotent_replay": True}
