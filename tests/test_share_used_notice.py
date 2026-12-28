"""The bell a link's creator hears when it is opened."""

import asyncio
import datetime
import uuid

import pytest
from sqlalchemy import event, select, update

from app import db
from app.api.schedule import _SECURITY_KINDS
from app.models.report import ProfileShareLink
from app.models.schedule import Notification
from app.models.user import User
from app.observability.metrics import METRICS
from app.services import security_alerts
from app.services.private_egress import _OPERATIONAL_NOTICES
from tests.capability_client import (
    PAGE,
    document_content,
    handle_headers,
    report_content,
    report_meta,
)
from tests.capability_helpers import link_token
from tests.erasure_helpers import _add_co_member
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.test_share_links import DOC, _auth, _ctx, _upload

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]


async def _document_link(client, token, fid, mid) -> dict:
    doc_id = await _upload(client, token, fid, mid)
    response = await client.post(
        f"/families/{fid}/documents/{doc_id}/share-links",
        json={"password_protect": False},
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _rows(link_id: str) -> list[Notification]:
    async with db.SessionLocal() as session:
        return list(
            await session.scalars(
                select(Notification).where(
                    Notification.kind == "share_used",
                    Notification.source_record_id == uuid.UUID(link_id),
                )
            )
        )


async def _bell(client, token, fid) -> list[dict]:
    response = await client.get(f"/families/{fid}/notifications", headers=_auth(token))
    assert response.status_code == 200, response.text
    return [row for row in response.json() if row["kind"] == "share_used"]


async def test_an_opened_document_link_rings_once_while_unread(client):
    token, fid, mid = await _ctx(client, "bell-doc@example.com")
    link = await _document_link(client, token, fid, mid)
    assert await _rows(link["id"]) == []

    for _ in range(3):
        opened = await document_content(client, link_token(link["url"]))
        assert opened.status_code == 200, opened.text

    rows = await _rows(link["id"])
    assert len(rows) == 1
    bell = await _bell(client, token, fid)
    assert [row["id"] for row in bell] == [str(rows[0].id)]
    assert bell[0]["read"] is False


async def test_a_read_bell_rearms_with_a_fresh_id(client):
    token, fid, mid = await _ctx(client, "bell-rearm@example.com")
    link = await _document_link(client, token, fid, mid)
    raw = link_token(link["url"])
    await document_content(client, raw)
    first = (await _rows(link["id"]))[0].id
    read = await client.post(f"/families/{fid}/notifications/{first}/read", headers=_auth(token))
    assert read.status_code == 204, read.text

    await document_content(client, raw)

    rows = await _rows(link["id"])
    unread = [row for row in rows if row.read_at is None]
    assert len(unread) == 1
    assert unread[0].id != first


async def test_a_stale_unread_bell_is_replaced_before_it_ages_out_of_view(client):
    token, fid, mid = await _ctx(client, "bell-stale@example.com")
    link = await _document_link(client, token, fid, mid)
    raw = link_token(link["url"])
    await document_content(client, raw)
    first = (await _rows(link["id"]))[0].id
    async with db.SessionLocal() as session:
        await session.execute(
            update(Notification)
            .where(Notification.id == first)
            .values(due_on=datetime.date(2020, 1, 1))
        )
        await session.commit()

    await document_content(client, raw)

    rows = await _rows(link["id"])
    assert len(rows) == 1
    assert rows[0].id != first
    assert await _bell(client, token, fid)


async def test_a_collection_link_rings(client):
    token, fid, mid = await _ctx(client, "bell-collection@example.com")
    created = await client.post(
        f"/families/{fid}/collections",
        data={"member_id": mid, "name": "Synthetic"},
        files=[("files", ("a.txt", b"Synthetic slice", "text/plain"))],
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    link = await client.post(
        f"/families/{fid}/collections/{created.json()['id']}/share-links",
        json={"password_protect": False},
        headers=_auth(token),
    )
    assert link.status_code == 201, link.text
    opened = await document_content(client, link_token(link.json()["url"]))
    assert opened.status_code == 200, opened.text
    assert opened.content == b"Synthetic slice"
    assert len(await _rows(link.json()["id"])) == 1


async def test_a_report_link_rings(client):
    token, fid, mid = await _ctx(client, "bell-report@example.com")
    link = await mint_report_link(client, fid, mid, {"password_protect": False}, _auth(token))
    assert link.status_code == 201, link.text
    assert await _rows(link.json()["id"]) == []
    raw = link_token(link.json()["url"])
    assert (await report_meta(client, raw)).status_code == 200
    assert await _rows(link.json()["id"]) == []
    opened = await report_content(client, raw)
    assert opened.status_code == 200, opened.text
    assert len(await _rows(link.json()["id"])) == 1


async def test_a_wrong_password_rings_nothing(client):
    token, fid, mid = await _ctx(client, "bell-password@example.com")
    doc_id = await _upload(client, token, fid, mid)
    link = await client.post(
        f"/families/{fid}/documents/{doc_id}/share-links", json={}, headers=_auth(token)
    )
    refused = await document_content(
        client, link_token(link.json()["url"]), password="PQRSTUVWXYZ2"
    )
    assert refused.status_code == 401
    assert await _rows(link.json()["id"]) == []


async def test_a_failed_bell_does_not_change_the_public_response(client, monkeypatch):
    token, fid, mid = await _ctx(client, "bell-failure@example.com")
    link = await _document_link(client, token, fid, mid)
    raw = link_token(link["url"])
    baseline = await document_content(client, raw)

    async def broken(*args, **kwargs):
        raise RuntimeError("synthetic bell failure")

    monkeypatch.setattr(security_alerts, "notify_share_used", broken)
    before = METRICS.counters.get("share_used_bell_failed", 0)

    opened = await document_content(client, raw)

    assert opened.status_code == baseline.status_code == 200
    assert opened.content == baseline.content == DOC
    assert {k: v for k, v in opened.headers.items() if k != "x-request-id"} == {
        k: v for k, v in baseline.headers.items() if k != "x-request-id"
    }
    assert METRICS.counters["share_used_bell_failed"] == before + 1


async def test_the_row_holds_only_opaque_references(client):
    email = "bell-private@example.com"
    token, fid, mid = await _ctx(client, email)
    link = await _document_link(client, token, fid, mid)
    opened = await handle_headers(client, "document", link_token(link["url"]))
    seen = await client.post(
        "/capabilities/document/sealed",
        json={},
        headers={**opened, **PAGE, "User-Agent": "Secret/1.0"},
    )
    assert seen.status_code == 200, seen.text
    row = (await _rows(link["id"]))[0]
    me = (await client.get("/me", headers=_auth(token))).json()
    assert row.user_id == uuid.UUID(me["id"])
    assert row.member_id == uuid.UUID(mid)
    assert row.source_record_id == uuid.UUID(link["id"])
    assert row.event_id is None
    text_columns = {
        name
        for name, column in Notification.__table__.columns.items()
        if column.type.python_type is str
    }
    assert text_columns == {"kind"}
    served = (await _bell(client, token, fid))[0]
    assert "labs" not in str(served).lower()
    assert email not in str(served)


async def test_co_members_never_see_it(client, mail):
    token, fid, mid = await _ctx(client, "bell-owner@example.com")
    co_member = await _add_co_member(client, token, fid, "bell-co@example.com", mail=mail)
    link = await _document_link(client, token, fid, mid)
    await document_content(client, link_token(link["url"]))
    assert await _bell(client, token, fid)
    assert await _bell(client, co_member, fid) == []


async def test_a_link_whose_creator_is_gone_writes_nothing(client):
    # The read itself answers 404 for a creatorless link (test_creator_access); the bell's own
    # refusal still has to hold for the row that vanishes between that check and this task.
    token, fid, mid = await _ctx(client, "bell-gone@example.com")
    link = await _document_link(client, token, fid, mid)
    before = METRICS.counters.get("share_used_bell_failed", 0)
    await security_alerts.record_share_used(None, uuid.UUID(link["id"]), None)
    await security_alerts.record_share_used(None, uuid.UUID(link["id"]), uuid.uuid4())
    assert await _rows(link["id"]) == []
    assert METRICS.counters.get("share_used_bell_failed", 0) == before


async def test_a_demo_creator_writes_nothing(client):
    token, fid, mid = await _ctx(client, "bell-demo@example.com")
    link = await _document_link(client, token, fid, mid)
    me = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        (await session.get(User, uuid.UUID(me))).is_demo = True
        await session.commit()
    await document_content(client, link_token(link["url"]))
    assert await _rows(link["id"]) == []


async def test_a_burst_costs_one_indexed_read_per_open(client):
    token, fid, mid = await _ctx(client, "bell-burst@example.com")
    link = await _document_link(client, token, fid, mid)
    await document_content(client, link_token(link["url"]))
    me = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    statements: list[str] = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", observe)
    try:
        await security_alerts.record_share_used(None, uuid.UUID(link["id"]), me)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    # Every transaction's restore fence is its own read, on every path.
    work = [s for s in statements if "restore_replays" not in s]
    assert len(work) == 1, work


async def test_the_kind_joins_every_closed_set():
    assert "share_used" in _SECURITY_KINDS
    assert "share_used" in _OPERATIONAL_NOTICES


@pytest.mark.pg
async def test_concurrent_opens_leave_one_unread_row(pg_client):
    token, fid, mid = await _ctx(pg_client, f"bell-{uuid.uuid4().hex}@example.com")
    link = await _document_link(pg_client, token, fid, mid)
    me = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    before = METRICS.counters.get("share_used_bell_failed", 0)
    await asyncio.gather(
        *(security_alerts.record_share_used(None, uuid.UUID(link["id"]), me) for _ in range(8))
    )
    assert len(await _rows(link["id"])) == 1
    assert METRICS.counters.get("share_used_bell_failed", 0) == before


async def test_a_report_row_is_keyed_on_the_report_link(client):
    token, fid, mid = await _ctx(client, "bell-key@example.com")
    link = await mint_report_link(client, fid, mid, {"password_protect": False}, _auth(token))
    await report_content(client, link_token(link.json()["url"]))
    async with db.SessionLocal() as session:
        stored = await session.get(ProfileShareLink, uuid.UUID(link.json()["id"]))
    assert (await _rows(link.json()["id"]))[0].source_record_id == stored.id
