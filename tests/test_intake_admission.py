"""Intake admission over the real ASGI app (SQLite lane).

Link use limits, the family-wide pending cap, metadata-only review pages and the
authorised per-submission detail. Lock/race claims are proven on PostgreSQL in
``tests/test_intake_admission_pg.py``.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

import app.db as db
from app.models.intake import IntakeLink
from app.schemas.intake_admission import INTAKE_PENDING_LIMIT_MESSAGE
from app.services import intake as intake_service
from tests.capability_client import handle_headers, intake_catalog, intake_meta, intake_submit
from tests.intake_admission_cases import (
    auth,
    join_as,
    link_state,
    pending_count,
    seed_submissions,
)
from tests.test_intake import _ctx, _member, _mint_link, _rich_answers, _token_from_url

pytestmark = pytest.mark.asyncio

SUMMARY_KEYS = {"id", "member_id", "status", "source", "created_at", "applied_at"}


async def _submit(client, link: dict, body: dict | None = None):
    # The canonical handle route (the former token URL answers a fixed 410).
    return await intake_submit(client, _token_from_url(link["url"]), body or _rich_answers())


async def _open(client, link: dict, **extra: str) -> dict[str, str]:
    """An intake handle opened while the link is live; reused after it is exhausted (the
    open itself refuses an exhausted link, like an unknown one)."""
    opened = await handle_headers(client, "intake", _token_from_url(link["url"]), **extra)
    assert isinstance(opened, dict), opened.text
    return opened


_SUBMIT = "/capabilities/intake/submit"
_UNKNOWN = "not-a-real-token-at-all"


# --- mint limit -------------------------------------------------------------------------


async def test_mint_limit_defaults_to_ten_and_accepts_one_to_hundred(client):
    token, family, member = await _ctx(client, "d3-mint@example.com")
    assert (await _mint_link(client, token, family, member, password_protect=False))[
        "max_uses"
    ] == 10
    for limit in (1, 100):
        link = await _mint_link(
            client, token, family, member, password_protect=False, max_uses=limit
        )
        assert link["max_uses"] == limit
        assert link["use_count"] == 0
    listed = await client.get(
        f"/families/{family}/members/{member}/intake-links", headers=auth(token)
    )
    assert sorted(row["max_uses"] for row in listed.json()) == [1, 10, 100]


@pytest.mark.security_foundation
@pytest.mark.parametrize("bad", [0, 101, True, 10.5, "10"])
async def test_mint_limit_out_of_range_creates_nothing(client, bad):
    token, family, member = await _ctx(client, f"d3-mint-bad-{uuid.uuid4().hex[:6]}@example.com")
    response = await client.post(
        f"/families/{family}/members/{member}/intake-links",
        json={"password_protect": False, "max_uses": bad},
        headers=auth(token),
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "max_uses"
    assert str(bad) not in str(response.json()["detail"][0].get("msg", ""))
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(IntakeLink)) == 0


@pytest.mark.parametrize("bad", [0, 101, True])
async def test_direct_mint_refuses_limit_before_any_effect(client, monkeypatch, bad):
    token, family, member = await _ctx(client, f"d3-direct-{uuid.uuid4().hex[:6]}@example.com")

    async def forbidden(*args, **kwargs):
        raise AssertionError("no password work before the limit check")

    monkeypatch.setattr(intake_service, "prepared_hash", forbidden)
    async with db.SessionLocal() as session:
        with pytest.raises(ValueError):
            await intake_service.mint_intake_link(
                session,
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                expires_in_days=7,
                created_by_user_id=uuid.uuid4(),
                principal=intake_service.INTAKE_LINK_PRINCIPAL,
                max_uses=bad,
            )
        assert await session.scalar(select(func.count()).select_from(IntakeLink)) == 0


# --- exhausted links --------------------------------------------------------------------


@pytest.mark.security_foundation
async def test_exhausted_link_reads_exactly_like_an_unknown_one(client):
    token, family, member = await _ctx(client, "d3-exhaust@example.com")
    link = await _mint_link(client, token, family, member, password_protect=False, max_uses=1)
    raw = _token_from_url(link["url"])
    assert (await _submit(client, link)).status_code == 200
    unknown = await intake_meta(client, _UNKNOWN)
    for response in (
        await intake_meta(client, raw),
        await intake_catalog(client, raw),
        await _submit(client, link),
    ):
        assert response.status_code == 404
        assert response.json() == unknown.json()
        assert response.headers["cache-control"] == "no-store"
    state = await link_state(link["id"])
    assert (state.use_count, state.max_uses) == (1, 1)
    assert await pending_count(family) == 1
    # The owner still sees it, to replace it deliberately.
    listed = await client.get(
        f"/families/{family}/members/{member}/intake-links", headers=auth(token)
    )
    row = next(r for r in listed.json() if r["id"] == link["id"])
    assert (row["use_count"], row["max_uses"], row["revoked_at"]) == (1, 1, None)
    # Replacement is a NEW link (new id/token), never a reset of the old row.
    fresh = await _mint_link(client, token, family, member, password_protect=False)
    assert fresh["id"] != link["id"] and fresh["url"] != link["url"]
    assert (await _submit(client, fresh)).status_code == 200
    assert (await link_state(link["id"])).use_count == 1


# --- family-wide pending cap ------------------------------------------------------------


@pytest.mark.security_foundation
async def test_pending_cap_is_family_wide_and_rejection_releases_it(client):
    token, family, member = await _ctx(client, "d3-cap@example.com")
    person = await _member(client, token, family, "Synthetic Relative")
    a = await _mint_link(client, token, family, member, password_protect=False)
    b = await _mint_link(client, token, family, person, password_protect=False)
    # Reviewed rows never hold a slot.
    await seed_submissions(family, member, 20, statuses=("applied", "rejected"))
    oldest = (await seed_submissions(family, member, 99))[0]
    assert (await _submit(client, a)).status_code == 200
    refused = await _submit(client, b)
    assert refused.status_code == 409
    assert refused.json() == {
        "detail": {"code": "intake_pending_limit", "message": INTAKE_PENDING_LIMIT_MESSAGE}
    }
    assert refused.headers["cache-control"] == "no-store"
    assert "Synthetic" not in refused.text
    assert await pending_count(family) == 100
    assert (await link_state(b["id"])).use_count == 0
    # Another family is unaffected.
    other_token, other_family, other_member = await _ctx(client, "d3-cap-other@example.com")
    other = await _mint_link(
        client, other_token, other_family, other_member, password_protect=False
    )
    assert (await _submit(client, other)).status_code == 200
    rejected = await client.post(
        f"/families/{family}/intake-submissions/{oldest}/reject", headers=auth(token)
    )
    assert rejected.status_code == 200, rejected.text
    assert (await _submit(client, b)).status_code == 200
    assert await pending_count(family) == 100
    assert (await link_state(b["id"])).use_count == 1


async def test_local_wizard_applies_at_the_cap(client):
    """The local wizard stores and applies in one transaction: it holds no pending slot, so
    a family at the cap can still record its own history."""
    token, family, member = await _ctx(client, "d3-local-cap@example.com")
    await seed_submissions(family, member, 100)
    local = await client.post(
        f"/families/{family}/members/{member}/intake-submissions",
        json=_rich_answers(),
        headers=auth(token),
    )
    assert local.status_code == 201, local.text
    assert local.json()["status"] == "applied"
    assert await pending_count(family) == 100


async def test_refused_submit_keeps_rate_and_charges_nothing_for_invalid_bodies(client):
    token, family, member = await _ctx(client, "d3-invalid@example.com")
    link = await _mint_link(client, token, family, member, password_protect=False, max_uses=1)
    bad = await _submit(
        client, link, {"answers": {"conditions": [{"label": "x", "code_system": "made-up"}]}}
    )
    assert bad.status_code == 400
    assert bad.json() == {"detail": "invalid submission"}
    assert "made-up" not in bad.text
    assert (await link_state(link["id"])).use_count == 0
    assert (await _submit(client, link)).status_code == 200


# --- metadata pages and authorised detail ----------------------------------------------


async def _walk(client, token: str, url: str) -> list[dict]:
    rows: list[dict] = []
    cursor = None
    seen: set[str] = set()
    while True:
        sep = "&" if "?" in url else "?"
        response = await client.get(
            f"{url}{sep}cursor={cursor}" if cursor else url, headers=auth(token)
        )
        assert response.status_code == 200, response.text
        rows.extend(response.json())
        cursor = response.headers.get("X-Next-Cursor")
        if cursor is None:
            return rows
        assert cursor not in seen
        seen.add(cursor)


@pytest.mark.security_foundation
async def test_summary_pages_carry_metadata_only_and_never_decrypt(client, monkeypatch):
    from app.api import intake as intake_api

    token, family, member = await _ctx(client, "d3-pages@example.com")
    other = await _member(client, token, family, "Second Person")
    ids = set(
        await seed_submissions(
            family, member, 230, equal_dates=True, statuses=("pending", "applied", "rejected")
        )
    )
    theirs = set(await seed_submissions(family, other, 3))
    opened = []

    def forbidden(*args, **kwargs):
        opened.append(kwargs.get("reason"))
        raise AssertionError("the summary list must not open the boundary")

    monkeypatch.setattr(intake_api, "open_family_cipher", forbidden)
    first = await client.get(f"/families/{family}/intake-submissions", headers=auth(token))
    assert first.status_code == 200
    assert len(first.json()) == 100
    assert first.headers["X-Next-Cursor"]
    assert all(set(row) == SUMMARY_KEYS for row in first.json())
    walked = await _walk(client, token, f"/families/{family}/intake-submissions")
    assert [r["id"] for r in walked] == list(dict.fromkeys(r["id"] for r in walked))
    assert {uuid.UUID(r["id"]) for r in walked} == ids | theirs
    only = await _walk(client, token, f"/families/{family}/intake-submissions?member_id={other}")
    assert {uuid.UUID(r["id"]) for r in only} == theirs
    pending = await _walk(
        client, token, f"/families/{family}/intake-submissions?status=pending&member_id={member}"
    )
    assert {r["status"] for r in pending} == {"pending"} and len(pending) == 77
    assert opened == []
    for bad in ("limit=0", "limit=501"):
        assert (
            await client.get(f"/families/{family}/intake-submissions?{bad}", headers=auth(token))
        ).status_code == 422
    # A cursor from another filter set is refused.
    stale = await client.get(
        f"/families/{family}/intake-submissions",
        params={"status": "pending", "cursor": first.headers["X-Next-Cursor"]},
        headers=auth(token),
    )
    assert stale.status_code == 422
    assert stale.json()["detail"]["code"] == "invalid_history_cursor"


@pytest.mark.security_foundation
@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer", "foreign"])
async def test_detail_authority_precedes_payload(client, monkeypatch, role):
    from app.api import intake as intake_api

    unique = uuid.uuid4().hex[:6]
    token, family, member = await _ctx(client, f"d3-detail-owner-{unique}@example.com")
    (sub_id,) = await seed_submissions(family, member, 1)
    reader_email = f"d3-detail-reader-{unique}@example.com"
    reader, _reader_family, _ = await _ctx(client, reader_email)
    if role in ("admin", "member", "viewer"):
        await join_as(family, reader_email, role)
    caller = token if role == "owner" else reader
    opened = []
    real_open = intake_api.open_family_cipher

    def observe(*args, **kwargs):
        opened.append(kwargs.get("reason"))
        return real_open(*args, **kwargs)

    monkeypatch.setattr(intake_api, "open_family_cipher", observe)
    detail = await client.get(
        f"/families/{family}/intake-submissions/{sub_id}", headers=auth(caller)
    )
    listed = await client.get(f"/families/{family}/intake-submissions", headers=auth(caller))
    if role in ("owner", "admin", "member"):
        assert detail.status_code == 200, detail.text
        assert detail.json()["answers"]["conditions"][0]["label"] == "Synthetic condition 0"
        assert listed.status_code == 200
        assert opened == ["review intake submissions"]
    else:
        assert detail.status_code == 404
        assert listed.status_code == 404
        assert "Synthetic" not in detail.text
        assert opened == []


async def test_member_cannot_apply_or_reject(client):
    unique = uuid.uuid4().hex[:6]
    token, family, member = await _ctx(client, f"d3-review-owner-{unique}@example.com")
    (sub_id,) = await seed_submissions(family, member, 1)
    email = f"d3-review-member-{unique}@example.com"
    reader, _, _ = await _ctx(client, email)
    await join_as(family, email, "member")
    for action in ("apply", "reject"):
        response = await client.post(
            f"/families/{family}/intake-submissions/{sub_id}/{action}", headers=auth(reader)
        )
        assert response.status_code == 404
        assert response.json() == {"detail": "submission not found"}
    assert await pending_count(family) == 1


@pytest.mark.security_foundation
async def test_keyed_retry_of_the_exhausting_submit_replays_its_acknowledgement(client):
    """A lost response on the submit that used the last slot: the same Idempotency-Key gets
    the original ack (no charge, no row); a new key or no key gets the unknown-token 404."""
    token, family, member = await _ctx(client, "d3-exhaust-replay@example.com")
    link = await _mint_link(client, token, family, member, password_protect=False, max_uses=3)
    handle = await _open(client, link)
    statuses = []
    for key in ("d3-key-0001", "d3-key-0001", None, "d3-key-0003", "d3-key-0003"):
        headers = {**handle, "Idempotency-Key": key} if key else handle
        response = await client.post(_SUBMIT, json=_rich_answers(), headers=headers)
        statuses.append(response.status_code)
        if response.status_code == 200:
            assert response.json() == {"ok": True}
            assert response.headers["cache-control"] == "no-store"
    assert statuses == [200, 200, 200, 200, 200]
    state = await link_state(link["id"])
    assert state.use_count == 3
    assert await pending_count(family) == 3
    unknown = await intake_submit(client, _UNKNOWN, _rich_answers())
    for headers in ({**handle, "Idempotency-Key": "d3-key-0004"}, handle):
        refused = await client.post(_SUBMIT, json=_rich_answers(), headers=headers)
        assert refused.status_code == 404
        assert refused.json() == unknown.json()
        assert refused.headers["cache-control"] == "no-store"
    assert (await link_state(link["id"])).use_count == 3
    assert await pending_count(family) == 3


@pytest.mark.security_foundation
async def test_another_familys_submission_never_resolves_through_this_path(client, monkeypatch):
    """IDOR: a real submission of family B, addressed through family A's path by A's owner,
    is the generic 404 on detail, apply and reject, with no boundary opened and B untouched."""
    from app.api import intake as intake_api
    from app.services import intake as service

    token_a, family_a, _member_a = await _ctx(client, "d3-idor-a@example.com")
    _token_b, family_b, member_b = await _ctx(client, "d3-idor-b@example.com")
    (theirs,) = await seed_submissions(family_b, member_b, 1)
    opened = []

    def forbidden(*args, **kwargs):
        opened.append(kwargs.get("reason"))
        raise AssertionError("no boundary may open for another family's submission")

    monkeypatch.setattr(intake_api, "open_family_cipher", forbidden)
    monkeypatch.setattr(service, "open_family_cipher", forbidden)
    base = f"/families/{family_a}/intake-submissions/{theirs}"
    for method, url in (("GET", base), ("POST", f"{base}/apply"), ("POST", f"{base}/reject")):
        response = await client.request(method, url, headers=auth(token_a))
        assert response.status_code == 404, (method, url, response.text)
        assert response.json() == {"detail": "submission not found"}
    assert opened == []
    assert await pending_count(family_b) == 1


@pytest.mark.security_foundation
@pytest.mark.parametrize("protected", [False, True])
async def test_exhausted_link_with_a_random_key_is_an_unknown_token(client, monkeypatch, protected):
    """No existence oracle: an exhausted link addressed with a key that has no receipt gets
    the unknown-token 404 before any password gate, KDF, rate limit or audit; only the key of
    the submit that exhausted it replays its ack."""
    from app.api import public
    from app.models.audit import AuditLog

    token, family, member = await _ctx(client, f"d3-oracle-{protected}@example.com")
    link = await _mint_link(client, token, family, member, password_protect=protected, max_uses=1)
    handle = await _open(client, link)
    pw = {"X-Share-Password": link["password"]} if protected else {}
    first = await client.post(
        _SUBMIT, json=_rich_answers(), headers={**handle, **pw, "Idempotency-Key": "d3-orc-0001"}
    )
    assert first.status_code == 200, first.text
    async with db.SessionLocal() as session:
        audits = await session.scalar(select(func.count()).select_from(AuditLog))
    work = []

    def observe(name, real):
        async def wrapped(*args, **kwargs):
            work.append(name)
            return await real(*args, **kwargs)

        return wrapped

    for name in ("_share_password_gate", "rate_limit", "network_rate_limit"):
        monkeypatch.setattr(public, name, observe(name, getattr(public, name)))
    unknown = await intake_submit(
        client, _UNKNOWN, _rich_answers(), headers={"Idempotency-Key": "d3-orc-0002"}
    )
    attempts = [
        {"json": _rich_answers(), "headers": {"Idempotency-Key": "d3-orc-0002"}},
        # A wrong password, a malformed body and an oversized body change nothing.
        {
            "json": _rich_answers(),
            "headers": {"Idempotency-Key": "d3-orc-0003", "X-Share-Password": "wrong-pass"},
        },
        {"content": b"{not json", "headers": {"Idempotency-Key": "d3-orc-0004"}},
        {"content": b"x" * (300 * 1024), "headers": {"Idempotency-Key": "d3-orc-0005"}},
    ]
    # Repeated tries never reach a limiter (so never a 429), because none runs.
    attempts += [
        {"json": _rich_answers(), "headers": {"Idempotency-Key": f"d3-orc-r{i:03d}"}}
        for i in range(25)
    ]
    for attempt in attempts:
        attempt["headers"] = {**handle, **attempt["headers"]}
        if "content" in attempt:
            attempt["headers"]["content-type"] = "application/json"
        response = await client.post(_SUBMIT, **attempt)
        assert response.status_code == unknown.status_code == 404, response.text
        assert response.content == unknown.content
        assert response.headers["cache-control"] == unknown.headers["cache-control"] == "no-store"
    assert work == []
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == audits
    replay = await client.post(
        _SUBMIT, json=_rich_answers(), headers={**handle, **pw, "Idempotency-Key": "d3-orc-0001"}
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == {"ok": True}
    assert "_share_password_gate" in work  # the real receipt still goes through the gate
    assert (await link_state(link["id"])).use_count == 1
    assert await pending_count(family) == 1


@pytest.mark.security_foundation
async def test_a_foreign_login_never_waits_on_the_family_lock(client, monkeypatch):
    """A login outside family B is refused by a cheap membership pre-check BEFORE B's crypto
    lock: list, detail, apply and reject are the generic 404 without ever queueing behind
    B's writers (the locked recheck still runs for members)."""
    from app.api import intake as intake_api

    token_a, _family_a, _member_a = await _ctx(client, "d3-lock-a@example.com")
    _token_b, family_b, member_b = await _ctx(client, "d3-lock-b@example.com")
    (theirs,) = await seed_submissions(family_b, member_b, 1)
    real_lock = intake_api.acquire_family_crypto_lock
    locked = []

    async def held(session, family_id, **kwargs):
        if str(family_id) == family_b:
            locked.append(family_id)
            raise AssertionError("a foreign login waited on family B's crypto lock")
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(intake_api, "acquire_family_crypto_lock", held)
    base = f"/families/{family_b}/intake-submissions"
    for method, url in (
        ("GET", base),
        ("GET", f"{base}/{theirs}"),
        ("POST", f"{base}/{theirs}/apply"),
        ("POST", f"{base}/{theirs}/reject"),
    ):
        response = await client.request(method, url, headers=auth(token_a))
        assert response.status_code == 404, (method, url, response.text)
    assert locked == []
    assert await pending_count(family_b) == 1


async def test_reject_runs_the_feature_policy_check_like_apply(client, monkeypatch):
    """With the intake feature switched off for the family, reject is refused as apply is,
    and the submission stays pending."""
    from fastapi import HTTPException

    from app.api import intake as intake_api

    token, family, member = await _ctx(client, "d3-reject-policy@example.com")
    (sub,) = await seed_submissions(family, member, 1)

    async def switched_off(*_args, **_kwargs):
        raise HTTPException(404, "Not Found")

    monkeypatch.setattr(intake_api, "require_target_policy", switched_off)
    response = await client.post(
        f"/families/{family}/intake-submissions/{sub}/reject", headers=auth(token)
    )
    assert response.status_code == 404, response.text
    assert await pending_count(family) == 1
