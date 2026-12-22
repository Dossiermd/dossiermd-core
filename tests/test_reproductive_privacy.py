"""Reproductive & sexual-health data is private by default.

A medication (birth control, HRT, PrEP…) marked "Keep private"
(`Supplement.exclude_from_processing`) must never leave through any egress path — the
physician report or the assistant's structured context — the same guarantee
`MedicalRecord.exclude_from_processing` already gives records. Plus: the inherently
reproductive domains (pregnancy, journal) have no report section at all, so they can
never egress through a shared report.
"""

from __future__ import annotations

import uuid

import pytest

from app.schemas import REPORT_SECTIONS
from tests.account_acceptance import valid_acceptance
from tests.event_helpers import resolve_body
from tests.restore_helpers import restore_in_scope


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
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    user_id = me["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id, user_id


async def _add_med(client, token, unit_id, self_id, name, *, private):
    resp = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "kind": "medication",
            "name": name,
            "frequency": "daily",
            "exclude_from_processing": private,
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_exclude_from_processing_round_trips(client):
    """The flag defaults false, can be set at create, is returned on the Out, and toggles on PATCH."""
    token, unit_id, self_id, _ = await _ctx(client, "repro-roundtrip@example.com")

    # Default is false (processed like anything else).
    plain = await _add_med(client, token, unit_id, self_id, "Metformin", private=False)
    assert plain["exclude_from_processing"] is False

    # Set at create.
    priv = await _add_med(client, token, unit_id, self_id, "Levonorgestrel", private=True)
    assert priv["exclude_from_processing"] is True

    # Survives a re-list (decrypted through the boundary again).
    listed = (await client.get(f"/families/{unit_id}/supplements", headers=_auth(token))).json()
    assert next(s for s in listed if s["id"] == priv["id"])["exclude_from_processing"] is True

    # Toggle off via PATCH.
    r = await client.patch(
        f"/families/{unit_id}/supplements/{priv['id']}",
        json={"exclude_from_processing": False},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["exclude_from_processing"] is False


@pytest.mark.asyncio
async def test_private_medication_excluded_from_report(client):
    """A "Keep private" med is filtered out of the physician report; a normal one is included."""
    token, unit_id, self_id, _ = await _ctx(client, "repro-report@example.com")
    await _add_med(client, token, unit_id, self_id, "PUBLIC-VITAMIN", private=False)
    await _add_med(client, token, unit_id, self_id, "SECRET-CONTRACEPTIVE", private=True)

    r = await client.get(
        f"/families/{unit_id}/members/{self_id}/report",
        params={"sections": "supplements"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    names = [s["name"] for s in r.json()["supplements"]]
    assert "PUBLIC-VITAMIN" in names
    assert "SECRET-CONTRACEPTIVE" not in names
    # Belt and braces: the private name is nowhere in the serialized report at all.
    assert "SECRET-CONTRACEPTIVE" not in r.text


@pytest.mark.asyncio
async def test_private_medication_excluded_from_assistant_context(client):
    """The assistant's structured snapshot must exclude a "Keep private" med — the
    `gather_structured_context` docstring promises Tier-2 exclusion, and now meds honor it."""
    token, unit_id, self_id, user_id = await _ctx(client, "repro-assistant@example.com")
    await _add_med(client, token, unit_id, self_id, "PUBLIC-STATIN", private=False)
    await _add_med(client, token, unit_id, self_id, "SECRET-HRT", private=True)

    # Call the assistant context builder directly against the same (StaticPool) test DB.
    from app.db import SessionLocal
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal

    async with SessionLocal() as session:
        chunks = await gather_structured_context(
            session,
            uuid.UUID(unit_id),
            Principal.user(user_id),
            user_id=uuid.UUID(user_id),
            member_id=uuid.UUID(self_id),
        )
    blob = "\n".join(c.text for c in chunks)
    assert "PUBLIC-STATIN" in blob
    assert "SECRET-HRT" not in blob


@pytest.mark.asyncio
async def test_private_medication_excluded_from_global_search(client):
    """Global search skips Tier-2 records/documents; a "Keep private" med is skipped too."""
    token, unit_id, self_id, _ = await _ctx(client, "repro-search@example.com")
    await _add_med(client, token, unit_id, self_id, "FINDABLESUPP", private=False)
    await _add_med(client, token, unit_id, self_id, "HIDDENSUPP", private=True)

    public = (
        await client.get(
            f"/families/{unit_id}/search", params={"q": "FINDABLESUPP"}, headers=_auth(token)
        )
    ).json()
    assert any(h["title"] == "FINDABLESUPP" for h in public["hits"])

    hidden = (
        await client.get(
            f"/families/{unit_id}/search", params={"q": "HIDDENSUPP"}, headers=_auth(token)
        )
    ).json()
    assert not any(h["title"] == "HIDDENSUPP" for h in hidden["hits"])


def test_sensitive_reproductive_domains_have_no_report_section():
    """Pregnancy and journal are among the most sensitive domains; they deliberately have NO
    report section, so they can never egress through a shared physician report. Locking this
    stops a future dev from adding one without a conscious decision."""
    assert "pregnancy" not in REPORT_SECTIONS
    assert "journal" not in REPORT_SECTIONS


async def _reminder_item(client, token, unit_id, self_id, *, private, kind="medication"):
    r = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "kind": kind,
            "name": "PRIVATE-REGIMEN-NAME" if private else "PUBLIC-REGIMEN-NAME",
            "exclude_from_processing": private,
            "reminder_times": ["08:00", "20:00"],
            "frequency": "twice_daily",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _reminder_events(client, token, unit_id, item):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.schedule import CalendarEvent

    async with SessionLocal() as session:
        ids = {
            str(eid)
            for eid in (
                await session.execute(
                    select(CalendarEvent.id).where(
                        CalendarEvent.family_id == uuid.UUID(unit_id),
                        CalendarEvent.supplement_id == uuid.UUID(item["id"]),
                    )
                )
            ).scalars()
        }
    r = await client.get(f"/families/{unit_id}/events", headers=_auth(token))
    assert r.status_code == 200, r.text
    return [e for e in r.json() if e["id"] in ids]


async def _legacy_reminder_titles(unit_id, user_id, item, *, unreadable=False):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.schedule import CalendarEvent
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    async with SessionLocal() as session:
        events = (
            (
                await session.execute(
                    select(CalendarEvent).where(
                        CalendarEvent.supplement_id == uuid.UUID(item["id"])
                    )
                )
            )
            .scalars()
            .all()
        )
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.user(user_id), reason="seed legacy reminders"
        ) as cipher:
            for event in events:
                event.title_ciphertext = (
                    b"unreadable"
                    if unreadable
                    else cipher.encrypt_str(
                        f"Take {item['name']}", context=event.aad_context("title_ciphertext")
                    )
                )
        await session.commit()


@pytest.mark.parametrize(
    "kind,title",
    [
        ("medication", "Medication reminder"),
        ("supplement", "Supplement reminder"),
    ],
)
async def test_private_reminder_create_rename_and_schedule_stay_neutral(client, kind, title):
    token, fid, mid, _ = await _ctx(client, f"reminder-{kind}@example.com")
    item = await _reminder_item(client, token, fid, mid, private=True, kind=kind)
    events = await _reminder_events(client, token, fid, item)
    assert len(events) == 2
    assert {e["title"] for e in events} == {title}
    for edit in ({"name": "RENAMED-PRIVATE"}, {"reminder_times": ["09:00", "21:00"]}):
        r = await client.patch(
            f"/families/{fid}/supplements/{item['id']}", json=edit, headers=_auth(token)
        )
        assert r.status_code == 200, r.text
        assert {e["title"] for e in await _reminder_events(client, token, fid, item)} == {title}


async def test_privacy_flip_retitles_existing_reminders_including_history(client):
    from app.db import SessionLocal
    from app.models.schedule import CalendarEvent, EventStatus

    token, fid, mid, _ = await _ctx(client, "reminder-flip@example.com")
    item = await _reminder_item(client, token, fid, mid, private=False)
    events = await _reminder_events(client, token, fid, item)
    ids = {e["id"] for e in events}
    async with SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(events[0]["id"]))
        event.status = EventStatus.completed
        await session.commit()
    for private, title in ((True, "Medication reminder"), (False, f"Take {item['name']}")):
        r = await client.patch(
            f"/families/{fid}/supplements/{item['id']}",
            json={"exclude_from_processing": private},
            headers=_auth(token),
        )
        assert r.status_code == 200, r.text
        events = await _reminder_events(client, token, fid, item)
        assert {e["id"] for e in events} == ids
        assert {e["title"] for e in events} == {title}


async def test_privacy_flip_publishes_event_refresh_after_commit(client, monkeypatch):
    from app.deps import get_redis
    from app.main import app
    from tests.test_family_realtime import _Bus, _committed_before_first_publish, _track_commits

    token, fid, mid, _ = await _ctx(client, "reminder-refresh@example.com")
    item = await _reminder_item(client, token, fid, mid, private=False)
    bus = _Bus()
    _track_commits(monkeypatch, bus)
    app.dependency_overrides[get_redis] = lambda: bus
    try:
        for private in (True, False):
            bus.events.clear()
            bus.log.clear()
            r = await client.patch(
                f"/families/{fid}/supplements/{item['id']}",
                json={"exclude_from_processing": private},
                headers=_auth(token),
            )
            assert r.status_code == 200, r.text
            assert (fid, "events") in bus.events
            assert (fid, "notifications") in bus.events
            assert _committed_before_first_publish(bus.log), bus.log
    finally:
        app.dependency_overrides.pop(get_redis, None)


async def test_v1_filters_private_reminders_before_decryption_and_limit(client):
    from tests.test_api_v1 import _mint

    token, fid, mid, uid = await _ctx(client, "reminder-v1@example.com")
    public = await _reminder_item(client, token, fid, mid, private=False)
    private = await _reminder_item(client, token, fid, mid, private=True)
    # A private title that cannot decrypt proves the SQL filter precedes decryption.
    await _legacy_reminder_titles(fid, uid, private, unreadable=True)
    pat = await _mint(client, token, ["events:read"])
    r = await client.get(
        "/api/v1/events", params={"limit": 1, "member_id": mid}, headers=_auth(pat)
    )
    assert r.status_code == 200, r.text
    assert len(r.json()) == 1
    assert r.json()[0]["title"] == f"Take {public['name']}"
    assert private["name"] not in r.text


async def test_search_skips_legacy_private_reminder_before_decryption(client):
    from app.services import search_index

    token, fid, mid, uid = await _ctx(client, "reminder-search@example.com")
    private = await _reminder_item(client, token, fid, mid, private=True)
    await _legacy_reminder_titles(fid, uid, private)
    search_index.clear_all()
    r = await client.get(
        f"/families/{fid}/search", params={"q": private["name"]}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    assert r.json()["hits"] == []


async def test_search_rechecks_private_reminders_in_a_stale_index(client, monkeypatch):
    from app.services import search_index

    token, fid, mid, _ = await _ctx(client, "reminder-stale-search@example.com")
    public = await _reminder_item(client, token, fid, mid, private=False)
    search_index.clear_all()
    r = await client.get(
        f"/families/{fid}/search", params={"q": public["name"]}, headers=_auth(token)
    )
    assert any(h["kind"] == "event" for h in r.json()["hits"])
    # A different API worker can retain the pre-privacy index until its TTL expires.
    monkeypatch.setattr(search_index, "invalidate", lambda *_: None)
    r = await client.patch(
        f"/families/{fid}/supplements/{public['id']}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    r = await client.get(
        f"/families/{fid}/search", params={"q": public["name"]}, headers=_auth(token)
    )
    assert r.json()["hits"] == []


async def test_private_reminder_backfill_is_bounded_idempotent_and_preserves_public(client):
    from app.db import SessionLocal
    from app.security.principal import Principal
    from app.services.supplement import backfill_private_reminder_titles

    token, fid, mid, uid = await _ctx(client, "reminder-backfill@example.com")
    private = await _reminder_item(client, token, fid, mid, private=True)
    public = await _reminder_item(client, token, fid, mid, private=False)
    await _legacy_reminder_titles(fid, uid, private)
    async with SessionLocal() as session:
        assert (
            await backfill_private_reminder_titles(
                session, uuid.UUID(fid), Principal.worker("test-backfill"), batch_size=1
            )
            == 2
        )
        assert (
            await backfill_private_reminder_titles(
                session, uuid.UUID(fid), Principal.worker("test-backfill"), batch_size=1
            )
            == 0
        )
    assert {e["title"] for e in await _reminder_events(client, token, fid, private)} == {
        "Medication reminder"
    }
    assert {e["title"] for e in await _reminder_events(client, token, fid, public)} == {
        f"Take {public['name']}"
    }
    _, empty_fid, _, _ = await _ctx(client, "reminder-empty-backfill@example.com")
    async with SessionLocal() as session:
        assert (
            await backfill_private_reminder_titles(
                session, uuid.UUID(empty_fid), Principal.worker("test-backfill")
            )
            == 0
        )


async def test_worker_startup_enqueues_private_reminder_repair(client, monkeypatch, caplog):
    from unittest.mock import AsyncMock, call

    import app.db as db
    from app.worker import main as worker
    from tests.test_family_realtime import _Bus, _committed_before_first_publish, _track_commits

    token, fid, mid, uid = await _ctx(client, "reminder-worker-backfill@example.com")
    private = await _reminder_item(client, token, fid, mid, private=True)
    await _legacy_reminder_titles(fid, uid, private)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(worker, "enqueue_icd10_first_import", AsyncMock())  # unrelated startup job
    bus = _Bus()
    bus.enqueue_job = AsyncMock()
    _track_commits(monkeypatch, bus)
    with caplog.at_level("INFO"):
        await worker.on_startup({"redis": bus})
        # Startup also enqueues other repairs (e.g. the canonical measurement backfill); this
        # test owns only the private reminder title repair, which must be enqueued exactly once.
        reminder = call(
            "private_reminder_title_backfill", _job_id="repair:private_reminder_titles_v1"
        )
        assert bus.enqueue_job.await_args_list.count(reminder) == 1
        assert {e["title"] for e in await _reminder_events(client, token, fid, private)} == {
            f"Take {private['name']}"
        }
        assert await worker.private_reminder_title_backfill({"redis": bus}) == 2
    assert {e["title"] for e in await _reminder_events(client, token, fid, private)} == {
        "Medication reminder"
    }
    assert "private reminder title backfill finished" in caplog.text
    assert private["name"] not in caplog.text
    assert (fid, "events") in bus.events
    assert (fid, "notifications") in bus.events
    assert _committed_before_first_publish(bus.log), bus.log


async def test_calendar_edit_cannot_restore_private_reminder_name(client):
    token, fid, mid, _ = await _ctx(client, "reminder-calendar-edit@example.com")
    item = await _reminder_item(client, token, fid, mid, private=False)
    event = (await _reminder_events(client, token, fid, item))[0]
    r = await client.patch(
        f"/families/{fid}/supplements/{item['id']}",
        json={"exclude_from_processing": True},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    # A form opened before the privacy flip saves its stale title with a schedule edit.
    r = await client.patch(
        f"/families/{fid}/events/{event['id']}",
        json={"title": event["title"], "scheduled_time": "09:00"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Medication reminder"
    assert {e["title"] for e in await _reminder_events(client, token, fid, item)} == {
        "Medication reminder"
    }


async def test_search_drops_deleted_private_reminders_from_stale_index(client, monkeypatch):
    from app.services import search_index

    token, fid, mid, _ = await _ctx(client, "reminder-deleted-search@example.com")
    item = await _reminder_item(client, token, fid, mid, private=False)
    search_index.clear_all()
    r = await client.get(
        f"/families/{fid}/search", params={"q": item["name"]}, headers=_auth(token)
    )
    assert any(h["kind"] == "event" for h in r.json()["hits"])
    monkeypatch.setattr(search_index, "invalidate", lambda *_: None)
    r = await client.patch(
        f"/families/{fid}/supplements/{item['id']}",
        json={"exclude_from_processing": True, "reminder_times": ["09:00", "21:00"]},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    r = await client.get(
        f"/families/{fid}/search", params={"q": item["name"]}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    assert r.json()["hits"] == []


async def test_completed_reminder_repair_only_reads_marker(client, monkeypatch):
    from unittest.mock import AsyncMock

    import app.db as db
    from app.models.instance_setting import InstanceSetting
    from app.security.envelope import FamilyCipher
    from app.security.kms import get_kms
    from app.worker import main as worker

    token, fid, mid, _ = await _ctx(client, "reminder-completed-repair@example.com")
    await _reminder_item(client, token, fid, mid, private=True)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.private_reminder_title_backfill({"redis": None}) == 0
    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, "private_reminder_titles_v1")
        assert marker is not None and marker.value == {"completed": True}

    def unexpected_decrypt(*_a, **_k):
        pytest.fail("a completed repair must not decrypt any title")

    monkeypatch.setattr(FamilyCipher, "decrypt_str", unexpected_decrypt)
    unwrap = AsyncMock(wraps=get_kms().unwrap_async)
    monkeypatch.setattr(get_kms(), "unwrap_async", unwrap)
    enqueue = AsyncMock()
    from types import SimpleNamespace

    ctx = {"redis": SimpleNamespace(enqueue_job=enqueue)}
    assert await worker.private_reminder_title_backfill(ctx) == 0
    await worker.enqueue_private_reminder_title_backfill(ctx)
    monkeypatch.setattr(worker, "enqueue_icd10_first_import", AsyncMock())  # unrelated startup job
    await worker.on_startup(ctx)
    # Other startup repairs may still be enqueued; the completed reminder repair must not be.
    assert not [
        c for c in enqueue.await_args_list if c.args[:1] == ("private_reminder_title_backfill",)
    ]
    unwrap.assert_not_awaited()


async def test_failed_reminder_repair_retries_without_completion_marker(client, monkeypatch):
    import app.db as db
    from app.models.instance_setting import InstanceSetting
    from app.worker import main as worker

    token, fid, mid, uid = await _ctx(client, "reminder-failed-repair@example.com")
    item = await _reminder_item(client, token, fid, mid, private=True)
    await _legacy_reminder_titles(fid, uid, item, unreadable=True)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    assert await worker.private_reminder_title_backfill({"redis": None}) == 0
    async with db.SessionLocal() as session:
        assert await session.get(InstanceSetting, "private_reminder_titles_v1") is None
    await _legacy_reminder_titles(fid, uid, item)
    assert await worker.private_reminder_title_backfill({"redis": None}) == 2
    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, "private_reminder_titles_v1")
        assert marker is not None and marker.value == {"completed": True}


async def test_backup_restore_normalizes_private_reminders_before_commit(client, db_session):
    from unittest.mock import AsyncMock

    import app.db as db
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.models.schedule import CalendarEvent
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, fid, mid, recovery = await backup_ctx(client, "reminder-restore@example.com")
    uid = (await client.get("/me", headers=_auth(token))).json()["id"]
    private = await _reminder_item(client, token, fid, mid, private=True)
    await _legacy_reminder_titles(fid, uid, private)
    async with db.SessionLocal() as source:
        spool, _ = await create_backup_archive(
            source, uuid.UUID(fid), Principal.worker("test-backup")
        )
        data = spool.read()
        spool.close()
    db_session.commit = AsyncMock(wraps=db_session.commit)
    await restore_in_scope(
        restore_backup_archive, db_session, data, recovery, Principal.worker("test-restore")
    )
    db_session.commit.assert_not_awaited()
    from sqlalchemy import select

    events = list(
        (
            await db_session.execute(
                select(CalendarEvent).where(CalendarEvent.family_id == uuid.UUID(fid))
            )
        ).scalars()
    )
    async with open_family_cipher(
        db_session, uuid.UUID(fid), Principal.worker("test-read"), reason="read restored reminders"
    ) as cipher:
        assert {
            cipher.decrypt_str(e.title_ciphertext, context=e.aad_context("title_ciphertext"))
            for e in events
        } == {"Medication reminder"}


@pytest.mark.parametrize("private", [True, False])
async def test_linked_event_creation_uses_current_regimen_title(client, private):
    import datetime

    from app.db import SessionLocal
    from app.models.schedule import EventType
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services.schedule import EventContent, create_event, decrypt_event

    token, fid, mid, uid = await _ctx(client, f"reminder-service-create-{private}@example.com")
    item = await _reminder_item(client, token, fid, mid, private=private)
    async with SessionLocal() as session:
        event = await create_event(
            session,
            family_id=uuid.UUID(fid),
            member_id=uuid.UUID(mid),
            event_type=EventType.supplement,
            scheduled_for=datetime.date.today(),
            scheduled_time=None,
            content=EventContent(title="STALE-NAMED-TITLE", notes=None, location=None),
            recurrence_interval=None,
            recurrence_unit=None,
            reminder_days_before=0,
            record_id=None,
            supplement_id=uuid.UUID(item["id"]),
            principal=Principal.user(uid),
        )
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.user(uid), reason="check linked event creation"
        ) as cipher:
            assert decrypt_event(cipher, event).title == (
                "Medication reminder" if private else f"Take {item['name']}"
            )


async def test_recurring_linked_event_cannot_copy_legacy_private_title(client):
    from app.db import SessionLocal
    from app.models.schedule import CalendarEvent, EventType

    token, fid, mid, uid = await _ctx(client, "reminder-recurring-title@example.com")
    item = await _reminder_item(client, token, fid, mid, private=True)
    event = (await _reminder_events(client, token, fid, item))[0]
    # A linked event changed to another calendar type follows the spawn-next path.
    async with SessionLocal() as session:
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        row.event_type = EventType.appointment
        await session.commit()
    await _legacy_reminder_titles(fid, uid, item)
    r = await client.post(
        f"/families/{fid}/events/{event['id']}/resolve",
        json=await resolve_body(event["id"]),
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["id"] != event["id"]
    assert r.json()["title"] == "Medication reminder"
    events = await _reminder_events(client, token, fid, item)
    assert next(e for e in events if e["id"] == event["id"])["title"] == "Medication reminder"


async def test_living_resolve_normalizes_legacy_private_reminder(client):
    token, fid, mid, uid = await _ctx(client, "reminder-living-title@example.com")
    item = await _reminder_item(client, token, fid, mid, private=True)
    event = (await _reminder_events(client, token, fid, item))[0]
    await _legacy_reminder_titles(fid, uid, item)
    r = await client.post(
        f"/families/{fid}/events/{event['id']}/resolve",
        json=await resolve_body(event["id"]),
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["id"] == event["id"]
    assert r.json()["title"] == "Medication reminder"
    events = await _reminder_events(client, token, fid, item)
    assert next(e for e in events if e["id"] == event["id"])["title"] == "Medication reminder"


async def test_forwarded_mail_edit_cannot_restore_private_reminder_name(client):
    import datetime

    from app.db import SessionLocal
    from app.models.schedule import CalendarEvent
    from app.schemas.inbound_mail import InboxFileAppointment, InboxProposalOut
    from app.security.boundary import open_family_cipher
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services.inbound_mail.filing import _apply_appointments

    token, fid, mid, uid = await _ctx(client, "reminder-email-edit@example.com")
    item = await _reminder_item(client, token, fid, mid, private=True)
    event = (await _reminder_events(client, token, fid, item))[0]
    proposal = InboxProposalOut(
        proposal_id="txt:0",
        kind="reschedule",
        date=datetime.date.today(),
        title=f"Take {item['name']}",
        confidence=1,
        source="text",
    )
    action = InboxFileAppointment(
        proposal_id=proposal.proposal_id, action="update", event_id=uuid.UUID(event["id"])
    )
    async with SessionLocal() as session:
        # file_item already takes this lock before reading its target events, and hands its
        # writes the one cipher its phase 3 opened.
        await acquire_family_crypto_lock(session, uuid.UUID(fid), blocking=True)
        row = await session.get(CalendarEvent, uuid.UUID(event["id"]))
        async with open_family_cipher(
            session, uuid.UUID(fid), Principal.user(uid), reason="file forwarded email"
        ) as cipher:
            await _apply_appointments(
                session,
                family_id=uuid.UUID(fid),
                member_id=uuid.UUID(mid),
                wanted=[(proposal, action)],
                uid_hashes={},
                targets={row.id: row},
                link_doc_id=None,
                principal=Principal.user(uid),
                cipher=cipher,
            )
        await session.commit()
    events = await _reminder_events(client, token, fid, item)
    assert {e["title"] for e in events} == {"Medication reminder"}


pytestmark = pytest.mark.usefixtures("host_restore_runner")


async def test_voice_private_vocabulary_never_decrypts_candidates(client, monkeypatch):
    import app.services.supplement as service

    token, fid, mid, _ = await _ctx(client, "regimen-private-vocabulary@example.com")
    await _add_med(client, token, fid, mid, "Private collision sentinel", private=True)
    await _add_med(client, token, fid, mid, "Ramipril", private=False)
    real = service.decrypt_payload

    def public_only(cipher, supp):
        assert not supp.exclude_from_processing
        return real(cipher, supp)

    monkeypatch.setattr(service, "decrypt_payload", public_only)
    response = await client.post(
        f"/families/{fid}/voice-intent", json={"text": "took my ramipril"}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["supplement_name"] == "Ramipril"
    assert "Private collision sentinel" not in response.text


@pytest.mark.asyncio
async def test_optin_does_not_admit_private_records_or_events(client, monkeypatch):
    import datetime

    from sqlalchemy import select

    import app.db as db
    import app.services.search_index as index_module
    from app.models.schedule import CalendarEvent
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    record = await client.post(
        f"/families/{case.family}/records",
        headers=_auth(case.token),
        json={
            "member_id": case.member,
            "record_type": "condition",
            "title": "Zinnia sentinel record",
            "exclude_from_processing": True,
        },
    )
    assert record.status_code == 201
    patched = await client.patch(
        f"/families/{case.family}/supplements/{case.own_id}",
        headers=_auth(case.token),
        json={"reminder_times": ["08:00"]},
    )
    assert patched.status_code == 200
    event_id = patched.json()["reminder_event_id"]
    assert event_id
    # Freeze the event's date; naming a private regimen must not introduce its event.
    async with db.SessionLocal() as session:
        event = await session.scalar(
            select(CalendarEvent).where(CalendarEvent.id == uuid.UUID(event_id))
        )
        event.scheduled_for = datetime.date(2026, 9, 7)
        await session.commit()
    original = index_module._entries

    def forbid_private_record(
        cipher,
        names,
        records,
        supps,
        providers,
        foods,
        sessions_,
        ex_rows,
        events,
        lab_panels,
        docs,
        settings,
    ):
        assert record.json()["id"] not in {str(row.id) for row in records}
        assert event_id not in {str(row.id) for row in events}
        return original(
            cipher,
            names,
            records,
            supps,
            providers,
            foods,
            sessions_,
            ex_rows,
            events,
            lab_panels,
            docs,
            settings,
        )

    monkeypatch.setattr(index_module, "_entries", forbid_private_record)
    response = await case.search(client, include=True)
    assert response.status_code == 200
    ids = {h["id"] for h in response.json()["hits"]}
    assert case.own_id in ids
    assert record.json()["id"] not in ids
    assert event_id not in ids
    reminders = await case.search(client, include=True, q="reminder")
    assert event_id not in {h["id"] for h in reminders.json()["hits"]}


@pytest.mark.asyncio
async def test_foreign_path_family_never_reads_private_regimen(client, monkeypatch):
    from contextlib import asynccontextmanager

    import app.api.search as search_api
    from tests.regimen_search_cases import make_private_search_case

    case = await make_private_search_case(client)
    token, _, _, _ = await _ctx(client, "s05-outsider@example.com")
    opens = []

    @asynccontextmanager
    async def forbidden(*args, **kwargs):
        opens.append(True)
        raise AssertionError("foreign family opened a private boundary")
        yield  # pragma: no cover

    monkeypatch.setattr(search_api, "open_family_cipher", forbidden, raising=False)
    response = await client.get(
        f"/families/{case.family}/search",
        headers=_auth(token),
        params={
            "q": "Zinnia sentinel",
            "include_own_private_regimen": "true",
            "member_id": case.member,
            "owner": "true",
        },
    )
    assert response.status_code == 403
    assert opens == []
    assert "Zinnia sentinel" not in response.text


@pytest.mark.security_foundation
async def test_voice_vocabulary_locks_sources_before_decryption(client, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    import app.services.supplement as service

    token, fid, mid, _ = await _ctx(client, "voice-source-lock@example.com")
    await _add_med(client, token, fid, mid, "Ramipril", private=False)
    execute, decrypt = AsyncSession.execute, service.decrypt_payload
    locked = False

    async def observed(session, statement, *args, **kwargs):
        nonlocal locked
        result = await execute(session, statement, *args, **kwargs)
        if getattr(statement, "_for_update_arg", None) is not None and any(
            getattr(table, "name", None) == "supplements" for table in statement.get_final_froms()
        ):
            locked = True
        return result

    def decrypted(cipher, supp):
        assert locked, "processing selected ciphertext before locking source metadata"
        return decrypt(cipher, supp)

    monkeypatch.setattr(AsyncSession, "execute", observed)
    monkeypatch.setattr(service, "decrypt_payload", decrypted)
    response = await client.post(
        f"/families/{fid}/voice-intent", json={"text": "took my ramipril"}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["supplement_name"] == "Ramipril"


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("default_private", [False, True])
@pytest.mark.parametrize("explicit", [None, False, True])
@pytest.mark.parametrize(
    "path", ["record", "supplement", "canonical_record", "canonical_supplement"]
)
async def test_creation_omission_preserves_explicit_choice(client, default_private, explicit, path):
    import datetime

    from app import db
    from app.models.record import MedicalRecord, RecordType
    from app.models.supplement import Supplement
    from app.schemas import SupplementCreate
    from app.security.principal import Principal
    from app.services.records import create_record
    from app.services.supplement import create_supplement

    token, fid, mid, uid = await _ctx(client, "creation-default@example.com")
    changed = await client.patch(
        f"/units/{fid}", json={"default_private": default_private}, headers=_auth(token)
    )
    assert changed.status_code == 200, changed.text
    flag = {} if explicit is None else {"exclude_from_processing": explicit}
    expected = default_private if explicit is None else explicit
    if path.startswith("canonical"):
        async with db.SessionLocal() as session:
            common = dict(family_id=uuid.UUID(fid), principal=Principal.user(uid))
            if path == "canonical_record":
                row = await create_record(
                    session,
                    **common,
                    member_id=uuid.UUID(mid),
                    record_type=RecordType.condition,
                    title="CREATION-SECRET",
                    **flag,
                )
            else:
                row = await create_supplement(
                    session,
                    **common,
                    req=SupplementCreate(member_id=uuid.UUID(mid), name="CREATION-SECRET", **flag),
                    today=datetime.date(2026, 10, 1),
                )
            await session.commit()
            row_id = row.id
    else:
        body = {"member_id": mid, **flag}
        body.update(
            {"record_type": "condition", "title": "CREATION-SECRET"}
            if path == "record"
            else {"name": "CREATION-SECRET"}
        )
        response = await client.post(
            f"/families/{fid}/{'records' if path == 'record' else 'supplements'}",
            json=body,
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
        row_id = uuid.UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord if path.endswith("record") else Supplement, row_id)
        assert row.exclude_from_processing is expected


@pytest.mark.asyncio
async def test_named_self_search_does_not_enrich_processing(client, monkeypatch):
    from dataclasses import asdict

    from app.db import SessionLocal
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal
    from app.services import search_index
    from tests.regimen_search_cases import (
        assert_private_absent,
        forbid_private_decrypt,
        make_egress_case,
    )

    case = await make_egress_case(client)
    # Even a co-member's direct authorized read still contains the private record.
    direct = await client.get(
        f"/families/{case.family}/supplements", headers=_auth(case.other_token)
    )
    assert direct.status_code == 200, direct.text
    assert "Zinnia private name" in direct.text
    attempts = forbid_private_decrypt(monkeypatch, case)
    search_index.invalidate(case.family)
    async with SessionLocal() as session:
        principal = Principal.user(str(case.user_id))
        index = await search_index.get_family_index(session, uuid.UUID(case.family), principal)
        assert_private_absent(
            str([asdict(entry) for entry in index.entries])
        )  # entries AND their search haystacks
        chunks = await gather_structured_context(
            session,
            uuid.UUID(case.family),
            principal,
            user_id=case.user_id,
            member_id=uuid.UUID(case.member),
        )
        text = "\n".join(chunk.text for chunk in chunks)
        assert "Zinnia sentinel public" in text
        assert_private_absent(text)
    public = await case.search(client, q="Zinnia")
    assert public.status_code == 200, public.text
    assert "Zinnia sentinel public" in public.text
    assert_private_absent(public.text)
    report = await client.get(
        f"/families/{case.family}/members/{case.member}/report",
        params={"sections": "supplements"},
        headers=_auth(case.token),
    )
    assert report.status_code == 200, report.text
    assert "Zinnia sentinel public" in report.text
    assert_private_absent(report.text)
    assert attempts == []


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("default_private", [False, True])
@pytest.mark.parametrize("explicit", [None, False, True])
@pytest.mark.parametrize("path", ["document", "collection", "lab_panel"])
async def test_upload_and_panel_omission_follow_private_by_default(
    client, default_private, explicit, path
):
    """The phone apps send no privacy flag on an upload, and manual lab entry may omit it:
    an omitted flag follows the family's "Private by default", an explicit one wins."""
    from sqlalchemy import select

    from app import db
    from app.models.document import Document
    from app.models.lab import LabPanel

    token, fid, mid, _uid = await _ctx(client, "upload-default@example.com")
    changed = await client.patch(
        f"/units/{fid}", json={"default_private": default_private}, headers=_auth(token)
    )
    assert changed.status_code == 200, changed.text
    expected = default_private if explicit is None else explicit
    if path == "lab_panel":
        body = {
            "member_id": mid,
            "panel_type": "custom",
            "panel_name": "CREATION-SECRET",
            "collected_on": "2026-10-01",
        }
        if explicit is not None:
            body["exclude_from_processing"] = explicit
        response = await client.post(f"/families/{fid}/lab-panels", json=body, headers=_auth(token))
        assert response.status_code == 201, response.text
        async with db.SessionLocal() as session:
            row = await session.get(LabPanel, uuid.UUID(response.json()["id"]))
            assert row.exclude_from_processing is expected
        return
    form = {"member_id": mid}
    if explicit is not None:
        form["exclude_from_processing"] = "true" if explicit else "false"
    if path == "document":
        response = await client.post(
            f"/families/{fid}/documents",
            files={"file": ("readings.txt", b"Weight: 82 kg\n", "text/plain")},
            data={**form, "document_type": "other"},
            headers=_auth(token),
        )
    else:
        response = await client.post(
            f"/families/{fid}/collections",
            files=[("files", ("a.txt", b"one\n", "text/plain"))],
            data={**form, "name": "Study"},
            headers=_auth(token),
        )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        rows = (
            (await session.execute(select(Document).where(Document.family_id == uuid.UUID(fid))))
            .scalars()
            .all()
        )
        assert rows and all(row.exclude_from_processing is expected for row in rows)
