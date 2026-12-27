"""Device-sealed scheduled reports (ADR-0061).

A device makes the schedule's password and sends only its derived material; any member
device prepares each run ahead (the report sealed under pw_root); the worker mints the link
at the slot and mails it with neutral copy, and never mails a run nobody prepared.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.family_key import FamilyKey
from app.models.outward import BLOB_DELETED, OutwardBlob, ReportScheduleRun
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.schedule import Notification
from app.security import outward_seal as seal
from app.services import report_schedule
from app.services.report_schedule import (
    MAX_DELIVERY_ATTEMPTS,
    NOT_PREPARED_STATUS,
    PASSWORD_REQUIRED_STATUS,
    SKIPPED_NOT_PREPARED_STATUS,
    send_due_report_schedules,
)
from tests.capability_helpers import link_token
from tests.outward_helpers import Device, device_member, open_handle
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_tno_outward_reports import _review_token

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]

RECIPIENT = "doctor-sealed@example.com"
PASSWORD = "PQRSTUVWXYZ2"


def _keys(salt: bytes | None = None) -> tuple[dict, seal.PasswordKeys]:
    salt = salt or os.urandom(16)
    keys = seal.password_keys(PASSWORD, salt)
    wrapped = seal.wrap_under_family_key(
        os.urandom(32), slot=seal.SLOT_STANDARD, secret=keys.pw_root, aad=b"test"
    )
    body = {
        "kdf_salt": seal.b64u(salt),
        "kdf_params": seal.KDF_PARAMS,
        "auth_verifier": seal.b64u(keys.verifier),
        "wrapped_schedule_key": seal.b64u(wrapped),
    }
    return body, keys


async def _template(dev: Device, mid: str) -> str:
    scope = {"sections": ["records"]}
    made = await dev.post(
        f"/families/{dev.fid}/report-templates",
        {
            "member_id": mid,
            "name": "Weekly",
            **scope,
            "review_token": await _review_token(dev, mid, scope),
        },
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _create(dev: Device, mid: str) -> dict:
    """A sealed schedule as created: no keys yet, so password-required and sending nothing."""
    created = await dev.post(
        f"/families/{dev.fid}/report-schedules",
        {
            "template_id": await _template(dev, mid),
            "recipient_email": RECIPIENT,
            "cadence": "weekly",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


async def _set_keys(dev: Device, schedule_id: str, body: dict):  # type: ignore[no-untyped-def]
    path = f"/families/{dev.fid}/report-schedules/{schedule_id}"
    return await dev.client.patch(
        path, json={"sealed_keys": body}, headers=dev.headers("PATCH", path)
    )


async def _schedule(dev: Device, mid: str) -> tuple[dict, seal.PasswordKeys]:
    """Create, then set the device-made keys bound to the real schedule id."""
    created = await _create(dev, mid)
    body, keys = _keys()
    keyed = await _set_keys(dev, created["id"], body)
    assert keyed.status_code == 200, keyed.text
    assert keyed.json()["password_set"] is True
    return keyed.json(), keys


async def _due(schedule_id: str) -> int:
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        assert schedule is not None
        schedule.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
        await session.commit()
        sent = await send_due_report_schedules(session)
        await session.commit()
        return sent


async def _prepare(dev: Device, schedule_id: str, keys: seal.PasswordKeys) -> dict:
    path = f"/families/{dev.fid}/report-schedules/{schedule_id}/runs/prepare"
    prepared = await dev.post(path, None)
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    assert p["run_id"] and p["wrapped_key"] and p["report"]["sections"] is not None
    assert p["purpose"] == "schedule" and p["schedule_id"] == schedule_id and p["member_id"]
    plaintext = seal.frame(
        seal.meta_json(
            as_of=p["as_of"], content_type="application/json", filename=None, subject_label=None
        ),
        json.dumps(p["report"]).encode(),
    )
    envelope = seal.seal(
        purpose="schedule",
        blob_id=uuid.UUID(p["blob_id"]),
        plaintext=plaintext,
        pw_root=keys.pw_root,
    )
    up = await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    assert up.status_code == 204, up.text
    done = await dev.post(
        f"/families/{dev.fid}/report-schedules/{schedule_id}/runs/{p['run_id']}/activate", None
    )
    assert done.status_code == 204, done.text
    return p


async def test_sealed_schedule_round_trip(client, mail):
    dev, mid = await device_member(client, "seal-sched")
    created, keys = await _schedule(dev, mid)
    assert created["sealed"] is True and created["password_set"] is True
    assert created["password_set"] is True
    # The slot arrives with nothing prepared: nothing goes to the recipient; the creator is
    # told in the app and by email.
    assert await _due(created["id"]) == 0
    await mail.flush()
    assert mail.to(RECIPIENT) == []
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule is not None and schedule.last_status == NOT_PREPARED_STATUS
        notices = list(
            await session.scalars(
                select(Notification).where(Notification.kind == "schedule_unprepared")
            )
        )
        assert [str(n.user_id) for n in notices] == [str(dev.reg["user_id"])]
    pending = (await dev.get(f"/families/{dev.fid}/outward/pending")).json()
    assert [s["schedule_id"] for s in pending["schedules"]] == [created["id"]]

    await _prepare(dev, created["id"], keys)
    listed = (await dev.get(f"/families/{dev.fid}/report-schedules")).json()
    assert listed[0]["prepared_as_of"] is not None
    assert (await dev.get(f"/families/{dev.fid}/outward/pending")).json()["schedules"] == []

    assert await _due(created["id"]) == 1
    await mail.flush()
    sent = mail.to(RECIPIENT)
    assert len(sent) == 1
    assert sent[0]["subject"] == "A health report has been shared with you"
    text = sent[0]["text"]
    assert "has shared a health report with you through DossierMD" in text
    assert "enter the password you were given" in text
    assert "Weekly" not in text and PASSWORD not in text
    url = re.search(r"https?://\S+/report#token=\S+", text)
    assert url is not None
    handle = await open_handle(client, "report", link_token(url[0]))
    meta = (await client.post("/capabilities/report/meta", json={}, headers=handle)).json()
    assert meta["sealed"] is True and meta["requires_password"] is True
    assert meta["needs_link_key"] is False and meta["kdf"]["params"] == seal.KDF_PARAMS
    got = await client.post(
        "/capabilities/report/sealed",
        json={},
        headers={**handle, "X-Share-Auth": seal.b64u(keys.auth)},
    )
    assert got.status_code == 200, got.text
    _meta, body = seal.unframe(seal.open_envelope(got.content, pw_root=keys.pw_root))
    assert json.loads(body)["sections"] is not None
    wrong = await client.post(
        "/capabilities/report/sealed",
        json={},
        headers={**handle, "X-Share-Auth": seal.b64u(b"\x01" * 32)},
    )
    assert wrong.status_code == 401


async def test_the_sharing_page_says_when_a_sealed_schedule_has_a_password(client):
    dev, mid = await device_member(client, "seal-sched-overview")
    created = await _create(dev, mid)

    async def protected() -> bool:
        overview = await dev.get(f"/families/{dev.fid}/shares/overview")
        assert overview.status_code == 200, overview.text
        [row] = overview.json()["report_schedules"]
        return row["password_protected"]

    assert await protected() is False
    body, _keys_made = _keys()
    assert (await _set_keys(dev, created["id"], body)).status_code == 200
    assert await protected() is True


async def test_a_sealed_schedule_is_created_without_keys_and_sends_nothing(client, mail):
    """A schedule's key is bound to its id, so a device-held family's create carries none: the
    schedule is sealed and password-required, prepares nothing and mails nothing."""
    dev, mid = await device_member(client, "seal-sched-keys")
    created = await _create(dev, mid)
    assert created["sealed"] is True and created["password_set"] is False
    assert created["last_status"] == PASSWORD_REQUIRED_STATUS
    listed = await dev.get(f"/families/{dev.fid}/report-schedules")
    [row] = [r for r in listed.json() if r["id"] == created["id"]]
    assert row["password_set"] is False and row["last_status"] == PASSWORD_REQUIRED_STATUS
    path = f"/families/{dev.fid}/report-schedules/{created['id']}/runs/prepare"
    early = await dev.post(path, None)
    assert early.status_code == 409 and early.json()["detail"]["code"] == "schedule_not_ready"
    assert await _due(created["id"]) == 0
    await mail.flush()
    assert mail.to(RECIPIENT) == []


async def test_keys_are_refused_on_create(client):
    dev, mid = await device_member(client, "seal-sched-create-keys")
    body, _ = _keys()
    refused = await dev.post(
        f"/families/{dev.fid}/report-schedules",
        {
            "template_id": await _template(dev, mid),
            "recipient_email": RECIPIENT,
            "cadence": "weekly",
            "sealed_keys": body,
        },
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"][0]["type"] == "sealed_keys_on_update"


@pytest.mark.parametrize("bad", ["private_slot", "short", "long"])
async def test_a_malformed_or_private_schedule_key_is_refused(client, bad):
    """The sealed pw_root is exactly one standard-slot wrapped value (61 bytes)."""
    dev, mid = await device_member(client, f"seal-sched-bad-{bad}")
    created = await _create(dev, mid)
    body, keys = _keys()
    wrapped = seal.wrap_under_family_key(
        os.urandom(32),
        slot=seal.SLOT_PRIVATE if bad == "private_slot" else seal.SLOT_STANDARD,
        secret=keys.pw_root,
        aad=b"test",
    )
    if bad == "short":
        wrapped = wrapped[:-1]
    elif bad == "long":
        wrapped = wrapped + b"\x00"
    refused = await _set_keys(
        dev, created["id"], {**body, "wrapped_schedule_key": seal.b64u(wrapped)}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["code"] == "schedule_key_invalid"


async def test_strict_mode_allows_a_sealed_schedule_but_not_an_unsealed_one(client):
    dev, mid = await device_member(client, "seal-sched-strict")
    async with db.SessionLocal() as session:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == dev.fid))
        assert fk is not None
        fk.strict_tno = True
        await session.commit()
    created, _keys_ = await _schedule(dev, mid)
    async with db.SessionLocal() as session:
        legacy = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert legacy is not None
        legacy.sealing = None  # a schedule from before sealing
        legacy.active = False
        await session.commit()
    path = f"/families/{dev.fid}/report-schedules/{created['id']}"
    resumed = await dev.client.patch(
        path, json={"active": True}, headers=dev.headers("PATCH", path)
    )
    assert resumed.status_code == 409
    assert resumed.json()["detail"]["code"] == "strict_tno_schedules_disabled"
    body, _keys2 = _keys()
    resealed = await dev.client.patch(
        path, json={"active": True, "sealed_keys": body}, headers=dev.headers("PATCH", path)
    )
    assert resealed.status_code == 200, resealed.text
    assert resealed.json()["sealed"] is True and resealed.json()["active"] is True


async def test_an_unprepared_slot_is_skipped_after_72_hours(client, mail):
    dev, mid = await device_member(client, "seal-sched-skip")
    created, _keys_ = await _schedule(dev, mid)
    assert await _due(created["id"]) == 0
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule is not None
        schedule.not_prepared_since = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
            hours=73
        )
        await session.commit()
    async with db.SessionLocal() as session:
        assert await send_due_report_schedules(session) == 0
        await session.commit()
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule is not None
        assert schedule.last_status == SKIPPED_NOT_PREPARED_STATUS
        assert schedule.not_prepared_since is None
        next_at = schedule.next_run_at.replace(tzinfo=datetime.UTC)
        assert next_at > datetime.datetime.now(datetime.UTC)
    await mail.flush()
    assert mail.to(RECIPIENT) == []


async def test_editing_a_schedule_clears_its_prepared_run(client):
    dev, mid = await device_member(client, "seal-sched-edit")
    created, keys = await _schedule(dev, mid)
    p = await _prepare(dev, created["id"], keys)
    path = f"/families/{dev.fid}/report-schedules/{created['id']}"
    edited = await dev.client.patch(
        path, json={"cadence": "monthly"}, headers=dev.headers("PATCH", path)
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["prepared_as_of"] is None
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
        assert blob is not None and blob.state == BLOB_DELETED
        assert await session.get(ReportScheduleRun, uuid.UUID(p["run_id"])) is None
    pending = (await dev.get(f"/families/{dev.fid}/outward/pending")).json()
    assert [s["reason"] for s in pending["schedules"]] == ["not_prepared"]


async def test_a_second_device_cannot_prepare_a_leased_run(client):
    dev, mid = await device_member(client, "seal-sched-lease")
    created, _keys_ = await _schedule(dev, mid)
    path = f"/families/{dev.fid}/report-schedules/{created['id']}/runs/prepare"
    first = await dev.post(path, None)
    assert first.status_code == 201, first.text
    second = await dev.post(path, None)
    assert second.status_code == 409 and second.json()["detail"]["code"] == "run_leased"


async def test_run_prepare_refuses_the_private_slot(client):
    dev, mid = await device_member(client, "seal-sched-scope")
    created, _keys_ = await _schedule(dev, mid)
    dev.standard_only = False
    path = f"/families/{dev.fid}/report-schedules/{created['id']}/runs/prepare"
    refused = await dev.post(path, None)
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "grant_scope_too_wide"


async def test_a_refused_sealed_run_is_retried_then_its_copy_is_retired(client, monkeypatch):
    dev, mid = await device_member(client, "seal-sched-refused")
    created, keys = await _schedule(dev, mid)
    p = await _prepare(dev, created["id"], keys)

    async def refuse(**kwargs):
        kwargs["reservation"].refused = True
        return False

    monkeypatch.setattr(report_schedule, "send_link_email", refuse)
    for attempt in range(1, MAX_DELIVERY_ATTEMPTS + 1):
        if attempt == 1:
            assert await _due(created["id"]) == 0
        else:
            async with db.SessionLocal() as session:
                assert await send_due_report_schedules(session) == 0
        async with db.SessionLocal() as session:
            blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
            run = await session.get(ReportScheduleRun, uuid.UUID(p["run_id"]))
            links = list(
                await session.scalars(
                    select(ProfileShareLink).where(ProfileShareLink.family_id == dev.fid)
                )
            )
        assert len(links) == attempt and all(link.revoked_at for link in links)
        assert blob is not None
        if attempt < MAX_DELIVERY_ATTEMPTS:
            assert run is not None and run.state == "prepared"
        else:
            assert run is None and blob.state == BLOB_DELETED
    pending = (await dev.get(f"/families/{dev.fid}/outward/pending")).json()
    assert [s["reason"] for s in pending["schedules"]] == ["not_prepared"]


async def test_a_source_made_private_after_prepare_is_never_sent(client, mail):
    dev, mid = await device_member(client, "seal-sched-private")
    created, keys = await _schedule(dev, mid)
    p = await _prepare(dev, created["id"], keys)
    async with db.SessionLocal() as session:
        from app.models.outward import OutwardSource

        record_id = await session.scalar(
            select(OutwardSource.source_id).where(
                OutwardSource.blob_id == uuid.UUID(p["blob_id"]),
                OutwardSource.kind == "medical_records",
            )
        )
    assert record_id is not None
    dev.standard_only = False
    rpath = f"/families/{dev.fid}/records/{record_id}"
    made = await dev.client.patch(
        rpath, json={"exclude_from_processing": True}, headers=dev.headers("PATCH", rpath)
    )
    assert made.status_code == 200, made.text
    assert await _due(created["id"]) == 0
    await mail.flush()
    assert mail.to(RECIPIENT) == []
    async with db.SessionLocal() as session:
        links = list(
            await session.scalars(
                select(ProfileShareLink).where(ProfileShareLink.family_id == dev.fid)
            )
        )
        assert links == []
