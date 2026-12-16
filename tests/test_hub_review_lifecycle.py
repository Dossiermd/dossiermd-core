"""Hub identity, restoration and ordering regressions from the review."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db as db
from app.models.report import ProfileShareLink
from tests.hub_helpers import add_condition, auth, ctx, enable_flag
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture
from tests.test_hub_share import fetch_shared, mint

# Report mints and template reviews bind the validated session (enforce mode).
pytestmark = pytest.mark.usefixtures("enforced_mode")


@pytest.mark.parametrize(
    "ended,template,expected",
    [
        (False, "asthma", True),
        (True, "asthma", False),
        (False, "diabetes", False),
        (False, None, False),
    ],
)
def test_restoration_requires_an_ongoing_matching_condition(ended, template, expected):
    import datetime

    from app.services.hubs.store import ConditionRecord, restorable_virtual_id

    record_id = uuid.uuid4()
    rec = ConditionRecord(
        record_id, uuid.uuid4(), "Asthma", None, datetime.date(2026, 1, 1) if ended else None, False
    )
    assert restorable_virtual_id(rec, template) == (f"r:{record_id}:0" if expected else None)
    assert restorable_virtual_id(None, template) is None


async def builder(client, email):
    token, fid, me = await ctx(client, email)
    await enable_flag("hub_builder")
    return token, fid, me


async def customize(client, token, fid, hub_id, version=0, **extra):
    response = await client.put(
        f"/families/{fid}/hubs/{hub_id}",
        json={
            "version": version,
            "title": "My layout",
            "tiles": [],
            "default_window": {"preset": "30d"},
            **extra,
        },
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("customized", [False, True])
async def test_fork_leaves_the_original_template_hub_listed(client, customized):
    token, fid, me = await builder(client, "review-fork@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    source = f"r:{record}:0"
    if customized:
        source = (await customize(client, token, fid, source))["id"]
    base = f"/families/{fid}/members/{me}/hubs"
    response = await client.post(
        base, json={"mode": "fork", "from_hub_id": source}, headers=auth(token)
    )
    assert response.status_code == 201, response.text
    copy = response.json()
    assert copy["template_key"] is None
    assert copy["record_id"] == str(record)
    assert copy["template_restorable"] is False
    listed = (await client.get(base, headers=auth(token))).json()
    assert len(listed) == 2
    assert {h["id"] for h in listed} == {source, copy["id"]}


@pytest.mark.asyncio
async def test_template_restorable_tracks_the_current_condition_on_every_response(client):
    token, fid, me = await builder(client, "review-restorable@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    virtual = f"r:{record}:0"
    base = f"/families/{fid}"
    assert (await client.get(f"{base}/hubs/{virtual}", headers=auth(token))).json()[
        "template_restorable"
    ] is False
    assert (await client.get(f"{base}/members/{me}/hubs", headers=auth(token))).json()[0][
        "template_restorable"
    ] is False
    body = {"mode": "template", "template_key": "asthma", "record_id": str(record), "title": "Mine"}
    headers = {**auth(token), "Idempotency-Key": "review-restorable-0001"}
    for _ in range(2):
        created = await client.post(f"{base}/members/{me}/hubs", json=body, headers=headers)
        assert created.status_code == 201, created.text
        hub = created.json()
        assert hub["template_restorable"] is True
    url = f"{base}/hubs/{hub['id']}"
    assert (await customize(client, token, fid, hub["id"], 1))["template_restorable"] is True
    for suffix in ("", "/hide", "/unhide"):
        response = await client.request(
            "GET" if not suffix else "POST", url + suffix, headers=auth(token)
        )
        assert response.status_code == 200, response.text
        assert response.json()["template_restorable"] is True
    assert (await client.get(f"{base}/members/{me}/hubs", headers=auth(token))).json()[0][
        "template_restorable"
    ] is True
    ended = await client.patch(
        f"{base}/records/{record}", json={"ended_on": "2026-01-01"}, headers=auth(token)
    )
    assert ended.status_code == 200, ended.text
    for suffix in ("", "/hide", "/unhide"):
        response = await client.request(
            "GET" if not suffix else "POST", url + suffix, headers=auth(token)
        )
        assert response.status_code == 200, response.text
        assert response.json()["template_restorable"] is False
    assert (await client.get(f"{base}/members/{me}/hubs", headers=auth(token))).json()[0][
        "template_restorable"
    ] is False
    # Replaying a create re-reads the current condition rather than caching the flag.
    assert (await client.post(f"{base}/members/{me}/hubs", json=body, headers=headers)).json()[
        "template_restorable"
    ] is False
    current = (await client.get(url, headers=auth(token))).json()
    assert (await customize(client, token, fid, hub["id"], current["version"]))[
        "template_restorable"
    ] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("record_title", [None, "Diabetes"])
async def test_template_is_not_restorable_without_a_matching_record(client, record_title):
    token, fid, me = await builder(client, "review-restorable-mismatch@example.com")
    body = {"mode": "template", "template_key": "asthma"}
    if record_title:
        body["record_id"] = str(await add_condition(client, token, fid, me, record_title))
    response = await client.post(
        f"/families/{fid}/members/{me}/hubs", json=body, headers=auth(token)
    )
    assert response.status_code == 201, response.text
    assert response.json()["template_restorable"] is False
    assert (
        await client.get(f"/families/{fid}/hubs/{response.json()['id']}", headers=auth(token))
    ).json()["template_restorable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["customize", "hide"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_share_links_follow_template_materialization_and_restoration(client, action, legacy):
    token, fid, me = await builder(client, "review-link-identity@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    virtual = f"r:{record}:0"
    minted = await mint(client, token, fid, me, virtual, password_protect=False)
    assert minted.status_code == 201, minted.text
    link = minted.json()
    if legacy:
        async with db.SessionLocal() as s:
            row = await s.get(ProfileShareLink, uuid.UUID(link["id"]))
            row.hub_ref = str(record)
            await s.commit()
    if action == "customize":
        hub = await customize(client, token, fid, virtual)
    else:
        hidden = await client.post(f"/families/{fid}/hubs/{virtual}/hide", headers=auth(token))
        assert hidden.status_code == 200, hidden.text
        hub = hidden.json()
    listed = (
        await client.get(f"/families/{fid}/members/{me}/report-links", headers=auth(token))
    ).json()
    assert listed[0]["hub_ref"] == hub["id"]
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200 and shared.json()["hub"]["unavailable"] is False
    url = f"/families/{fid}/hubs/{hub['id']}"
    if action == "customize":
        assert (await client.delete(url, headers=auth(token))).status_code == 204
    else:
        shown = await client.post(url + "/unhide", headers=auth(token))
        assert shown.status_code == 200, shown.text
        assert shown.json()["is_virtual"] is True
        assert shown.json()["template_restorable"] is False
    listed = (
        await client.get(f"/families/{fid}/members/{me}/report-links", headers=auth(token))
    ).json()
    assert listed[0]["hub_ref"] == virtual
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200 and shared.json()["hub"]["unavailable"] is False


@pytest.mark.asyncio
async def test_deleting_nonrestorable_template_leaves_links_unavailable(client):
    token, fid, me = await builder(client, "review-link-ended@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    hub = await customize(client, token, fid, f"r:{record}:0")
    minted = await mint(client, token, fid, me, hub["id"], password_protect=False)
    assert minted.status_code == 201, minted.text
    link = minted.json()
    await client.patch(
        f"/families/{fid}/records/{record}", json={"ended_on": "2026-01-01"}, headers=auth(token)
    )
    assert (
        await client.delete(f"/families/{fid}/hubs/{hub['id']}", headers=auth(token))
    ).status_code == 204
    async with db.SessionLocal() as s:
        saved = (
            await s.execute(
                select(ProfileShareLink).where(ProfileShareLink.id == uuid.UUID(link["id"]))
            )
        ).scalar_one()
        assert saved.hub_ref == hub["id"]
    # A link to a hub that no longer exists is the ordinary unavailable 404 (the hub is
    # never confirmed or revived through its old capability), not a 200 with `unavailable`.
    gone = await fetch_shared(client, link["token"], None)
    assert gone.status_code == 404, gone.text
    assert gone.json()["detail"] == {"code": "capability_unavailable"}


@pytest.mark.asyncio
async def test_egress_virtual_hub_does_not_decrypt_other_private_conditions(client, monkeypatch):
    from app.models.record import MedicalRecord
    from app.security.envelope import FamilyCipher

    token, fid, me = await ctx(client, "review-virtual-private@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    private = await add_condition(client, token, fid, me, "Private migraine", private=True)
    minted = await mint(client, token, fid, me, f"r:{record}:0", password_protect=False)
    assert minted.status_code == 201, minted.text
    async with db.SessionLocal() as s:
        private_record = await s.get(MedicalRecord, private)
        forbidden = private_record.title_ciphertext
    decrypt = FamilyCipher.decrypt

    def guard(self, blob, **kwargs):
        assert blob != forbidden, "egress opened an unrelated private condition"
        return decrypt(self, blob, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt", guard)
    shared = await fetch_shared(client, minted.json()["token"], None)
    assert shared.status_code == 200 and shared.json()["hub"]["unavailable"] is False


@pytest.mark.asyncio
async def test_gapped_rows_and_customized_virtuals_have_unique_ordered_positions(client):
    token, fid, me = await builder(client, "review-positions@example.com")
    base = f"/families/{fid}/members/{me}/hubs"
    rows = []
    for i in range(3):
        response = await client.post(
            base, json={"mode": "blank", "title": f"Hub {i}"}, headers=auth(token)
        )
        assert response.status_code == 201, response.text
        rows.append(response.json())
    await client.delete(f"/families/{fid}/hubs/{rows[1]['id']}", headers=auth(token))
    for title in ("Asthma", "Diabetes", "Migraine"):
        await add_condition(client, token, fid, me, title)
    listed = (await client.get(base, headers=auth(token))).json()
    assert [h["position"] for h in listed] == [0, 2, 3, 4, 5]
    virtual = listed[2]
    opened = (await client.get(f"/families/{fid}/hubs/{virtual['id']}", headers=auth(token))).json()
    assert opened["position"] == virtual["position"]
    customized = await customize(client, token, fid, virtual["id"], position=2)
    assert customized["position"] == 3
    listed = (await client.get(base, headers=auth(token))).json()
    positions = [h["position"] for h in listed]
    assert positions == sorted(set(positions))
    assert positions == [0, 2, 3, 4, 5]
    # A saved row also cannot introduce a collision during an edit.
    moved = await customize(client, token, fid, rows[0]["id"], 1, position=2)
    assert moved["position"] == 4
    positions = [h["position"] for h in (await client.get(base, headers=auth(token))).json()]
    assert positions == sorted(set(positions))


async def create_template(client, token, fid, me, record, title="Saved"):
    response = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={
            "mode": "template",
            "template_key": "asthma",
            "record_id": str(record),
            "title": title,
        },
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_competing_shadows_are_not_restorable_and_delete_cannot_expose_another_hub(
    client, monkeypatch
):
    token, fid, me = await builder(client, "competing-shadows@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    virtual = f"r:{record}:0"
    a = await create_template(client, token, fid, me, record, "A")
    link = (await mint(client, token, fid, me, a["id"], password_protect=False)).json()
    b = await create_template(client, token, fid, me, record, "B private context")
    assert b["template_restorable"] is False
    b = await customize(
        client,
        token,
        fid,
        b["id"],
        b["version"],
        title=b["title"],
        tiles=[{"id": "note", "kind": "note", "text": "B personal Note"}],
    )
    assert b["template_restorable"] is False
    for ref in [a["id"], b["id"], virtual, str(record)]:
        response = await client.get(f"/families/{fid}/hubs/{ref}", headers=auth(token))
        assert response.status_code == 200, response.text
        assert response.json()["template_restorable"] is False
    from app.services.hubs import store

    decrypt = store.decrypt_payload
    opened = []

    def counted(cipher, row):
        opened.append(str(row.id))
        return decrypt(cipher, row)

    with monkeypatch.context() as patch:
        patch.setattr(store, "decrypt_payload", counted)
        listed_response = await client.get(
            f"/families/{fid}/members/{me}/hubs", headers=auth(token)
        )
    assert listed_response.status_code == 200, listed_response.text
    assert sorted(opened) == sorted([a["id"], b["id"]])
    listed = listed_response.json()
    assert len(listed) == 2 and all(not h["template_restorable"] for h in listed)
    assert (
        await client.delete(f"/families/{fid}/hubs/{a['id']}", headers=auth(token))
    ).status_code == 204
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 404, shared.text  # The deleted hub's link is retired
    assert shared.json()["detail"] == {"code": "capability_unavailable"}
    assert "B private context" not in shared.text and "B personal Note" not in shared.text
    assert (await client.get(f"/families/{fid}/hubs/{b['id']}", headers=auth(token))).json()[
        "template_restorable"
    ] is True
    assert (await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))).json()[0][
        "template_restorable"
    ] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ["post", "move", "unhide"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_sole_shadow_write_repoints_existing_virtual_links_before_condition_rename(
    client, write, legacy
):
    token, fid, me = await builder(client, "sole-shadow-write@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    virtual = f"r:{record}:0"
    link = (await mint(client, token, fid, me, virtual, password_protect=False)).json()
    if legacy:
        async with db.SessionLocal() as s:
            saved = await s.get(ProfileShareLink, uuid.UUID(link["id"]))
            saved.hub_ref = str(record)
            await s.commit()
    if write == "post":
        hub = await create_template(client, token, fid, me, record)
    elif write == "move":
        original = await add_condition(client, token, fid, me, "Asthma original")
        hub = await create_template(client, token, fid, me, original)
        hub = await customize(client, token, fid, hub["id"], hub["version"], record_id=str(record))
    else:
        hub = await create_template(client, token, fid, me, record)
        hidden = await client.post(f"/families/{fid}/hubs/{hub['id']}/hide", headers=auth(token))
        assert hidden.status_code == 200, hidden.text
        # A pre-fix link can still hold an alias while a customized row is hidden.
        async with db.SessionLocal() as s:
            saved = await s.get(ProfileShareLink, uuid.UUID(link["id"]))
            saved.hub_ref = str(record) if legacy else virtual
            await s.commit()
        shown = await client.post(f"/families/{fid}/hubs/{hub['id']}/unhide", headers=auth(token))
        assert shown.status_code == 200, shown.text
    listed = (
        await client.get(f"/families/{fid}/members/{me}/report-links", headers=auth(token))
    ).json()
    assert listed[0]["hub_ref"] == hub["id"]
    renamed = await client.patch(
        f"/families/{fid}/records/{record}", json={"title": "Diabetes"}, headers=auth(token)
    )
    assert renamed.status_code == 200, renamed.text
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    assert shared.json()["hub"]["title"] == hub["title"]


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["virtual", "record"])
async def test_report_link_minted_through_shadowed_alias_stores_resolved_row_id(client, alias):
    token, fid, me = await builder(client, "canonical-link-ref@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    hub = await create_template(client, token, fid, me, record)
    ref = f"r:{record}:0" if alias == "virtual" else str(record)
    response = await mint(client, token, fid, me, ref, password_protect=False)
    assert response.status_code == 201, response.text
    assert response.json()["hub_ref"] == hub["id"]
    async with db.SessionLocal() as s:
        saved = await s.get(ProfileShareLink, uuid.UUID(response.json()["id"]))
        assert saved.hub_ref == hub["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True])
async def test_explicit_revert_checks_restorability_at_delete_time(client, ended):
    token, fid, me = await builder(client, "guarded-revert@example.com")
    record = await add_condition(client, token, fid, me, "Asthma")
    virtual = f"r:{record}:0"
    hub = await customize(client, token, fid, virtual)
    url = f"/families/{fid}/hubs/{hub['id']}"
    if ended:
        response = await client.patch(
            f"/families/{fid}/records/{record}",
            json={"ended_on": "2026-01-01"},
            headers=auth(token),
        )
        assert response.status_code == 200, response.text
    response = await client.delete(url, params={"revert": "true"}, headers=auth(token))
    if ended:
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == {
            "code": "hub_not_restorable",
            "message": "This hub can no longer go back to its template. You can delete it instead.",
        }
        assert (await client.get(url, headers=auth(token))).status_code == 200
        assert (await client.delete(url, headers=auth(token))).status_code == 204
    else:
        assert response.status_code == 204, response.text
        assert (await client.get(url, headers=auth(token))).status_code == 404
        assert (await client.get(f"/families/{fid}/hubs/{virtual}", headers=auth(token))).json()[
            "is_virtual"
        ] is True


@pytest.mark.asyncio
async def test_moving_a_saved_virtual_hub_takes_its_links_with_it(client):
    # Mint on r:R1:0, save that virtual hub under ANOTHER condition, then shadow R1 with a new
    # hub B: the link must stay on the moved hub, never jump to B (adversarial review).
    token, fid, me = await builder(client, "moved-virtual-links@example.com")
    first = await add_condition(client, token, fid, me, "Asthma")
    second = await add_condition(client, token, fid, me, "Asthma again")
    link = (await mint(client, token, fid, me, f"r:{first}:0", password_protect=False)).json()
    moved = await customize(client, token, fid, f"r:{first}:0", record_id=str(second))
    await create_template(client, token, fid, me, first, "B")
    listed = (
        await client.get(f"/families/{fid}/members/{me}/report-links", headers=auth(token))
    ).json()
    assert listed[0]["hub_ref"] == moved["id"]
    shared = await fetch_shared(client, link["token"], None)
    assert shared.status_code == 200, shared.text
    assert shared.json()["hub"]["title"] == moved["title"]
