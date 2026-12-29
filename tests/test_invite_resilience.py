"""Inviting someone survives a slow mail relay and a lost response.

The invite, graduation-invite and resend endpoints used to await the invite email
inside the request, after the commit. smtplib's 15 s timeout is per socket operation, so a
slow or black-holed relay held the response past every client deadline (iOS 10 s). The
client then retried a request that had already committed — a second invitation, a second
managed person and seat for a named invite, and a second email whose link supersedes the
first. The send now runs in the background.

The invite form carries an ``Idempotency-Key`` (kind ``invitation``). Its retry
answers with the invitation the first attempt created — WITHOUT its token: only the hash is
stored, so the raw link cannot be re-issued, and the client says "use Resend for a link".
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.api import units as units_api
from app.models.family import Invitation
from app.services import email as email_service
from tests.test_idempotency import _auth, _ctx, _idem
from tests.test_idempotency_forms import _set_member_seats

# An awaited send never returns against a stalled relay; a spawned one returns at once.
_RESPONSE_BOUND_S = 5


class _Relay:
    def __init__(self, *, answer: bool) -> None:
        self.release = asyncio.Event()
        if answer:
            self.release.set()
        self.sent: list[tuple[str, str]] = []

    async def send(self, *, to: str, subject: str, text: str) -> None:
        await self.release.wait()
        self.sent.append((to, text))


def _use_relay(monkeypatch, relay: _Relay) -> None:
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: relay)
    monkeypatch.setattr("app.api.units.email_delivery_configured", lambda: True)


async def _managed_person(client, token: str, unit_id: str, name: str) -> str:
    resp = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _invitations(client, token: str, unit_id: str) -> list[dict]:
    resp = await client.get(f"/units/{unit_id}/invitations", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- The invite email never holds the response ------------------------------------------


async def _invite_request(client, monkeypatch, token: str, unit_id: str, path: str, invitee):
    """The (url, body) that sends ``invitee`` an invite email along ``path``. A resend needs
    a pending invitation first; it is made here, and its own email drained."""
    if path == "invite":
        return f"/units/{unit_id}/invitations", {"email": invitee}
    if path == "graduation":
        kid = await _managed_person(client, token, unit_id, "Kid")
        return f"/families/{unit_id}/members/{kid}/graduation-invite", {"email": invitee}
    _use_relay(monkeypatch, _Relay(answer=True))
    created = await client.post(
        f"/units/{unit_id}/invitations", json={"email": invitee}, headers=_auth(token)
    )
    assert created.status_code == 201, created.text
    await email_service.drain_spawned_emails(timeout=5)
    return f"/units/{unit_id}/invitations/{created.json()['id']}/resend", None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["invite", "graduation", "resend"])
async def test_a_stalled_relay_does_not_hold_the_invite_response(client, monkeypatch, path):
    token, unit_id, _ = await _ctx(client, f"invite-stalled-{path}@example.com")
    invitee = f"{path}-invitee@example.com"
    url, body = await _invite_request(client, monkeypatch, token, unit_id, path, invitee)
    relay = _Relay(answer=False)  # black-holed: smtplib would sit 15 s per socket operation
    _use_relay(monkeypatch, relay)

    resp = await asyncio.wait_for(
        client.post(url, json=body, headers=_auth(token)), timeout=_RESPONSE_BOUND_S
    )

    assert resp.status_code in (200, 201), resp.text
    raw_token = resp.json()["token"]
    assert raw_token  # the link is in the response, whatever the relay does
    # The relay never answered inside the bounded wait: no outcome is claimed — neither "sent"
    # nor "failed" (merged with master's email_delivery reporting, 2026-09-30).
    assert resp.json()["email_delivery"] is None
    # Still trying in the background — not abandoned with the response — and it carries the
    # link the response returned.
    relay.release.set()
    await email_service.drain_spawned_emails(timeout=5)
    assert [to for to, _ in relay.sent] == [invitee]
    # A graduation mail never carries a link: the link needs a key no mail server may see.
    assert (raw_token in relay.sent[0][1]) is (path != "graduation")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["invite", "graduation", "resend"])
async def test_the_invite_email_is_sent_only_after_the_invitation_commits(
    client, monkeypatch, path
):
    """An email spawned ahead of the commit can hand out a link to an invitation that then
    fails to commit. A fresh-session read cannot tell here — the SQLite lane shares one
    connection (StaticPool), so it sees uncommitted rows — so the order is read off the
    session events instead: an Invitation flushed (a resend updates it), then committed."""
    token, unit_id, _ = await _ctx(client, f"invite-commit-{path}@example.com")
    invitee = f"{path}-commit@example.com"
    url, body = await _invite_request(client, monkeypatch, token, unit_id, path, invitee)
    relay = _Relay(answer=True)
    _use_relay(monkeypatch, relay)

    state = {"flushed": False, "committed": False}
    committed_at_spawn: list[bool] = []

    def _flushed(session, _flush_context) -> None:
        # after_flush still shows the pre-flush new/dirty sets.
        if any(isinstance(o, Invitation) for o in session.new | session.dirty):
            state["flushed"] = True

    def _committed(_session) -> None:
        if state["flushed"]:
            state["committed"] = True

    real_spawn = units_api.spawn_email

    def _spawn_after_commit(coro, **kwargs):
        committed_at_spawn.append(state["committed"])
        return real_spawn(coro, **kwargs)

    monkeypatch.setattr(units_api, "spawn_email", _spawn_after_commit)
    event.listen(Session, "after_flush", _flushed)
    event.listen(Session, "after_commit", _committed)
    try:
        resp = await client.post(url, json=body, headers=_auth(token))
    finally:
        event.remove(Session, "after_flush", _flushed)
        event.remove(Session, "after_commit", _committed)

    assert resp.status_code in (200, 201), resp.text
    assert committed_at_spawn == [True]
    await email_service.drain_spawned_emails(timeout=5)
    assert [to for to, _ in relay.sent] == [invitee]


# --- The invitation form kind -------------------------------------------------------


@pytest.mark.asyncio
async def test_an_invite_replay_returns_the_same_invitation_without_its_token(client, monkeypatch):
    relay = _Relay(answer=True)
    _use_relay(monkeypatch, relay)
    token, unit_id, _ = await _ctx(client, "invite-replay@example.com")
    url = f"/units/{unit_id}/invitations"
    body = {"email": "sister@example.com", "role": "admin"}
    headers = _idem(token, "invite-replay-key-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert first.json()["token"]
    # The response was lost; the still-open form submits again under the same key.
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text

    fields = ("id", "family_id", "email", "role", "status", "member_id", "kind")
    assert {f: replay.json()[f] for f in fields} == {f: first.json()[f] for f in fields}
    # Only the token's hash is stored: the replay cannot hand the raw link out again.
    assert replay.json()["token"] is None
    assert [i["id"] for i in await _invitations(client, token, unit_id)] == [first.json()["id"]]
    await email_service.drain_spawned_emails(timeout=5)
    assert [to for to, _ in relay.sent] == ["sister@example.com"]  # one email, not two


@pytest.mark.asyncio
async def test_a_named_invite_replay_at_the_seat_limit_answers_and_adds_no_one(client):
    """A named invite creates the managed person, so its first attempt can take the last
    seat. The retry must not meet the seat 403 for the person it is asking about."""
    token, unit_id, _ = await _ctx(client, "invite-seat@example.com")
    await _set_member_seats(unit_id, 2)  # the self person + one
    url = f"/units/{unit_id}/invitations"
    body = {"email": "dad@example.com", "name": "Dad"}
    headers = _idem(token, "invite-seat-key-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["member_id"] == first.json()["member_id"]

    members = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert [m["display_name"] for m in members.json()].count("Dad") == 1

    fresh_body = {"email": "gran@example.com", "name": "Gran"}
    fresh_headers = _idem(token, "invite-seat-key-0002")
    fresh = await client.post(url, json=fresh_body, headers=fresh_headers)
    assert fresh.status_code == 409, fresh.text  # Typed capacity, not authority
    assert fresh.json()["detail"]["code"] == "member_limit_reached"

    # The refused attempt rolled its reservation back with it: once a seat is free, the same
    # form's key creates, rather than replaying an invitation that was never made.
    await _set_member_seats(unit_id, 3)
    retried = await client.post(url, json=fresh_body, headers=fresh_headers)
    assert retried.status_code == 201, retried.text
    assert retried.json()["token"]  # a create, not a replay
    assert retried.json()["id"] != first.json()["id"]
    members = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert [m["display_name"] for m in members.json()].count("Gran") == 1


@pytest.mark.asyncio
async def test_an_invite_key_is_scoped_to_its_unit_and_its_kind(client):
    token, unit_id, _ = await _ctx(client, "invite-scope@example.com")
    person = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Cousin"},
        headers=_idem(token, "invite-scope-key-0001"),
    )
    assert person.status_code == 201, person.text
    as_invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "cousin@example.com"},
        headers=_idem(token, "invite-scope-key-0001"),
    )
    assert as_invite.status_code == 409, as_invite.text

    invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "aunt@example.com"},
        headers=_idem(token, "invite-scope-key-0002"),
    )
    assert invite.status_code == 201, invite.text
    from tests.quota_cases import legacy_second_family

    other_unit_id = await legacy_second_family(client, token, "Second")
    cross_unit = await client.post(
        f"/units/{other_unit_id}/invitations",
        json={"email": "aunt@example.com"},
        headers=_idem(token, "invite-scope-key-0002"),
    )
    assert cross_unit.status_code == 409, cross_unit.text
    assert await _invitations(client, token, other_unit_id) == []


# --- Postgres lane ----------------------------------------------------------------------------


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_same_key_invites_make_one_invitation(pg_client, monkeypatch):
    """The abandoned attempt and its retry can be in flight at once. The family lock the
    admin dependency takes serializes them, so the second finds the first's receipt and
    replays; a barrier holding both past the initial lookup would deadlock on that lock."""
    import app.services.idempotency as service

    relay = _Relay(answer=True)
    _use_relay(monkeypatch, relay)
    token, unit_id, _ = await _ctx(pg_client, f"invite-race-{uuid.uuid4().hex}@example.com")
    url = f"/units/{unit_id}/invitations"
    body = {"email": "racing-sister@example.com"}
    headers = _idem(token, "invite-concurrent-0001")
    # reserve() reads the receipt through receipt_for (the header-free
    # reserve_key path was split out of it); patching _receipt there recorded nothing.
    lookup = service.receipt_for
    lookups: list[bool] = []

    async def recording_lookup(*args, **kwargs):
        result = await lookup(*args, **kwargs)
        lookups.append(result is None)
        return result

    monkeypatch.setattr(service, "receipt_for", recording_lookup)
    first, replay = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=body, headers=headers),
            pg_client.post(url, json=body, headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == replay.status_code == 201, (first.text, replay.text)
    assert first.json()["id"] == replay.json()["id"]
    # Exactly one of them created (and holds the raw link); the other replayed.
    assert sorted(r.json()["token"] is None for r in (first, replay)) == [False, True]
    # One empty lookup, then the waiter's finds the receipt: the lock, not the unique key, decides.
    assert lookups == [True, False]
    assert [i["id"] for i in await _invitations(pg_client, token, unit_id)] == [first.json()["id"]]
    await email_service.drain_spawned_emails(timeout=5)
    assert [to for to, _ in relay.sent] == ["racing-sister@example.com"]


@pytest.mark.asyncio
async def test_an_invite_retry_with_other_details_is_refused(client):
    """Answering with the first invitation would tell the inviter that the corrected address
    was invited, when the link went to the wrong one."""
    token, unit_id, _ = await _ctx(client, "invite-changed@example.com")
    url = f"/units/{unit_id}/invitations"
    robin = await _managed_person(client, token, unit_id, "Robin")
    sam = await _managed_person(client, token, unit_id, "Sam")
    headers = _idem(token, "invite-changed-0001")
    body = {"email": "wrong@example.com", "role": "member", "member_id": robin}
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text

    for change in (
        {"email": "right@example.com"},
        {"role": "viewer"},
        {"member_id": sam},
        {"member_id": None},
        {"member_id": None, "name": "Kim"},
    ):
        refused = await client.post(url, json={**body, **change}, headers=headers)
        assert refused.status_code == 409, (change, refused.text)
        assert "already created from this form" in refused.json()["detail"]
    # The address compares as it is stored, in lower case.
    replay = await client.post(url, json={**body, "email": "Wrong@Example.com"}, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert len(await _invitations(client, token, unit_id)) == 1

    # A named invite: the first attempt created the person, so the retry names no id.
    named = {"email": "gran@example.com", "name": "Gran"}
    headers = _idem(token, "invite-changed-0002")
    first = await client.post(url, json=named, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=named, headers=headers)
    assert replay.json()["id"] == first.json()["id"]
    for change in ({"email": "nan@example.com"}, {"name": "Nan"}, {"name": None}):
        refused = await client.post(url, json={**named, **change}, headers=headers)
        assert refused.status_code == 409, (change, refused.text)
