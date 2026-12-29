"""End-to-end tests for automatic hereditary propagation + family-history view."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.record_share_helpers import incoming_shares, read_share


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["enabled", "max_degree", "only_hereditary", "receive_history_alerts"]
)
async def test_sharing_policy_put_rejects_required_null_without_writing(client, field):
    import uuid

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.policy import SharingPolicy

    token, unit_id, _ = await _ctx(client, "policy-null@example.com")
    url = f"/families/{unit_id}/sharing-policy"
    created = await client.put(
        url,
        json={
            "enabled": False,
            "max_degree": 3,
            "only_hereditary": False,
            "receive_history_alerts": False,
        },
        headers=_auth(token),
    )
    assert created.status_code == 200, created.text
    policy = created.json()
    query = select(SharingPolicy.__table__).where(SharingPolicy.id == uuid.UUID(policy["id"]))
    async with db.SessionLocal() as session:
        before = (await session.execute(query)).mappings().one()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as requests:
        response = await requests.put(
            url, json={"enabled": True, "max_degree": 7, field: None}, headers=_auth(token)
        )
    assert response.status_code == 422, response.text
    assert any(
        error["loc"] == ["body", field]
        and "This field cannot be null. Omit it to leave it unchanged." in error["msg"]
        for error in response.json()["detail"]
    )
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    assert (await client.get(url, headers=_auth(token))).json() == policy
    omitted = await client.put(url, json={}, headers=_auth(token))
    assert omitted.status_code == 200, omitted.text
    assert omitted.json() == policy
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before


async def _member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


async def _link_units(client, a_token, a_unit, a_member, b_token, b_unit, b_member) -> None:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    link = (
        await client.post(
            f"/families/{a_unit}/connections/{conn['id']}/links",
            json={"member_id": a_member},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(
        f"/families/{b_unit}/links/{link['id']}/confirm",
        json={"member_id": b_member},
        headers=_auth(b_token),
    )


async def _log_hereditary(client, token, unit_id, member_id) -> str:
    r = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "Familial hypercholesterolaemia",
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_propagation_locks_all_lower_sorted_destinations_before_fanout(client):
    contexts = [await _ctx(client, f"fanout-{i}@example.com") for i in range(3)]
    contexts.sort(key=lambda context: context[1])
    token, family, subject = contexts.pop()
    for i, (recipient_token, recipient_family, recipient_self) in enumerate(contexts):
        sibling = await _member(client, token, family, f"Relative {i}")
        await _link_units(
            client, token, family, sibling, recipient_token, recipient_family, recipient_self
        )
        relation = await client.post(
            f"/families/{family}/relationships",
            headers=_auth(token),
            json={"from_member_id": subject, "to_member_id": sibling, "relation_type": "sibling"},
        )
        assert relation.status_code == 201
    await _log_hereditary(client, token, family, subject)
    for _, recipient_family, _ in contexts:
        assert len(await incoming_shares(recipient_family)) == 1


@pytest.mark.asyncio
async def test_hereditary_record_auto_shares_to_linked_relative(client):
    # Bob is Amy's brother: each has their own unit, linked as the same person.
    a_token, a_unit, amy = await _ctx(client, "amy@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "bob@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Bob (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    # Make Bob first-degree to Amy in Amy's unit.
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )

    # Amy logs a hereditary condition on herself -> should auto-share to Bob's unit.
    await _log_hereditary(client, a_token, a_unit, amy)

    incoming = await incoming_shares(b_unit)
    assert len(incoming) == 1
    assert incoming[0]["owner_family_id"] == a_unit


@pytest.mark.asyncio
async def test_family_history_view_shows_provenance_and_degree(client):
    a_token, a_unit, amy = await _ctx(client, "ana@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "ben@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Ben (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )
    await _log_hereditary(client, a_token, a_unit, amy)

    history = (
        await client.get(f"/families/{b_unit}/family-history", headers=_auth(b_token))
    ).json()
    assert len(history["entries"]) == 1
    entry = history["entries"][0]
    assert entry["title"] == "Familial hypercholesterolaemia"
    assert entry["inheritance_pattern"] == "autosomal_dominant"
    assert entry["owner_family_name"] == "ana's unit"
    assert entry["source_member_name"] == "ana"
    # Ana is a first-degree relative from Ben's perspective.
    assert entry["degree"] == 1


@pytest.mark.asyncio
async def test_disabled_policy_blocks_auto_share(client):
    a_token, a_unit, amy = await _ctx(client, "cara@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "dan@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Dan (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )
    # Turn Amy's auto-share policy off.
    disable = await client.put(
        f"/families/{a_unit}/sharing-policy",
        json={"enabled": False},
        headers=_auth(a_token),
    )
    assert disable.status_code == 200 and disable.json()["enabled"] is False

    await _log_hereditary(client, a_token, a_unit, amy)
    incoming = await incoming_shares(b_unit)
    assert incoming == []


@pytest.mark.asyncio
async def test_second_degree_not_shared_under_first_degree_policy(client):
    # Default policy is first-degree only. A grandparent (2nd degree) must not
    # auto-share to a unit that only holds the grandparent.
    a_token, a_unit, me = await _ctx(client, "evan@example.com")
    g_token, g_unit, grandpa_self = await _ctx(client, "gramps@example.com")
    grandpa_in_a = await _member(client, a_token, a_unit, "Grandpa")
    dad_in_a = await _member(client, a_token, a_unit, "Dad")
    # me <- dad <- grandpa  => grandpa is 2nd degree to me.
    for frm, to in [(dad_in_a, me), (grandpa_in_a, dad_in_a)]:
        await client.post(
            f"/families/{a_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": "parent"},
            headers=_auth(a_token),
        )
    await _link_units(client, a_token, a_unit, grandpa_in_a, g_token, g_unit, grandpa_self)

    await _log_hereditary(client, a_token, a_unit, me)
    incoming = await incoming_shares(g_unit)
    assert incoming == []  # grandpa is 2nd-degree; first-degree policy doesn't reach


@pytest.mark.asyncio
async def test_widening_policy_reaches_second_degree(client):
    a_token, a_unit, me = await _ctx(client, "fred@example.com")
    g_token, g_unit, grandpa_self = await _ctx(client, "nan@example.com")
    grandpa_in_a = await _member(client, a_token, a_unit, "Grandpa")
    dad_in_a = await _member(client, a_token, a_unit, "Dad")
    for frm, to in [(dad_in_a, me), (grandpa_in_a, dad_in_a)]:
        await client.post(
            f"/families/{a_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": "parent"},
            headers=_auth(a_token),
        )
    await _link_units(client, a_token, a_unit, grandpa_in_a, g_token, g_unit, grandpa_self)
    await client.put(
        f"/families/{a_unit}/sharing-policy",
        json={"max_degree": 2},
        headers=_auth(a_token),
    )

    await _log_hereditary(client, a_token, a_unit, me)
    incoming = await incoming_shares(g_unit)
    assert len(incoming) == 1


async def _history_alerts(client, token, unit_id):
    notifs = (await client.get(f"/families/{unit_id}/notifications", headers=_auth(token))).json()
    return [n for n in notifs if n["kind"] == "family_history"]


@pytest.mark.asyncio
async def test_hereditary_record_pings_first_degree_relative(client):
    a_token, a_unit, amy = await _ctx(client, "ivy@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "jack@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Jack (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )
    await _log_hereditary(client, a_token, a_unit, amy)

    alerts = await _history_alerts(client, b_token, b_unit)
    assert len(alerts) == 1
    # Generic — no condition text leaks into the notification…
    assert alerts[0]["title"] is None
    # …but it was also auto-shared, so the client can deep-link to the details.
    assert alerts[0]["shared"] is True


@pytest.mark.asyncio
async def test_history_alert_respects_recipient_opt_out(client):
    a_token, a_unit, amy = await _ctx(client, "kim@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "leo@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Leo (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )
    # Leo opts out of family-history alerts.
    optout = await client.put(
        f"/families/{b_unit}/sharing-policy",
        json={"receive_history_alerts": False},
        headers=_auth(b_token),
    )
    assert optout.status_code == 200 and optout.json()["receive_history_alerts"] is False

    await _log_hereditary(client, a_token, a_unit, amy)
    assert await _history_alerts(client, b_token, b_unit) == []


@pytest.mark.asyncio
async def test_second_degree_relative_is_not_pinged(client):
    # First-degree only: a grandparent (2nd degree) gets no nudge.
    a_token, a_unit, me = await _ctx(client, "mara@example.com")
    g_token, g_unit, grandpa_self = await _ctx(client, "nora@example.com")
    grandpa_in_a = await _member(client, a_token, a_unit, "Grandpa")
    dad_in_a = await _member(client, a_token, a_unit, "Dad")
    for frm, to in [(dad_in_a, me), (grandpa_in_a, dad_in_a)]:
        await client.post(
            f"/families/{a_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": "parent"},
            headers=_auth(a_token),
        )
    await _link_units(client, a_token, a_unit, grandpa_in_a, g_token, g_unit, grandpa_self)
    await _log_hereditary(client, a_token, a_unit, me)
    assert await _history_alerts(client, g_token, g_unit) == []


@pytest.mark.asyncio
async def test_in_law_is_not_a_blood_relative(client):
    """My condition must NOT reach my brother-in-law (no shared bloodline) — even
    through a shared child and even with a wide degree policy — but my *wife's*
    condition must reach him (her blood sibling)."""
    a_token, a_unit, me = await _ctx(client, "owen@example.com")
    bil_token, bil_unit, bil_self = await _ctx(client, "pete@example.com")
    wife = await _member(client, a_token, a_unit, "Wife")
    child = await _member(client, a_token, a_unit, "Child")
    wifes_bro = await _member(client, a_token, a_unit, "Pete (wife's brother)")

    async def rel(frm, to, t):
        await client.post(
            f"/families/{a_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": t},
            headers=_auth(a_token),
        )

    await rel(me, wife, "partner")
    await rel(me, child, "parent")
    await rel(wife, child, "parent")  # me & wife are co-parents — NOT blood relatives
    await rel(wife, wifes_bro, "sibling")
    # Pete's own account is the same person as "wife's brother".
    await _link_units(client, a_token, a_unit, wifes_bro, bil_token, bil_unit, bil_self)
    # Widen the policy so exclusion is proven by genetics, not the degree bound.
    await client.put(
        f"/families/{a_unit}/sharing-policy", json={"max_degree": 3}, headers=_auth(a_token)
    )

    # I log MY condition -> must not reach Pete (my in-law).
    await _log_hereditary(client, a_token, a_unit, me)
    assert await incoming_shares(bil_unit) == []
    assert await _history_alerts(client, bil_token, bil_unit) == []

    # My WIFE logs the same condition -> her blood brother Pete IS informed.
    await _log_hereditary(client, a_token, a_unit, wife)
    incoming = await incoming_shares(bil_unit)
    assert len(incoming) == 1
    assert len(await _history_alerts(client, bil_token, bil_unit)) == 1


@pytest.mark.asyncio
async def test_half_siblings_other_parent_is_not_auto_shared_to(client):
    """Under a widened policy my condition must NOT auto-share to my half-brother's
    father (no shared bloodline) — the old walk climbed from the half-brother into him at
    degree 2. The half-brother's own condition still reaches his father."""
    a_token, a_unit, me = await _ctx(client, "hal@example.com")
    d_token, d_unit, d_self = await _ctx(client, "ike@example.com")
    mum = await _member(client, a_token, a_unit, "Mum")
    half = await _member(client, a_token, a_unit, "Half-brother")
    his_dad = await _member(client, a_token, a_unit, "Ike (half-brother's dad)")

    async def rel(frm, to, **extra):
        r = await client.post(
            f"/families/{a_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": "parent", **extra},
            headers=_auth(a_token),
        )
        assert r.status_code == 201, r.text

    await rel(mum, me)
    await rel(mum, half)
    await rel(his_dad, half, link_shared_parents=False)  # only on the half-brother
    await _link_units(client, a_token, a_unit, his_dad, d_token, d_unit, d_self)
    await client.put(
        f"/families/{a_unit}/sharing-policy", json={"max_degree": 3}, headers=_auth(a_token)
    )

    await _log_hereditary(client, a_token, a_unit, me)
    assert await incoming_shares(d_unit) == []

    await _log_hereditary(client, a_token, a_unit, half)
    incoming = await incoming_shares(d_unit)
    assert len(incoming) == 1


