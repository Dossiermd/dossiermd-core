"""Share-link passwords are returned once and never travel with the emailed link."""

import datetime
import re
import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.report import ProfileShareLink, ReportSchedule
from app.services.report_schedule import send_due_report_schedules
from tests.capability_client import report_content
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    post_link,
    reviewed_template,
)
from tests.test_share_links import _auth, _ctx, _upload

pytestmark = pytest.mark.usefixtures("enforced_mode")


async def _schedule(client, token, fid, mid, *, shows_password=True, key=None):
    template = await reviewed_template(
        client,
        fid,
        {"member_id": mid, "name": "Weekly summary", "sections": ["profile"]},
        _auth(token),
    )
    assert template.status_code == 201, template.text
    body = {
        "template_id": template.json()["id"],
        "recipient_email": "recipient@example.com",
        "cadence": "weekly",
    }
    if shows_password is not None:
        body["shows_password"] = shows_password
    response = await client.post(
        f"/families/{fid}/report-schedules",
        json=body,
        headers={**_auth(token), **({"Idempotency-Key": key} if key else {})},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _run(schedule_id):
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(schedule_id))
        schedule.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=30)
        await session.commit()
        sent = await send_due_report_schedules(session)
        await session.commit()
        return sent


@pytest.mark.parametrize("path", ["document", "collection", "report", "intake", "schedule"])
async def test_email_never_carries_link_password(client, mail, monkeypatch, path):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    token, fid, mid = await _ctx(client, f"separate-{path}@example.com")
    if path == "schedule":
        created = await _schedule(client, token, fid, mid)
        assert await _run(created["id"]) == 1
        await mail.flush()
        url = re.search(r"https?://\S+/report#token=\S+", mail.sent[-1]["text"])[0]
    else:
        if path == "document":
            doc_id = await _upload(client, token, fid, mid)
            endpoint = f"documents/{doc_id}/share-links"
        elif path == "collection":
            response = await client.post(
                f"/families/{fid}/collections",
                data={"member_id": mid, "name": "Synthetic study", "document_type": "imaging"},
                files=[("files", ("scan.dcm", b"DICM" + b"0" * 64, "application/dicom"))],
                headers=_auth(token),
            )
            assert response.status_code == 201, response.text
            endpoint = f"collections/{response.json()['id']}/share-links"
        else:
            endpoint = f"members/{mid}/{'report' if path == 'report' else 'intake'}-links"
        response = await post_link(
            client,
            f"/families/{fid}/{endpoint}",
            {"recipient_email": "recipient@example.com", "password_protect": True},
            _auth(token),
        )
        assert response.status_code == 201, response.text
        created = response.json()
        assert created["emailed"] is True
        url = created["url"]
        listed = (await client.get(f"/families/{fid}/{endpoint}", headers=_auth(token))).json()
        assert all(not link.get("password") for link in listed)
    password = created["password"]
    assert password
    await mail.flush()
    messages = mail.to("recipient@example.com")
    assert len(messages) == 1
    assert url in messages[0]["text"]
    assert "separately" in messages[0]["text"]
    for message in mail.sent:
        assert password not in message["subject"] + message["text"]


async def test_schedule_password_returned_once_and_replaced(client, mail, monkeypatch):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    token, fid, mid = await _ctx(client, "schedule-password@example.com")
    created = await _schedule(client, token, fid, mid)
    password = created["password"]
    schedules = f"/families/{fid}/report-schedules"
    listed = (await client.get(schedules, headers=_auth(token))).json()
    assert "password" not in listed[0]
    assert "password_hash" not in listed[0]
    updated = await client.patch(
        f"{schedules}/{created['id']}", json={"active": True}, headers=_auth(token)
    )
    assert "password" not in updated.json()
    assert await _run(created["id"]) == 1
    old_url = re.search(r"https?://\S+/report#token=(\S+)", mail.sent[-1]["text"])[1]
    view = await report_content(client, old_url, password=password)
    assert view.status_code == 200, view.text

    replaced = await client.post(f"{schedules}/{created['id']}/password", headers=_auth(token))
    assert replaced.status_code == 200, replaced.text
    new_password = replaced.json()["password"]
    assert new_password and new_password != password
    assert await _run(created["id"]) == 1
    new_url = re.search(r"https?://\S+/report#token=(\S+)", mail.sent[-1]["text"])[1]
    assert new_url != old_url
    wrong = await report_content(client, new_url, password=password)
    assert wrong.status_code == 401
    view = await report_content(client, new_url, password=new_password)
    assert view.status_code == 200, view.text
    # Replacing protects future sends; already-delivered links remain independently revocable.
    assert (await report_content(client, old_url, password=password)).status_code == 200
    listed = (await client.get(schedules, headers=_auth(token))).json()
    assert "password" not in listed[0]
    for message in mail.sent:
        assert password not in message["subject"] + message["text"]
        assert new_password not in message["subject"] + message["text"]


async def test_legacy_schedule_without_password_skips_and_recovers(client, mail, monkeypatch):
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    token, fid, mid = await _ctx(client, "legacy-schedule@example.com")
    created = await _schedule(client, token, fid, mid)
    async with db.SessionLocal() as session:
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        schedule.password_hash = None
        await session.commit()
    await mail.flush()
    mail.sent.clear()
    assert await _run(created["id"]) == 0
    assert mail.sent == []
    async with db.SessionLocal() as session:
        assert list((await session.scalars(select(ProfileShareLink))).all()) == []
        schedule = await session.get(ReportSchedule, uuid.UUID(created["id"]))
        assert schedule.next_run_at.replace(tzinfo=datetime.UTC) > datetime.datetime.now(
            datetime.UTC
        )
        assert schedule.last_status == "Set a password to resume sending this schedule."
    replaced = await client.post(
        f"/families/{fid}/report-schedules/{created['id']}/password", headers=_auth(token)
    )
    assert replaced.status_code == 200
    assert await _run(created["id"]) == 1


async def test_schedule_password_replace_cannot_cross_units(client):
    token, fid, mid = await _ctx(client, "schedule-owner@example.com")
    created = await _schedule(client, token, fid, mid)
    other_token, other_fid, _ = await _ctx(client, "schedule-outsider@example.com")
    response = await client.post(
        f"/families/{other_fid}/report-schedules/{created['id']}/password",
        headers=_auth(other_token),
    )
    assert response.status_code == 404