@pytest.mark.asyncio
async def test_non_hereditary_record_does_not_propagate(client):
    a_token, a_unit, amy = await _ctx(client, "gail@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "hugo@example.com")
    bob_in_amy = await _member(client, a_token, a_unit, "Hugo (brother)")
    await _link_units(client, a_token, a_unit, bob_in_amy, b_token, b_unit, bob_self)
    await client.post(
        f"/families/{a_unit}/relationships",
        json={"from_member_id": amy, "to_member_id": bob_in_amy, "relation_type": "sibling"},
        headers=_auth(a_token),
    )
    # A non-hereditary record must not auto-share.
    await client.post(
        f"/families/{a_unit}/records",
        json={"member_id": amy, "record_type": "note", "title": "Sprained ankle"},
        headers=_auth(a_token),
    )
    incoming = await incoming_shares(b_unit)
    assert incoming == []


# --- Precision on connected history, and the refresh of existing shares ----------------


async def _year_share(client, approximate=False, prefix="history-year"):
    a_token, a_unit, amy = await _ctx(client, f"{prefix}-a@example.com")
    b_token, b_unit, bob = await _ctx(client, f"{prefix}-b@example.com")
    bob_in_a = await _member(client, a_token, a_unit, "Synthetic brother")
    await _link_units(client, a_token, a_unit, bob_in_a, b_token, b_unit, bob)
    relation = await client.post(
        f"/families/{a_unit}/relationships",
        headers=_auth(a_token),
        json={"from_member_id": amy, "to_member_id": bob_in_a, "relation_type": "sibling"},
    )
    assert relation.status_code == 201, relation.text
    created = await client.post(
        f"/families/{a_unit}/records",
        headers=_auth(a_token),
        json={
            "member_id": amy,
            "record_type": "condition",
            "title": "Synthetic hereditary condition",
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
            "date_precision": "year",
            "occurred_year": 2015,
            "occurred_on_approximate": approximate,
            "code_system": "icd10",
            "code": "E78.01",
            "code_display": "Familial hypercholesterolemia",
            "details": {"note": "Synthetic detail"},
        },
    )
    assert created.status_code == 201, created.text
    return a_token, a_unit, b_token, b_unit, created.json()["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("approximate", [False, True])
async def test_family_history_preserves_shared_year_precision(client, approximate):
    a_token, a_unit, b_token, b_unit, _ = await _year_share(
        client, approximate, prefix=f"hy-{int(approximate)}"
    )
    history = await client.get(f"/families/{b_unit}/family-history", headers=_auth(b_token))
    assert history.status_code == 200, history.text
    [entry] = history.json()["entries"]
    assert entry["title"] == "Synthetic hereditary condition"
    assert (entry["date_precision"], entry["occurred_year"], entry["occurred_on"]) == (
        "year",
        2015,
        None,
    )
    assert entry["occurred_on_approximate"] is approximate
    assert entry["degree"] == 1
    assert entry["owner_family_id"] == a_unit
    # No coding or details ride the connected payload.
    assert not {"code", "code_display", "details"}.intersection(entry)
    incoming = await incoming_shares(b_unit)
    shared = await read_share(b_unit, incoming[0]["id"])
    assert shared.status_code == 200, shared.text
    assert (shared.json()["date_precision"], shared.json()["occurred_year"]) == ("year", 2015)
    assert not {"code", "code_display", "details"}.intersection(shared.json())


@pytest.mark.asyncio
async def test_record_edit_refreshes_the_existing_active_share(client, monkeypatch):
    from sqlalchemy import func, select

    from app import db
    from app.api import records as routes
    from app.models.share import SharedRecord

    a_token, a_unit, b_token, b_unit, record_id = await _year_share(client, prefix="refresh")
    published = []

    async def capture(redis, family_id, resource):
        published.append((str(family_id), resource))

    monkeypatch.setattr(routes, "publish_change", capture)
    async with db.SessionLocal() as session:
        [before] = (await session.execute(select(SharedRecord))).scalars().all()
        share_id, cek_before = before.id, before.cek_wrapped_recipient
    edited = await client.patch(
        f"/families/{a_unit}/records/{record_id}",
        headers=_auth(a_token),
        json={
            "title": "Synthetic hereditary condition",
            "body": "New synthetic body",
            "date_precision": "day",
            "occurred_on": "2020-04-03",
            "occurred_year": None,
        },
    )
    assert edited.status_code == 200, edited.text
    # The recipient's open views hear about the refreshed copy (inline path, after commit).
    assert (b_unit, "shares") in published
    async with db.SessionLocal() as session:
        shares = (await session.execute(select(SharedRecord))).scalars().all()
        assert [s.id for s in shares] == [share_id]  # refreshed in place, never a second share
        assert shares[0].cek_wrapped_recipient == cek_before
        assert await session.scalar(select(func.count()).select_from(SharedRecord)) == 1
    [entry] = (
        await client.get(f"/families/{b_unit}/family-history", headers=_auth(b_token))
    ).json()["entries"]
    assert (entry["date_precision"], entry["occurred_on"], entry["occurred_year"]) == (
        "day",
        "2020-04-03",
        None,
    )
    assert entry["body"] == "New synthetic body"


@pytest.mark.asyncio
async def test_revoked_share_is_not_refreshed_or_revived(client):
    from sqlalchemy import select

    from app import db
    from app.models.share import SharedRecord, ShareStatus

    a_token, a_unit, b_token, b_unit, record_id = await _year_share(client, prefix="revoked")
    async with db.SessionLocal() as session:
        [share] = (await session.execute(select(SharedRecord))).scalars().all()
    revoked = await client.post(
        f"/families/{a_unit}/shares/{share.id}/revoke", headers=_auth(a_token)
    )
    assert revoked.status_code == 200, revoked.text
    async with db.SessionLocal() as session:
        payload_before = (await session.get(SharedRecord, share.id)).payload_ciphertext
    edited = await client.patch(
        f"/families/{a_unit}/records/{record_id}",
        headers=_auth(a_token),
        json={"body": "Never disclosed"},
    )
    assert edited.status_code == 200, edited.text
    async with db.SessionLocal() as session:
        after = await session.get(SharedRecord, share.id)
        assert after.status == ShareStatus.revoked
        assert after.cek_wrapped_recipient is None
        assert after.payload_ciphertext == payload_before


@pytest.mark.asyncio
@pytest.mark.parametrize("cause_of_death", [False, True])
@pytest.mark.parametrize("alerts", [True, False])
async def test_inline_propagation_tells_the_open_apps(client, monkeypatch, alerts, cause_of_death):
    """Without a worker nobody published, so the alert waited for the next periodic refresh."""
    from app import tasks

    a_token, a_unit, amy = await _ctx(client, "live-a@example.com")
    b_token, b_unit, bob = await _ctx(client, "live-b@example.com")
    bob_in_a = await _member(client, a_token, a_unit, "Brother")
    await _link_units(client, a_token, a_unit, bob_in_a, b_token, b_unit, bob)
    dad = await _member(client, a_token, a_unit, "Dad")
    for child in (amy, bob_in_a):
        relation = await client.post(
            f"/families/{a_unit}/relationships",
            json={"from_member_id": dad, "to_member_id": child, "relation_type": "parent"},
            headers=_auth(a_token),
        )
        assert relation.status_code == 201, relation.text
    policy = await client.put(
        f"/families/{b_unit}/sharing-policy",
        json={"receive_history_alerts": alerts},
        headers=_auth(b_token),
    )
    assert policy.status_code == 200, policy.text
    published = []

    async def capture(redis, family_id, resource):
        published.append((str(family_id), resource))

    monkeypatch.setattr(tasks, "publish_change", capture)
    if cause_of_death:
        r = await client.patch(
            f"/families/{a_unit}/members/{dad}",
            json={"is_deceased": True, "cause_of_death": "Synthetic condition"},
            headers=_auth(a_token),
        )
        assert r.status_code == 200, r.text
    else:
        await _log_hereditary(client, a_token, a_unit, dad)
    expected = [(a_unit, "shares"), (b_unit, "shares")]
    if alerts:
        expected.append((b_unit, "notifications"))
    assert sorted(published) == sorted(expected)


@pytest.mark.asyncio
async def test_a_failed_live_update_never_fails_the_record(client):
    from app.deps import get_redis
    from app.main import app

    class DownRedis:
        async def publish(self, *_args):
            raise ConnectionError("redis is down")

    a_token, a_unit, b_token, b_unit, _ = await _year_share(client, prefix="down")
    members = (await client.get(f"/families/{a_unit}/members", headers=_auth(a_token))).json()
    amy = next(m["id"] for m in members if m["is_self"])
    app.dependency_overrides[get_redis] = DownRedis
    try:
        await _log_hereditary(client, a_token, a_unit, amy)
    finally:
        app.dependency_overrides.pop(get_redis)
    assert len(await _history_alerts(client, b_token, b_unit)) == 2
