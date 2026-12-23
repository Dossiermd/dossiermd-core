"""Invitation-bound inbox proof primitives; no HTTP authority or PostgreSQL race claims."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import get_settings
from app.models.email_challenge import EmailChallenge
from app.models.family import Invitation, InvitationStatus, Role
from app.models.user import User
from app.services import email_verification as ev
from app.services import invitation_proof as ip
from app.services.email import MailIntent, MailReservation
from app.services.invitation_proof import credential_commitment
from tests.account_acceptance import valid_acceptance
from tests.capability_client import HANDLE, invite_preview, open_capability
from tests.capability_helpers import HandleStore
from tests.capability_retirement_cases import RETIRED_BODY

PASSWORD = "recipient chooses this password"
UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


class InviteStore(HandleStore):
    """The capability handle store plus ScriptClient's recorded, always-admitted evals, so
    admission tests can still observe and refuse every admission script."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list = []

    async def eval(self, script, number, *args):  # type: ignore[no-untyped-def]
        self.calls.append((script, number, args))
        return 1


async def _handle(client, token: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    opened = await open_capability(client, "invite", token)
    assert opened.status_code == 200, opened.text
    return {HANDLE: opened.json()["handle"]}


def _invitation(**over) -> Invitation:
    values = {
        "id": uuid.uuid4(),
        "family_id": uuid.uuid4(),
        "member_id": uuid.uuid4(),
        "invited_by_user_id": uuid.uuid4(),
        "kind": "join",
        "email": "recipient@example.com",
        "token": "a" * 64,
        "role": Role.member,
        "moveout_retention": None,
        "moveout_connect": True,
        "status": InvitationStatus.pending,
        "expires_at": dt.datetime.now(dt.UTC) + dt.timedelta(days=1),
    }
    values.update(over)
    return Invitation(**values)


async def _user(session) -> User:
    user = User(
        id=uuid.uuid4(),
        email="recipient@example.com",
        password_hash="existing hash",
        display_name="Recipient",
        token_version=2,
    )
    session.add(user)
    await session.flush()
    return user


def _registration() -> dict:
    return {
        "display_name": "Recipient",
        "country": "GB",
        "acceptance": valid_acceptance(),
        "submitted_at": "2026-10-16T12:00:00+00:00",
    }


async def _issued(session, invitation=None):
    invitation = invitation if invitation is not None else _invitation()
    issued = await ip.issue_invite_challenge(
        session,
        invitation,
        password=PASSWORD,
        registration=_registration(),
    )
    return invitation, issued


def _check(issued, invitation, **over):
    values = {"password": PASSWORD, "user": None, "code": issued.code, "proof_token": None}
    values.update(over)
    return ip.check_invite_proof(issued.challenge, invitation, **values)


@pytest.mark.asyncio
async def test_invite_purpose_scope_and_five_ascii_guesses(db_session):
    invite_id = uuid.uuid4()
    first = await ev.issue_challenge(
        db_session,
        purpose=ev.ChallengePurpose.invite,
        email="recipient@example.com",
        invite_id=invite_id,
        payload={"version": 1},
    )
    other = await ev.issue_challenge(
        db_session,
        purpose=ev.ChallengePurpose.invite,
        email="other@example.com",
        invite_id=uuid.uuid4(),
        payload={"version": 1},
    )
    assert ev.check_code(first.challenge, " ".join(first.code))
    assert not ev.check_code(first.challenge, "１２３４５６")
    assert first.challenge.attempts == 1
    wrong = "000000" if first.code != "000000" else "111111"
    for _ in range(4):
        assert not ev.check_code(first.challenge, wrong)
    await db_session.commit()
    await db_session.refresh(first.challenge)
    assert first.challenge.attempts == 5
    assert not ev.is_live(first.challenge)
    assert first.challenge.consumed_at is None
    assert ev.is_live(other.challenge)
    assert len(ev.ChallengePurpose.invite_graduate.value) == 15


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["invite", "invite_graduate"])
async def test_invite_issuance_requires_invitation_id(db_session, purpose):
    with pytest.raises(ValueError, match="invite_id"):
        await ev.issue_challenge(
            db_session,
            purpose=ev.ChallengePurpose(purpose),
            email="recipient@example.com",
        )


def test_credential_commitment_binds_every_input():
    challenge_id = uuid.uuid4()
    binding = {
        "version": 1,
        "invite_id": str(uuid.uuid4()),
        "kind": "join",
        "family_id": str(uuid.uuid4()),
        "member_id": None,
        "email": "recipient@example.com",
        "token_hash": "a" * 64,
    }
    value = credential_commitment(challenge_id, binding, PASSWORD)
    assert len(value) == 64
    assert value == credential_commitment(
        challenge_id, dict(reversed(list(binding.items()))), PASSWORD
    )
    assert value != credential_commitment(uuid.uuid4(), binding, PASSWORD)
    assert value != credential_commitment(challenge_id, binding, PASSWORD + "!")
    for key in binding:
        assert value != credential_commitment(challenge_id, {**binding, key: "changed"}, PASSWORD)


def test_credential_commitment_known_vector_and_secret(monkeypatch):
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("invitation commitment test key"))
    binding = {
        "version": 1,
        "invite_id": "00000000-0000-0000-0000-000000000001",
        "email": "recipient@example.com",
        "member_id": None,
    }
    value = credential_commitment(
        uuid.UUID("00000000-0000-0000-0000-000000000002"),
        binding,
        "recipient password £",
    )
    assert value == "c312422d2fd16227892445066e5198bd9ee331a9925e21c8f154af6233c37293"
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("another key"))
    assert value != credential_commitment(
        uuid.UUID("00000000-0000-0000-0000-000000000002"),
        binding,
        "recipient password £",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,purpose", [("join", "invite"), ("graduation", "invite_graduate")])
@pytest.mark.parametrize("proof", ["code", "link"])
async def test_proof_requires_bound_credentials_and_consumes_once(db_session, kind, purpose, proof):
    invitation, issued = await _issued(
        db_session, _invitation(kind=kind, member_id=None, email="Recipient@EXAMPLE.COM ")
    )
    ch = issued.challenge
    await db_session.commit()
    await db_session.refresh(ch)
    assert ch.purpose == purpose
    assert ch.email == "Recipient@EXAMPLE.COM "
    assert ch.user_id is None
    assert 1795 < (ev._utc(ch.expires_at) - ev._now()).total_seconds() <= 1800
    payload = ch.payload
    assert payload["member_id"] is None
    assert {k: payload[k] for k in _registration()} == _registration()
    for secret in (PASSWORD, issued.code, issued.link_token):
        assert json.dumps(secret) not in json.dumps(payload)
    assert "password_hash" not in payload
    args = {} if proof == "code" else {"code": None, "proof_token": issued.link_token}
    assert _check(issued, invitation, **args)
    assert ch.attempts == 0 and ch.consumed_at is None
    ev.consume(ch)
    await db_session.commit()
    await db_session.refresh(ch)
    assert ch.payload is None
    assert not _check(issued, invitation, **args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("id", uuid.UUID(int=1)),
        ("family_id", uuid.UUID(int=2)),
        ("member_id", None),
        ("email", "changed@example.com"),
        ("kind", "graduation"),
        ("token", "b" * 64),
        ("invited_by_user_id", None),
        ("role", Role.owner),
        ("moveout_retention", "placeholder"),
        ("moveout_connect", False),
        ("status", InvitationStatus.revoked),
        ("status", InvitationStatus.accepted),
        ("expires_at", dt.datetime(2000, 1, 1, tzinfo=dt.UTC)),
    ],
)
async def test_proof_rejects_changed_or_unavailable_offer(db_session, field, value):
    invitation, issued = await _issued(db_session)
    setattr(invitation, field, value)
    assert not _check(issued, invitation)
    assert issued.challenge.consumed_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    [
        "display_name",
        "country",
        "acceptance",
        "submitted_at",
    ],
)
async def test_registration_details_are_part_of_commitment(db_session, field):
    invitation, issued = await _issued(db_session)
    issued.challenge.payload = {**issued.challenge.payload, field: "changed"}
    assert not _check(issued, invitation)
    assert issued.challenge.attempts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, {}, {"version": 0}, {"version": 1}])
async def test_legacy_or_missing_binding_expires_and_clears(db_session, payload):
    invitation, issued = await _issued(db_session)
    issued.challenge.payload = payload
    assert not _check(issued, invitation)
    await db_session.commit()
    await db_session.refresh(issued.challenge)
    assert issued.challenge.payload is None
    assert not ev.is_live(issued.challenge)
    assert issued.challenge.attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        "wrong_code",
        "unicode_code",
        "wrong_password",
        "missing_password",
        "wrong_link",
        "both_proofs",
        "neither_proof",
        "both_wrong",
    ],
)
async def test_proof_and_password_misses_share_five_persisted_guesses(db_session, refusal):
    invitation, issued = await _issued(db_session)
    wrong = "000000" if issued.code != "000000" else "111111"
    args = {
        "wrong_code": {"code": wrong},
        "unicode_code": {"code": "１２３４５６"},
        "wrong_password": {"password": "wrong"},
        "missing_password": {"password": None},
        "wrong_link": {"code": None, "proof_token": "wrong"},
        "both_proofs": {"proof_token": issued.link_token},
        "neither_proof": {"code": None},
        "both_wrong": {"code": wrong, "password": "wrong"},
    }[refusal]
    for attempt in range(1, 6):
        assert not _check(issued, invitation, **args)
        await db_session.commit()
        await db_session.refresh(issued.challenge)
        assert issued.challenge.attempts == attempt
        assert issued.challenge.consumed_at is None
    assert not _check(issued, invitation)
    assert issued.challenge.attempts == 5
    assert not ev.is_live(issued.challenge)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["expired", "consumed", "signup", "wrong_invite_purpose"])
async def test_proof_rejects_dead_and_cross_purpose_challenges(db_session, state):
    invitation, issued = await _issued(db_session)
    if state == "expired":
        issued.challenge.expires_at = ev._now() - dt.timedelta(seconds=1)
    elif state == "consumed":
        ev.consume(issued.challenge)
    else:
        issued.challenge.purpose = "signup" if state == "signup" else "invite_graduate"
    assert not _check(issued, invitation, code=None, proof_token=issued.link_token)
    assert issued.challenge.attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "user_id", "token_version", "email", "missing_user"])
async def test_existing_account_proof_binds_current_login_not_a_new_password(db_session, change):
    user = await _user(db_session)
    invitation = _invitation()
    issued = await ip.issue_invite_challenge(
        db_session,
        invitation,
        password=None,
        registration=None,
        user=user,
    )
    payload = issued.challenge.payload
    assert payload["mode"] == "existing"
    assert payload["user_id"] == str(user.id)
    assert payload["token_version"] == 2
    assert "credential_commitment" not in payload and "display_name" not in payload
    if change == "user_id":
        user = User(id=uuid.uuid4(), email=user.email, token_version=2)
    elif change == "token_version":
        user.token_version += 1
    elif change == "email":
        user.email = "changed@example.com"
    elif change == "missing_user":
        user = None
    assert _check(issued, invitation, password=None, user=user) is (change is None)
    assert issued.challenge.attempts == (0 if change is None else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("new_kind", ["join", "graduation"])
async def test_resend_supersedes_only_the_same_invitation_across_purposes(db_session, new_kind):
    user = await _user(db_session)
    signup = await ev.issue_challenge(
        db_session,
        purpose=ev.ChallengePurpose.signup,
        email=user.email,
    )
    change = await ev.issue_challenge(
        db_session,
        purpose=ev.ChallengePurpose.change,
        email="new@example.com",
        user_id=user.id,
    )
    invitation, first = await _issued(db_session)
    other_invitation, other = await _issued(db_session)
    invitation.kind = new_kind
    _, newest = await _issued(db_session, invitation)
    await db_session.commit()
    await db_session.refresh(first.challenge)
    if new_kind == "join":
        # The same offer re-arms its one row; the first proof stands until the new mail is sent.
        assert newest.challenge.id == first.challenge.id
        assert _check(first, invitation, code=None, proof_token=first.link_token)
    else:
        assert first.challenge.payload is None and not ev.is_live(first.challenge)
        assert not _check(first, invitation, code=None, proof_token=first.link_token)
    assert _check(newest, invitation)
    assert _check(other, other_invitation)
    assert ev.check_code(signup.challenge, signup.code)
    assert ev.check_code(change.challenge, change.code)


@pytest.mark.asyncio
async def test_cutover_expires_only_pending_invite_rows_in_bounded_committed_batches(db_session):
    now = ev._now()
    rows = [
        EmailChallenge(
            id=uuid.uuid4(),
            purpose="invite" if i % 2 == 0 else "invite_graduate",
            email="recipient@example.com",
            code_hmac="a" * 64,
            link_hash=f"{i:064x}",
            expires_at=now + dt.timedelta(minutes=30) if i % 2 == 0 else now - dt.timedelta(days=1),
            payload=None if i % 2 == 0 else {"version": 0},
        )
        for i in range(503)
    ]
    controls = [
        EmailChallenge(
            id=uuid.uuid4(),
            purpose=purpose,
            email="control@example.com",
            code_hmac="a" * 64,
            link_hash=f"{600 + i:064x}",
            expires_at=now + dt.timedelta(minutes=30),
            payload={"version": 0},
            consumed_at=now if purpose == "invite" else None,
        )
        for i, purpose in enumerate(("signup", "change", "verify", "invite"))
    ]
    dead = EmailChallenge(
        id=uuid.uuid4(),
        purpose="invite_graduate",
        email="dead@example.com",
        code_hmac="a" * 64,
        link_hash="f" * 64,
        expires_at=now - dt.timedelta(days=1),
        payload=None,
    )
    db_session.add_all([*rows, *controls, dead])
    await db_session.commit()
    counts = []
    for _ in range(4):
        count = await ip.expire_pending_invite_proofs(db_session)
        await db_session.commit()
        counts.append(count)
        if count == 0:
            break
    assert counts == [500, 3, 0]
    for row in (await db_session.scalars(select(EmailChallenge))).all():
        if row.id in {control.id for control in controls}:
            assert row.payload == {"version": 0}
            assert ev._utc(row.expires_at) > now
        else:
            assert row.payload is None and ev._utc(row.expires_at) <= now + dt.timedelta(seconds=10)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["join", "graduation"])
@pytest.mark.parametrize("existing", [False, True])
async def test_mail_builds_fragment_before_spawn_and_passes_only_values(
    db_session,
    mail,
    monkeypatch,
    kind,
    existing,
):
    import inspect

    from app.services.email import spawn_email

    user = await _user(db_session) if existing else None
    invitation = _invitation(kind=kind)
    issued = await ip.issue_invite_challenge(
        db_session,
        invitation,
        password=None if existing else PASSWORD,
        registration=None if existing else _registration(),
        user=user,
    )
    await db_session.commit()
    captured = []

    def capture(coro, *, label):
        send = inspect.getcoroutinelocals(coro)["send"]
        captured.append((label, dict(inspect.getcoroutinelocals(send))))
        return spawn_email(coro, label=label)

    monkeypatch.setattr(ip, "spawn_email", capture)
    monkeypatch.setattr("app.services.email.web_base_url", lambda: "https://app.example.com")
    expected_fragment = {
        "token": [issued.link_token],
        "challenge_id": [str(issued.challenge.id)],
        "mode": ["existing" if existing else "create"],
    }
    expected_event = issued.reservation.intent.dedupe_id
    ip.spawn_invite_proof_mail(
        issued,
        inviter_user_id=invitation.invited_by_user_id,
        family_id=invitation.family_id,
    )
    label, values = captured[0]
    assert label == "invitation-proof"
    assert values["event_id"] == expected_event
    assert values["inviter_user_id"] == invitation.invited_by_user_id
    assert values["family_id"] == invitation.family_id
    assert values["reservation"] is issued.reservation
    assert all(isinstance(value, (str, uuid.UUID, MailReservation)) for value in values.values())

    def late_link():
        raise AssertionError("link must be built before the coroutine is spawned")

    monkeypatch.setattr("app.services.email.web_base_url", late_link)
    issued.challenge.email = "changed@example.com"
    ev.consume(issued.challenge)
    await db_session.close()
    await mail.flush()
    message = mail.to("recipient@example.com")[-1]
    assert mail.last_code("recipient@example.com") == issued.code
    link = next(line for line in message["text"].splitlines() if line.startswith("https://"))
    parsed = urlsplit(link)
    assert parsed.path == "/accept-invite" and parsed.query == ""
    assert parse_qs(parsed.fragment) == expected_fragment
    assert "30 minutes" in message["text"]
    assert "confirm" in message["text"].lower()
    assert "sign in" in message["text"].lower() if existing else "password" in message["text"]
    assert PASSWORD not in message["text"]
    # No raw offer rides the proof mail: neither the invitation's stored hash nor a field.
    assert "invite_token" not in message["text"] and "proof_token" not in message["text"]


@pytest.mark.asyncio
async def test_invite_proof_mail_is_reserved_before_rotation_and_not_charged_twice(
    db_session, mail, monkeypatch
):
    from app.services import email as email_service

    reserved = []
    reserve_email = email_service.reserve_email

    async def reserve(intent):
        reserved.append(intent)
        assert await db_session.scalar(select(EmailChallenge.id)) is None
        return await reserve_email(intent)

    async def no_late_reservation(intent):
        pytest.fail("delivery must reuse the proof's invitation reservation")

    monkeypatch.setattr(ip, "reserve_email", reserve, raising=False)
    invitation, issued = await _issued(db_session)
    assert len(reserved) == 1 and issued.reservation is not None
    assert reserved[0] == MailIntent(
        "invitation",
        invitation.email,
        issued.reservation.intent.dedupe_id,
        invitation.invited_by_user_id,
        invitation.family_id,
        recipient_requested=True,
    )
    assert reserved[0].dedupe_id.startswith("invite-proof:")
    monkeypatch.setattr(email_service, "reserve_email", no_late_reservation)
    await db_session.commit()
    ip.spawn_invite_proof_mail(
        issued,
        inviter_user_id=invitation.invited_by_user_id,
        family_id=invitation.family_id,
    )
    await mail.flush()
    assert mail.last_code(invitation.email) == issued.code
    assert issued.reservation.used


@pytest.mark.asyncio
async def test_suppressed_invite_proof_mail_never_reaches_the_relay_or_retries(monkeypatch):
    from fastapi import HTTPException

    from app.services import email as email_service

    reserved, relayed = [], []

    async def refuse(intent):
        reserved.append(intent)
        raise HTTPException(429, headers={"Retry-After": "60"})

    class Relay:
        async def send(self, **message):
            relayed.append(message)

    monkeypatch.setattr(email_service, "reserve_email", refuse)
    monkeypatch.setattr(email_service, "get_email_sender", lambda: Relay())
    await ip._deliver_invite_proof_mail(
        email="recipient@example.com",
        subject="Your DossierMD code: 123456",
        text="body",
        inviter_user_id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        event_id="invite-proof:event",
    )
    assert [(i.purpose, i.recipient_requested) for i in reserved] == [("invitation", True)]
    assert relayed == []


def test_email_error_remains_the_existing_public_alias():
    from app.api.auth_email import CODE_INVALID

    assert CODE_INVALID is ev.CODE_INVALID
    assert CODE_INVALID == {"code": "code_invalid", "message": "That code is wrong or has expired."}


@pytest.mark.parametrize("nested", [{1: True}, [{"deeper": {1: True}}]])
def test_commitment_rejects_non_string_json_keys_recursively(nested):
    challenge_id = uuid.uuid4()
    credential_commitment(challenge_id, {"nested": {"1": True}}, PASSWORD)
    with pytest.raises(ValueError, match="string"):
        credential_commitment(challenge_id, {"nested": nested}, PASSWORD)


def test_commitment_refuses_nan():
    with pytest.raises(ValueError):
        credential_commitment(uuid.uuid4(), {"nested": [float("nan")]}, PASSWORD)


@pytest.mark.asyncio
async def test_offer_normalization_never_rewrites_stored_recipient(db_session):
    invitation, issued = await _issued(db_session, _invitation(email="re\u0301cipient@example.com"))
    assert issued.challenge.email == "re\u0301cipient@example.com"
    assert ip._email(invitation.email) == "récipient@example.com"
    assert _check(issued, invitation)
    invitation.email = "récipient@example.com"
    assert not _check(issued, invitation)


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["invite", "invite_graduate"])
async def test_generic_link_rejects_invitation_purposes(client, mail, verification_on, purpose):
    import app.db as db

    async with db.SessionLocal() as session:
        user = await _user(session)
        issued = await ev.issue_challenge(
            session,
            purpose=ev.ChallengePurpose(purpose),
            email=user.email,
            user_id=user.id,
            invite_id=uuid.uuid4(),
            payload={"version": 1},
        )
        token = issued.link_token
        challenge_id = issued.challenge.id
        await session.commit()
    retired = await client.post("/auth/email/verify-link", json={"token": token})
    assert retired.status_code == 410 and retired.json() == RETIRED_BODY
    refused = await open_capability(client, "verify_email", token)
    assert refused.status_code == 404, refused.text
    assert refused.json() == UNAVAILABLE
    async with db.SessionLocal() as session:
        assert (await session.get(EmailChallenge, challenge_id)).consumed_at is None
        assert (await session.get(User, user.id)).email_verified_at is None


@pytest.fixture
async def invite_case(request, client, mail):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_flow import _register

    kind = request.param if hasattr(request, "param") else "join"
    owner = await _register(client, "owner@example.com")
    headers = {"Authorization": "Bearer " + owner["access_token"]}
    family = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    member = (
        await client.post(
            f"/families/{family}/members",
            headers=headers,
            json={"display_name": "Recipient", "relationship_label": "Child"},
        )
    ).json()["id"]
    path = (
        f"/units/{family}/invitations"
        if kind == "join"
        else f"/families/{family}/members/{member}/graduation-invite"
    )
    body = (
        {"email": "recipient@example.com", "member_id": member}
        if kind == "join"
        else {"email": "recipient@example.com", "create_connection": False}
    )
    invitation = await client.post(path, headers=headers, json=body)
    assert invitation.status_code == 201, invitation.text
    store = InviteStore()
    app.dependency_overrides[get_redis] = lambda: store
    return {
        "kind": kind,
        "family_id": uuid.UUID(family),
        "member_id": uuid.UUID(member),
        "invite_id": uuid.UUID(invitation.json()["id"]),
        "token": invitation.json()["token"],
        "email": "recipient@example.com",
        "headers": headers,
        "store": store,
        "path": "/auth/register-and-accept" if kind == "join" else "/auth/register-and-graduate",
        "body": {
            "password": PASSWORD,
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    }


async def _offer(client, case) -> dict[str, str]:  # type: ignore[no-untyped-def]
    """The case's opened offer handle, opened once like the accept page does."""
    if "handle" not in case:
        case["handle"] = await _handle(client, case["token"])
    return case["handle"]


async def _start(client, mail, case):
    response = await client.post(
        case["path"], json=case["body"], headers=await _offer(client, case)
    )
    assert response.status_code == 202, response.text
    assert set(response.json()) == {"status", "challenge_id"}
    assert "no-store" in response.headers["cache-control"]
    await mail.flush()
    return {
        "challenge_id": response.json()["challenge_id"],
        "password": PASSWORD,
        "code": mail.last_code(case["email"]),
    }


async def _verify(client, case, proof, headers=None):  # type: ignore[no-untyped-def]
    return await client.post(
        "/auth/invitations/verify", json=proof, headers=headers or await _offer(client, case)
    )


@pytest.mark.asyncio
async def test_suspension_after_proof_check_refuses_final_consumption(
    client, mail, invite_case, monkeypatch
):
    import app.api.auth as auth
    import app.db as db

    proof = await _start(client, mail, invite_case)
    original = auth._invitation_kdf

    async def suspend_after_kdf(*args, **kwargs):
        result = await original(*args, **kwargs)
        async with db.SessionLocal() as session:
            invitation = await session.get(Invitation, invite_case["invite_id"])
            inviter = await session.get(User, invitation.invited_by_user_id)
            inviter.is_active = False
            inviter.token_version += 1
            await session.commit()
        return result

    monkeypatch.setattr(auth, "_invitation_kdf", suspend_after_kdf)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "invitation_unavailable"
    assert "access_token" not in response.json() and "recovery_code" not in response.json()
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(select(User.id).where(User.email == invite_case["email"])) is None
        )
        invitation = await session.get(Invitation, invite_case["invite_id"])
        assert invitation.status == InvitationStatus.pending
        challenge = await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        assert challenge.consumed_at is None and challenge.attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
async def test_sender_token_never_creates_login_claim_or_phrase(
    client, mail, invite_case, monkeypatch
):
    import app.api.auth as auth
    import app.db as db
    from app.models.family import FamilyMember

    case = invite_case
    proof = await _start(client, mail, case)
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User).where(User.email == case["email"])) is None
        assert (await session.get(FamilyMember, case["member_id"])).user_id is None
        assert (await session.get(Invitation, case["invite_id"])).status == InvitationStatus.pending

    def forbidden(*a, **kw):
        pytest.fail("wrong proof reached credential or domain work")

    for name in ("_invitation_kdf", "prepare_move_out", "apply_acceptance"):
        monkeypatch.setattr(auth, name, forbidden)
    wrong = "000000" if proof["code"] != "000000" else "111111"
    refused = await _verify(client, case, {**proof, "code": wrong})
    assert refused.status_code == 400, refused.text
    assert refused.json() == {
        "detail": {"code": "code_invalid", "message": "That code is wrong or has expired."}
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
@pytest.mark.parametrize("link", [False, True])
async def test_proof_completes_once_after_password_and_commit(client, mail, invite_case, link):
    import app.db as db
    from app.models.family_key import FamilyKey

    case = invite_case
    proof = await _start(client, mail, case)
    if link:
        message = next(m["text"] for m in reversed(mail.sent) if m["to"] == case["email"])
        fields = parse_qs(
            urlsplit(
                next(line for line in message.splitlines() if "/accept-invite#" in line)
            ).fragment
        )
        proof.pop("code")
        # The mailed proof link opens into a PROOF handle; the body adds only the password.
        headers = await _handle(client, fields["token"][0])
        retired = await client.post(
            "/auth/invitations/verify",
            json={**proof, "proof_token": fields["token"][0]},
            headers=await _offer(client, case),
        )
        assert retired.status_code == 410 and retired.json() == RETIRED_BODY
    else:
        headers = await _offer(client, case)
    wrong = await _verify(client, case, {**proof, "password": PASSWORD + "!"}, headers)
    assert wrong.status_code == 400, wrong.text
    completed = await _verify(client, case, proof, headers)
    assert completed.status_code == 201, completed.text
    body = completed.json()
    assert body["kind"] == ("accepted" if case["kind"] == "join" else "graduated")
    assert body["access_token"] and body["refresh_token"]
    async with db.SessionLocal() as session:
        ch = await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        assert ch.consumed_at is not None and ch.payload is None
        user = await session.scalar(select(User).where(User.email == case["email"]))
        assert user.email_verified_at is not None
        if case["kind"] == "graduation":
            assert len(body["recovery_code"].split()) == 24
            key = await session.scalar(
                select(FamilyKey).where(FamilyKey.recovery_holder_user_id == user.id)
            )
            assert key.family_id != case["family_id"]
        else:
            assert "recovery_code" not in body
    replay = await _verify(client, case, proof, headers)
    assert replay.status_code == 400
    assert "recovery_code" not in replay.text


@pytest.mark.asyncio
async def test_lookup_has_no_account_hint(client, invite_case):
    response = await invite_preview(client, invite_case["token"])
    assert response.status_code == 200
    assert "has_account" not in response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
async def test_start_known_account_is_uniform_without_credential_effects(
    client, mail, invite_case, monkeypatch
):
    from sqlalchemy import event

    import app.api.auth as auth
    import app.db as db

    case = invite_case
    async with db.SessionLocal() as session:
        await _user(session)
        await session.commit()

    def forbidden(*a, **kw):
        pytest.fail("starter performed a credential or domain effect")

    for name in (
        "hash_password_async",
        "hash_password",
        "run_kdf",
        "_invitation_kdf",
        "prepare_move_out",
        "_issue_tokens",
        "apply_acceptance",
    ):
        monkeypatch.setattr(auth, name, forbidden)
    queries = []
    engine = db.SessionLocal.kw["bind"]

    def observe(_connection, _cursor, statement, _parameters, _context, _many):
        normalized = statement.lower()
        if "from users" in normalized and "users.email =" in normalized:
            queries.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", observe)
    try:
        await _start(client, mail, case)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", observe)
    assert queries == []


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
async def test_existing_account_anonymous_proof_requires_signin(client, mail, invite_case):
    import app.db as db

    async with db.SessionLocal() as session:
        user = await _user(session)
        user.totp_enabled = True
        await session.commit()
        user_id = user.id
    proof = await _start(client, mail, invite_case)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "sign_in_required"
    if invite_case["kind"] == "graduation":
        assert response.json()["detail"]["message"] == (
            "This email address already has an account, so it can't receive a handover. "
            "Ask the person who invited you to send the handover to a different email address."
        )
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user.password_hash == "existing hash" and user.email_verified_at is None
        assert user.totp_enabled is True
        assert (
            await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        ).consumed_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [False, True])
async def test_authenticated_accept_needs_fresh_current_inbox(client, mail, invite_case, verified):
    import app.db as db
    from app.api.auth import _issue_tokens
    from app.models.family import FamilyMember

    async with db.SessionLocal() as session:
        user = await _user(session)
        if verified:
            user.email_verified_at = dt.datetime.now(dt.UTC)
        await session.commit()
        headers = {"Authorization": "Bearer " + _issue_tokens(user).access_token}
        user_id = user.id
    offer = await _offer(client, invite_case)
    response = await client.post(
        "/capabilities/invite/accept", headers={**headers, **offer}, json={}
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == (
        "inbox_proof_required" if verified else "email_unverified"
    )
    assert response.json()["detail"]["message"] == (
        "Confirm your email to accept this invitation. Reload this page to get a code."
    )
    started = await client.post("/invitations/accept/start", headers={**headers, **offer}, json={})
    assert started.status_code == 202, started.text
    await mail.flush()
    proof = {
        "challenge_id": started.json()["challenge_id"],
        "code": mail.last_code("recipient@example.com"),
    }
    accepted = await client.post(
        "/capabilities/invite/accept", headers={**headers, **offer}, json=proof
    )
    assert accepted.status_code == 200, accepted.text
    async with db.SessionLocal() as session:
        assert (await session.get(User, user_id)).email_verified_at is not None
        assert (await session.get(FamilyMember, invite_case["member_id"])).user_id == user_id


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["start", "verify"])
async def test_invite_counter_closed_and_scoped(stage):
    from fastapi import HTTPException

    from app.services.ratelimit import invitation_attempt_limit
    from tests.test_cost_admission import ScriptClient

    store = ScriptClient()
    invite_id = uuid.uuid4()
    await invitation_attempt_limit(store, invite_id, stage=stage, email="recipient@example.com")
    assert store.calls[0][2] == (
        f"rl:invitation:{stage}:{invite_id}",
        3 if stage == "start" else 10,
        3600000 if stage == "start" else 1800000,
    )
    for store, code in [
        (None, 503),
        (ScriptClient(result=0), 429),
        (ScriptClient(result="bad"), 503),
        (ScriptClient(failure=ConnectionError("secret")), 503),
    ]:
        with pytest.raises(HTTPException) as refused:
            await invitation_attempt_limit(
                store, invite_id, stage=stage, email="recipient@example.com"
            )
        assert refused.value.status_code == code
        assert "secret" not in str(refused.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("header", [None, "9000000", "1"])
async def test_verify_actual_body_cap_before_parsing(client, header):
    async def chunks():
        for _ in range(9):
            yield b"x" * (1024 * 1024)

    response = await client.post(
        "/auth/invitations/verify",
        content=chunks(),
        headers={
            "content-type": "application/json",
            **({"content-length": header} if header else {}),
        },
    )
    assert response.status_code == 413, response.text
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.parametrize(
    "size,count,allowed", [(64, 1, True), (65, 1, False), (64, 12, True), (64, 13, False)]
)
def test_archive_decoded_bound_real_zip(monkeypatch, size, count, allowed):
    import io
    import zipfile

    from app.export.portable import validate_archive_sizes

    monkeypatch.setattr(get_settings(), "max_archive_mb", 64 / (1024 * 1024))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for i in range(count):
            archive.writestr(f"{i}.json", b" " * size)
    with zipfile.ZipFile(stream) as archive:
        if allowed:
            validate_archive_sizes(archive)
        else:
            with pytest.raises(ValueError, match="too large"):
                validate_archive_sizes(archive)


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
@pytest.mark.parametrize(
    "change", ["revoked", "expired", "email", "kind", "target-erasing", "inviter-demoted"]
)
async def test_unavailable_offer_is_uniform_and_creates_nothing(client, mail, invite_case, change):
    import app.db as db
    from app.models.family import FamilyMember, Membership

    proof = await _start(client, mail, invite_case)
    async with db.SessionLocal() as session:
        inv = await session.get(Invitation, invite_case["invite_id"])
        if change == "revoked":
            inv.status = InvitationStatus.revoked
        elif change == "expired":
            inv.expires_at = ev._now() - dt.timedelta(seconds=1)
        elif change == "email":
            inv.email = "changed@example.com"
        elif change == "kind":
            inv.kind = "graduation" if inv.kind == "join" else "join"
        elif change == "target-erasing":
            (
                await session.get(FamilyMember, invite_case["member_id"])
            ).erasure_requested_at = ev._now()
        else:
            membership = await session.scalar(
                select(Membership).where(
                    Membership.family_id == inv.family_id,
                    Membership.user_id == inv.invited_by_user_id,
                )
            )
            membership.role = Role.viewer
        await session.commit()
    refused = await _verify(client, invite_case, proof)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == {
        "code": "invitation_unavailable",
        "message": "This invitation is no longer available. Ask the person who invited you for a new link.",
    }
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User).where(User.email == invite_case["email"])) is None


@pytest.mark.asyncio
async def test_five_http_misses_persist_and_resend_supersedes(
    client, mail, invite_case, monkeypatch
):
    import app.api.auth as auth
    import app.db as db

    proof = await _start(client, mail, invite_case)

    def no_kdf(*a, **kw):
        pytest.fail("wrong proof reached KDF")

    monkeypatch.setattr(auth, "_invitation_kdf", no_kdf)
    wrong = "000000" if proof["code"] != "000000" else "111111"
    for _ in range(5):
        response = await _verify(client, invite_case, {**proof, "code": wrong})
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "code_invalid"
    async with db.SessionLocal() as session:
        ch = await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        assert ch.attempts == 5 and not ev.is_live(ch)
    fresh = await _start(client, mail, invite_case)
    assert fresh["challenge_id"] != proof["challenge_id"]
    refused = await _verify(client, invite_case, proof)
    assert refused.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("flow", ["join", "graduation", "existing"])
async def test_mail_budget_denied_resend_preserves_delivered_code(client, mail, invite_case, flow):
    import app.db as db

    case = invite_case
    if flow == "graduation":
        async with db.SessionLocal() as session:
            invitation = await session.get(Invitation, case["invite_id"])
            invitation.kind = "graduation"
            invitation.moveout_connect = False
            await session.commit()
        path, body, headers = "/auth/register-and-graduate", case["body"], {}
        headers = await _offer(client, case)
    elif flow == "existing":
        from app.api.auth import _issue_tokens

        async with db.SessionLocal() as session:
            user = await _user(session)
            await session.commit()
            headers = {"Authorization": "Bearer " + _issue_tokens(user).access_token}
        headers = {**headers, **await _offer(client, case)}
        path, body = "/invitations/accept/start", {}
    else:
        path, body, headers = case["path"], case["body"], await _offer(client, case)
    # The fixture sent the advisory invite; proofs have their own recipient-requested pool
    # (3/h for this family). One proof was spent elsewhere, so a proof + one resend
    # fill it.
    from app.services.email_budgets import MailIntent, reserve_email

    await reserve_email(
        MailIntent(
            "invitation", case["email"], "spent", None, case["family_id"], recipient_requested=True
        )
    )
    first = await client.post(path, json=body, headers=headers)
    assert first.status_code == 202, first.text
    await mail.flush()
    newest = await client.post(path, json=body, headers=headers)
    assert newest.status_code == 202, newest.text
    await mail.flush()
    code = mail.last_code(case["email"])
    assert len(mail.to(case["email"])) == 3
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(newest.json()["challenge_id"]))
        before = (challenge.code_hmac, challenge.link_hash, challenge.payload, challenge.expires_at)
    denied = await client.post(path, json=body, headers=headers)
    assert denied.status_code == 202, denied.text
    assert denied.json() == newest.json()  # The code form can still submit the delivered proof.
    assert "no-store" in denied.headers["cache-control"]
    await mail.flush()
    assert len(mail.to(case["email"])) == 3
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(newest.json()["challenge_id"]))
        assert ev.is_live(challenge) and challenge.attempts == 0
        assert (
            challenge.code_hmac,
            challenge.link_hash,
            challenge.payload,
            challenge.expires_at,
        ) == before
    if flow == "existing":
        proof = {"challenge_id": denied.json()["challenge_id"], "code": code}
        completed = await client.post("/capabilities/invite/accept", json=proof, headers=headers)
        assert completed.status_code == 200, completed.text
    else:
        proof = {
            "challenge_id": denied.json()["challenge_id"],
            "password": PASSWORD,
            "code": code,
        }
        completed = await _verify(client, case, proof, headers)
        assert completed.status_code == 201, completed.text


def _refuse_mail(monkeypatch):
    """From here on the relay refuses every message."""
    from app.services.email import EmailSender

    class _Refusing(EmailSender):
        async def send(self, *, to, subject, text):
            raise OSError("relay refused")

    monkeypatch.setattr("app.services.email.get_email_sender", _Refusing)


@pytest.mark.asyncio
async def test_code_survives_a_new_code_that_was_not_sent(client, mail, invite_case, monkeypatch):
    """Asking again never locks the invitee out, even when they choose another password."""
    proof = await _start(client, mail, invite_case)
    _refuse_mail(monkeypatch)
    password = "a different long passphrase"
    again = await client.post(
        invite_case["path"],
        json={**invite_case["body"], "password": password},
        headers=await _offer(client, invite_case),
    )
    assert again.status_code == 202, again.text
    await mail.flush()
    retry = {**proof, "challenge_id": again.json()["challenge_id"]}
    # The code proves the inbox only: the newest start's password still decides.
    refused = await _verify(client, invite_case, retry)
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "password_mismatch"
    done = await _verify(client, invite_case, {**retry, "password": password})
    assert done.status_code == 201, done.text


@pytest.mark.asyncio
async def test_code_stops_working_once_the_new_one_is_sent(client, mail, invite_case):
    first = await _start(client, mail, invite_case)
    second = await _start(client, mail, invite_case)
    assert second["challenge_id"] == first["challenge_id"]
    if first["code"] != second["code"]:
        refused = await _verify(client, invite_case, first)
        assert refused.status_code == 400
        assert refused.json()["detail"]["code"] == "code_invalid"
    done = await _verify(client, invite_case, second)
    assert done.status_code == 201, done.text


async def _resend_invitation(client, case):
    return await client.post(
        f"/units/{case['family_id']}/invitations/{case['invite_id']}/resend",
        headers=case["headers"],
    )


@pytest.mark.asyncio
async def test_open_proof_finishes_after_an_invitation_resend_that_was_not_sent(
    client, mail, invite_case, monkeypatch
):
    proof = await _start(client, mail, invite_case)
    _refuse_mail(monkeypatch)
    resent = await _resend_invitation(client, invite_case)
    assert resent.status_code == 200, resent.text
    assert resent.json()["email_delivery"] == "failed"
    done = await _verify(client, invite_case, proof)
    assert done.status_code == 201, done.text


@pytest.mark.asyncio
async def test_proof_from_the_kept_link_outlives_further_unsent_resends(
    client, mail, invite_case, monkeypatch
):
    """The proof stands on the link the invitee opened, not on one nobody was sent."""
    from app.services import email as mailer

    working = mailer.get_email_sender
    with monkeypatch.context() as patch:
        _refuse_mail(patch)
        await _resend_invitation(client, invite_case)
    assert mailer.get_email_sender is working
    proof = await _start(client, mail, invite_case)  # with the first, mailed link
    _refuse_mail(monkeypatch)
    resent = await _resend_invitation(client, invite_case)
    assert resent.json()["email_delivery"] == "failed"
    done = await _verify(client, invite_case, proof)
    assert done.status_code == 201, done.text


@pytest.mark.asyncio
async def test_cancelling_after_resends_stops_every_link_and_code(
    client, mail, invite_case, monkeypatch
):
    proof = await _start(client, mail, invite_case)
    _refuse_mail(monkeypatch)
    tokens = [invite_case["token"]]
    for _ in range(2):
        tokens.append((await _resend_invitation(client, invite_case)).json()["token"])
    cancelled = await client.delete(
        f"/units/{invite_case['family_id']}/invitations/{invite_case['invite_id']}",
        headers=invite_case["headers"],
    )
    assert cancelled.status_code == 204, cancelled.text
    for token in tokens:
        assert (await invite_preview(client, token)).status_code == 404
    refused = await _verify(client, invite_case, proof)
    assert refused.status_code == 400, refused.text


@pytest.mark.asyncio
async def test_other_accounts_invitations_cannot_block_the_invite_proof_code(
    client, mail, invite_case, monkeypatch
):
    """Ten invitations from another account to the same address fill that address's
    invitation pool for the day; the real invitation's proof code is still mailed."""
    from app.services import email_budgets as budgets
    from app.services.email_budgets import MailIntent, reserve_email

    day = 86400 * 20002
    clock = [day + 1]
    monkeypatch.setattr(budgets.time, "time", lambda: clock[0])
    attacker_user, attacker_family = uuid.uuid4(), uuid.uuid4()
    for n in range(10):
        clock[0] = day + (n // 3) * 3600 + n % 3 * 61 + 1
        await reserve_email(
            MailIntent(
                "invitation",
                invite_case["email"],
                str(uuid.uuid4()),
                attacker_user,
                attacker_family,
            )
        )
    clock[0] = day + 4 * 3600 + 1
    sent_before = len(mail.to(invite_case["email"]))
    proof = await _start(client, mail, invite_case)
    assert len(mail.to(invite_case["email"])) == sent_before + 1
    assert proof["code"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,stage",
    [("direct", stage) for stage in ("network", "global", "start", "verify")]
    + [("unverified_proxy", stage) for stage in ("global", "start", "verify")],
)
async def test_admission_stops_at_its_actual_stage(
    client, mail, invite_case, mode, stage, monkeypatch
):
    import app.api.auth as auth
    from app.services import ratelimit
    from app.services.cost_admission import admit_anonymous

    # Keep the actual global store boundary while the per-purpose ledger is in memory.
    monkeypatch.setattr(ratelimit, "_admit_global", admit_anonymous)
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    store = invite_case["store"]
    # Opened before admission is refused: the stage under test is the ROUTE's own admission.
    offer = await _offer(client, invite_case)
    if stage == "verify":
        proof = await _start(client, mail, invite_case)
    original = store.eval

    async def admission(script, number, *args):
        if (
            stage == "global" and args[0] == "rl:anonymous:global:v1"
        ) or f"invitation:{'ip' if stage == 'network' else stage}:" in args[0]:
            return 0
        return await original(script, number, *args)

    store.eval = admission

    def forbidden(*a, **kw):
        pytest.fail("admission reached downstream work")

    monkeypatch.setattr(auth, "_invitation_kdf", forbidden)
    monkeypatch.setattr(ip, "issue_invite_challenge", forbidden)
    if stage in ("network", "global"):
        monkeypatch.setattr(auth, "get_valid_invitation_by_hash", forbidden)
    response = await client.post(
        "/auth/invitations/verify" if stage == "verify" else invite_case["path"],
        json=proof if stage == "verify" else invite_case["body"],
        headers=offer,
    )
    assert response.status_code == (503 if stage == "global" else 429), response.text
    assert "Retry-After" in response.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "caddy", "unverified_proxy"])
@pytest.mark.parametrize(
    "path",
    [
        "/capabilities/invite/preview",
        "/auth/register-and-accept",
        "/auth/register-and-graduate",
        "/auth/invitations/verify",
    ],
)
async def test_anonymous_invitation_network_charge_precedes_global_once(
    client, monkeypatch, mode, path, memory_auth_policy
):
    from app.deps import get_redis
    from app.main import app
    from app.services import ratelimit
    from app.services.cost_admission import admit_anonymous
    from app.services.proxy_peers import ProxyPeerSet
    from tests.test_cost_admission import ScriptClient

    monkeypatch.setattr(ratelimit, "_admit_global", admit_anonymous)

    class RecordingRedis(ScriptClient):
        # Record fixed-window charges too, so a second legacy network limit cannot hide.
        async def incr(self, key):
            self.calls.append(("incr", 0, (key,)))
            return 1

        async def expire(self, *args, **kwargs):
            return True

    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)
    store = RecordingRedis()
    app.dependency_overrides[get_redis] = lambda: store
    # A malformed handle: the route's admission runs, then the handle names nothing.
    headers = {"X-Forwarded-For": "203.0.113.7", HANDLE: "invalid"}
    if path == "/capabilities/invite/preview":
        response = await client.post(path, json={}, headers=headers)
        assert response.status_code == 404, response.text
        assert response.json() == UNAVAILABLE
    else:
        body = {
            "password": PASSWORD,
            "display_name": "Recipient",
            "country": "GB",
            "acceptance": valid_acceptance(),
        }
        if path.endswith("/verify"):
            body = {
                "challenge_id": str(uuid.uuid4()),
                "password": PASSWORD,
                "code": "123456",
            }
        response = await client.post(path, json=body, headers=headers)
        assert response.status_code == (400 if path.endswith("/verify") else 202), response.text
    keys = [args[0] for _, _, args in store.calls]
    if mode == "unverified_proxy":
        assert keys == ["rl:anonymous:global:v1"]
    else:
        assert len(keys) == 2
        assert keys[0].startswith("rl:invitation:ip:v1:")
        assert keys[1] == "rl:anonymous:global:v1"
        assert store.calls[0][2][1:] == (60, 60000)
    assert all("203.0.113.7" not in key and "127.0.0.1" not in key for key in keys)
    purposes = {
        "/capabilities/invite/preview": "invitation_lookup",
        "/auth/register-and-accept": "register_accept",
        "/auth/register-and-graduate": "register_graduate",
        "/auth/invitations/verify": "invitation_verify",
    }
    if mode == "unverified_proxy":
        assert not memory_auth_policy.counters
    else:
        purpose = purposes[path]
        identity = ratelimit.ClientIdentity(
            "203.0.113.7" if mode == "caddy" else "127.0.0.1", mode, True
        )
        key = f"auth:v1:network:{purpose}:{ratelimit.network_bucket(identity)}"
        _, seconds = ratelimit.AUTH_POLICIES[purpose].network
        assert memory_auth_policy.counters[key] == (1, seconds * 1000)


@pytest.mark.asyncio
async def test_graduation_slot_saturation_releases_and_store_loss_is_closed(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.services.invitation_proof import invitation_graduation_slot

    engine = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    async with (
        invitation_graduation_slot(engine, uuid.uuid4()),
        invitation_graduation_slot(engine, uuid.uuid4()),
    ):
        with pytest.raises(HTTPException) as refused:
            async with invitation_graduation_slot(engine, uuid.uuid4()):
                pytest.fail("saturated slot admitted")
        assert refused.value.status_code == 503 and refused.value.detail["code"] == "resource_busy"
    async with invitation_graduation_slot(engine, uuid.uuid4()):
        pass

    class LostEngine:
        dialect = SimpleNamespace(name="postgresql")

        async def connect(self):
            raise ConnectionError("secret")

    with pytest.raises(HTTPException) as refused:
        async with invitation_graduation_slot(LostEngine(), uuid.uuid4()):
            pytest.fail("store loss admitted")
    assert refused.value.detail["code"] == "security_store_unavailable"
    assert refused.value.headers == {"Retry-After": "5"}


@pytest.mark.asyncio
async def test_current_policy_revalidated_after_proof_before_registration(
    client, mail, invite_case, monkeypatch
):
    from fastapi import HTTPException

    import app.api.auth as auth
    import app.db as db

    proof = await _start(client, mail, invite_case)

    def changed(acceptance):
        raise HTTPException(409, "Accept the current policy before continuing.")

    monkeypatch.setattr(auth, "validate_account_acceptance", changed)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 409, response.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User).where(User.email == invite_case["email"])) is None
        assert (
            await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        ).consumed_at is None


@pytest.mark.pg
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["join", "graduation", "existing"])
async def test_pg_invitation_admission(pg_race, pg_client, mail, monkeypatch, kind):
    """Strict route evidence uses real scratch stores, including both family leases."""
    import ipaddress
    import os

    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_flow import _register

    # pg_race validates the explicitly supplied disposable DSN and migrated heads first.
    assert os.environ.get("DM_TEST_DATABASE_URL")
    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    engine = create_async_engine(os.environ["DM_TEST_DATABASE_URL"], pool_size=4, max_overflow=0)
    redis = Redis.from_url(redis_url)
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(ip, "invitation_engine", lambda session: engine)
    suffix = uuid.uuid4().hex
    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.UUID(suffix).int)), 12345)
    try:
        owner = await _register(pg_client, f"pg-owner-{suffix}@example.com")
        headers = {"Authorization": "Bearer " + owner["access_token"]}
        family = (await pg_client.get("/me", headers=headers)).json()["units"][0]["id"]
        member = (
            await pg_client.post(
                f"/families/{family}/members", headers=headers, json={"display_name": "Recipient"}
            )
        ).json()["id"]
        email = f"pg-recipient-{suffix}@example.com"
        url = (
            f"/units/{family}/invitations"
            if kind != "graduation"
            else f"/families/{family}/members/{member}/graduation-invite"
        )
        body = (
            {"email": email, "member_id": member}
            if kind != "graduation"
            else {"email": email, "create_connection": False}
        )
        invite = await pg_client.post(url, headers=headers, json=body)
        assert invite.status_code == 201, invite.text
        token = invite.json()["token"]
        offer = await _handle(pg_client, token)
        lookup = await pg_client.post("/capabilities/invite/preview", json={}, headers=offer)
        assert lookup.status_code == 200, lookup.text
        assert "has_account" not in lookup.json()
        if kind == "existing":
            import app.db as db
            from app.api.auth import _issue_tokens
            from app.models.family import FamilyMember

            # An existing login with no family yet: registering would create one, and one
            # account belongs to one family, so a registered account is (rightly) refused.
            async with db.SessionLocal() as session:
                existing = User(
                    id=uuid.uuid4(),
                    email=email,
                    password_hash="existing hash",
                    display_name="Recipient",
                    token_version=2,
                )
                session.add(existing)
                await session.commit()
                recipient_headers = {
                    "Authorization": "Bearer " + _issue_tokens(existing).access_token
                }
            refused = await pg_client.post(
                "/capabilities/invite/accept", headers={**recipient_headers, **offer}, json={}
            )
            assert refused.status_code == 409, refused.text
            started = await pg_client.post(
                "/invitations/accept/start", headers={**recipient_headers, **offer}, json={}
            )
            assert started.status_code == 202, started.text
            await mail.flush()
            accepted = await pg_client.post(
                "/capabilities/invite/accept",
                headers={**recipient_headers, **offer},
                json={
                    "challenge_id": started.json()["challenge_id"],
                    "code": mail.last_code(email),
                },
            )
            assert accepted.status_code == 200, accepted.text
            async with pg_race.observer() as session:
                user = await session.scalar(select(User).where(User.email == email))
                assert user.email_verified_at is not None
                assert (await session.get(FamilyMember, uuid.UUID(member))).user_id == user.id
            return
        path = "/auth/register-and-accept" if kind == "join" else "/auth/register-and-graduate"
        case = {
            "email": email,
            "token": token,
            "handle": offer,
            "path": path,
            "body": {
                "password": PASSWORD,
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        }
        proof = await _start(pg_client, mail, case)
        verified = await _verify(pg_client, case, proof)
        assert verified.status_code == 201, verified.text
        assert verified.json()["kind"] == ("accepted" if kind == "join" else "graduated")
    finally:
        transport.client = peer
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous
        await redis.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_quota_refusal_rolls_back_without_ending_session(client, mail, invite_case):
    import app.db as db
    from app.models.family import Family, FamilyMember

    proof = await _start(client, mail, invite_case)
    async with db.SessionLocal() as session:
        (await session.get(Family, invite_case["family_id"])).user_seats = 1
        await session.commit()
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 409, response.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User).where(User.email == invite_case["email"])) is None
        assert (await session.get(FamilyMember, invite_case["member_id"])).user_id is None
        assert (
            await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        ).consumed_at is None


@pytest.mark.asyncio
async def test_transport_size_refuses_before_any_json_or_photo_read(monkeypatch):
    import io
    import zipfile

    from app.export.portable import prepare_portable_import
    from app.services.malware import get_scanner

    monkeypatch.setattr(get_settings(), "max_archive_mb", 64 / (1024 * 1024))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("data/food_entries.json", b" " * 65)

    def forbidden(*a, **kw):
        pytest.fail("oversized transport was read")

    monkeypatch.setattr(zipfile.ZipFile, "read", forbidden)
    with pytest.raises(ValueError, match="too large"):
        await prepare_portable_import(stream, get_scanner(), family_id=uuid.UUID(int=26))


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["graduation"], indirect=True)
async def test_success_records_actual_size_and_admission_decisions(
    client, mail, invite_case, monkeypatch
):
    from app.services import ratelimit
    from app.services.cost_admission import admit_anonymous
    from scripts.route_policy import OperationKey

    monkeypatch.setattr(ratelimit, "_admit_global", admit_anonymous)
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    node = "invitation-functional-observation"
    token = regression_node.set(node)
    try:
        proof = await _start(client, mail, invite_case)
        response = await _verify(client, invite_case, proof)
        assert response.status_code == 201, response.text
    finally:
        regression_node.reset(token)
    operation = OperationKey("POST", "/auth/invitations/verify")
    expected = {
        "body-limit",
        "decoded-limit",
        "invitation.network",
        "anonymous.global",
        "invitation.verify",
        "kdf.process",
        "invitation.graduation.process",
    }
    assert {("api", control, operation) for control in expected} <= evidence.observations[node]
    assert not evidence.violations


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["graduation"], indirect=True)
async def test_lost_graduation_lease_before_finish_leaves_no_durable_result(
    client, mail, invite_case, monkeypatch
):
    from fastapi import HTTPException

    import app.db as db
    from app.models.family import Family, FamilyMember

    proof = await _start(client, mail, invite_case)

    async def unavailable():
        raise HTTPException(
            503, {"code": "security_store_unavailable", "message": "Temporary failure."}
        )

    monkeypatch.setattr(ip, "check_graduation_lease", unavailable, raising=False)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 503, response.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(User).where(User.email == invite_case["email"])) is None
        assert len(list(await session.scalars(select(Family)))) == 1
        assert (await session.get(FamilyMember, invite_case["member_id"])).user_id is None
        assert (
            await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        ).consumed_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["graduation"], indirect=True)
async def test_graduation_commit_lease_failure_rolls_back_claim_grant_revocation(
    client, mail, invite_case, monkeypatch
):
    from fastapi import HTTPException

    import app.db as db
    from app.models.claim_grant import ClaimGrant
    from app.services import claim_grants
    from tests.claim_helpers import authorize_claim

    owner = invite_case["headers"]["Authorization"].removeprefix("Bearer ")
    grant = await authorize_claim(
        client,
        mail,
        owner,
        str(invite_case["family_id"]),
        str(invite_case["member_id"]),
        adult_year=1990,
    )
    proof = await _start(client, mail, invite_case)
    checks, revocations = 0, []
    revoke = claim_grants.revoke_person_claim_grants

    async def observe_revocation(session, **kwargs):
        await revoke(session, **kwargs)
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert row.revoked_at is not None
        revocations.append(kwargs["family_id"])

    async def lose_lease_before_commit():
        nonlocal checks
        checks += 1
        if checks == 2:
            raise HTTPException(
                503, {"code": "security_store_unavailable", "message": "Temporary failure."}
            )

    monkeypatch.setattr(claim_grants, "revoke_person_claim_grants", observe_revocation)
    monkeypatch.setattr(ip, "check_graduation_lease", lose_lease_before_commit)
    refused = await _verify(client, invite_case, proof)
    assert refused.status_code == 503, refused.text
    assert revocations == [invite_case["family_id"]]
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert row.revoked_at is None and row.consumed_at is None
        assert (
            await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        ).consumed_at is None
        assert await session.scalar(select(User).where(User.email == invite_case["email"])) is None

    completed = await _verify(client, invite_case, proof)
    assert completed.status_code == 201, completed.text
    assert revocations == [invite_case["family_id"]] * 2
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert row.revoked_at is not None and row.consumed_at is None
    replayed = await client.post(
        f"/families/{invite_case['family_id']}/members/{invite_case['member_id']}/claim-self",
        headers=invite_case["headers"],
        json={"grant_token": grant["token"]},
    )
    assert replayed.status_code == 409, replayed.text
    assert replayed.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["graduation"], indirect=True)
@pytest.mark.parametrize("failure", ["check", "release"])
async def test_graduation_lease_cleanup_cannot_replace_committed_success(
    client, mail, invite_case, monkeypatch, caplog, failure
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import app.api.auth as auth
    import app.db as db
    from app.models.family import Family, FamilyMember
    from app.models.family_key import FamilyKey

    proof = await _start(client, mail, invite_case)
    transaction = SimpleNamespace(is_active=True, rollback=AsyncMock())
    connection = SimpleNamespace(
        invalidated=False,
        begin=AsyncMock(return_value=transaction),
        scalar=AsyncMock(return_value=True),
        execute=AsyncMock(),
        close=AsyncMock(),
    )
    engine = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"),
        connect=AsyncMock(return_value=connection),
    )
    # Inject only the lease store; the real context manager and SQLite completion run.
    slot = ip.invitation_graduation_slot
    monkeypatch.setattr(ip, "invitation_graduation_slot", lambda _, family: slot(engine, family))
    finish = auth._finish_proved_invitation

    async def finish_then_lose_lease(*args, **kwargs):
        result = await finish(*args, **kwargs)
        if failure == "check":
            connection.invalidated = True
        return result

    monkeypatch.setattr(auth, "_finish_proved_invitation", finish_then_lose_lease)
    if failure == "release":
        monkeypatch.setattr(
            ip, "_release_lease", AsyncMock(side_effect=ConnectionError("private lease details"))
        )
    completed = await _verify(client, invite_case, proof)
    assert completed.status_code == 201, completed.text
    body = completed.json()
    assert body["kind"] == "graduated"
    assert body["access_token"] and body["refresh_token"]
    assert len(body["recovery_code"].split()) == 24
    async with db.SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == invite_case["email"]))
        assert len(list(await session.scalars(select(Family)))) == 2
        key = await session.scalar(
            select(FamilyKey).where(FamilyKey.recovery_holder_user_id == user.id)
        )
        assert key is not None and key.family_id != invite_case["family_id"]
        assert (
            await session.scalar(
                select(FamilyMember).where(
                    FamilyMember.family_id == key.family_id, FamilyMember.user_id == user.id
                )
            )
            is not None
        )
        challenge = await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))
        assert challenge.consumed_at is not None and challenge.payload is None
    replay = await _verify(client, invite_case, proof)
    assert replay.status_code == 400, replay.text
    assert replay.json()["detail"]["code"] == "invitation_unavailable"
    assert "recovery_code" not in replay.text
    assert "private lease details" not in caplog.text
    if failure == "release":
        assert "ConnectionError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["email", "token_version"])
async def test_authenticated_old_proof_refuses_changed_current_identity(
    client, mail, invite_case, change
):
    import app.db as db
    from app.api.auth import _issue_tokens
    from app.models.family import FamilyMember

    async with db.SessionLocal() as session:
        user = await _user(session)
        await session.commit()
        user_id = user.id
        headers = {"Authorization": "Bearer " + _issue_tokens(user).access_token}
    offer = await _offer(client, invite_case)
    started = await client.post("/invitations/accept/start", headers={**headers, **offer}, json={})
    assert started.status_code == 202
    await mail.flush()
    proof = {
        "challenge_id": started.json()["challenge_id"],
        "code": mail.last_code(invite_case["email"]),
    }
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        if change == "email":
            user.email = "current@example.com"
        else:
            user.token_version += 1
        await session.commit()
        headers = {"Authorization": "Bearer " + _issue_tokens(user).access_token}
    refused = await client.post(
        "/capabilities/invite/accept", headers={**headers, **offer}, json=proof
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "code_invalid"
    async with db.SessionLocal() as session:
        assert (await session.get(User, user_id)).email_verified_at is None
        assert (await session.get(FamilyMember, invite_case["member_id"])).user_id is None
        assert (await session.get(EmailChallenge, uuid.UUID(proof["challenge_id"]))).attempts == 1


def test_verification_schema_has_no_retired_raw_fields():
    """The raw body offer and link proof are gone from the contract (the route
    refuses their presence with 410); an emailed code still needs its challenge."""
    from pydantic import ValidationError

    from app.schemas import InvitationVerifyRequest

    assert not {"invite_token", "proof_token"} & set(InvitationVerifyRequest.model_fields)
    with pytest.raises(ValidationError, match="challenge_id is required"):
        InvitationVerifyRequest.model_validate({"password": PASSWORD, "code": "123456"})


@pytest.mark.asyncio
@pytest.mark.parametrize("link", [False, True])
async def test_invitation_password_mismatch_copy_requires_valid_inbox_proof(db_session, link):
    from fastapi import HTTPException

    from app.api.auth import InviteProofInput, _check_registration_proof

    invitation, issued = await _issued(db_session)
    from app.services.share_link import hash_token

    # A link proof reaches this check only as an opened proof handle's stored hash.
    proof = {"proof_hash": hash_token(issued.link_token)} if link else {"code": issued.code}
    req = InviteProofInput(issued.challenge.id, **proof)
    with pytest.raises(HTTPException) as refusal:
        await _check_registration_proof(db_session, invitation, req, PASSWORD + " wrong")
    assert refusal.value.status_code == 400
    assert refusal.value.detail == {
        "code": "password_mismatch",
        "message": "That password doesn't match this invitation. Check it, or start again to get a new code.",
    }
    assert issued.challenge.attempts == 1
    assert issued.challenge.consumed_at is None
    bad = {"proof_hash": hash_token("wrong-link")} if link else {"code": "wrong-code"}
    req = InviteProofInput(issued.challenge.id, **bad)
    with pytest.raises(HTTPException) as refusal:
        await _check_registration_proof(db_session, invitation, req, PASSWORD + " wrong")
    assert refusal.value.detail == ev.CODE_INVALID
    assert issued.challenge.attempts == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["graduation"], indirect=True)
@pytest.mark.parametrize("error_kind", ["value", "bounded"])
async def test_graduation_archive_cap_uses_bounded_invitation_copy(
    client, mail, invite_case, monkeypatch, error_kind
):
    from contextlib import asynccontextmanager

    import app.api.auth as auth_api
    import app.db as db
    from app.models.family import Family

    proof = await _start(client, mail, invite_case)
    async with db.SessionLocal() as session:
        families_before = set(await session.scalars(select(Family.id)))

    @asynccontextmanager
    async def too_large(*args, **kwargs):
        if error_kind == "bounded":
            from app.services.moveout import MoveOutError

            raise MoveOutError(413, {"code": "payload_too_large", "message": "Archive too large."})
        raise ValueError("archive is too large when decompressed")
        yield  # pragma: no cover -- context manager never produces a prepared archive

    monkeypatch.setattr(auth_api, "prepare_move_out", too_large)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 413, response.text
    assert response.json()["detail"] == {
        "code": "invitation_record_too_large",
        "message": "This record is too large to hand over in one step. Ask the person who invited you for help.",
    }
    async with db.SessionLocal() as session:
        assert set(await session.scalars(select(Family.id))) == families_before
        assert await session.scalar(select(User).where(User.email == invite_case["email"])) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage,limit,seconds", [("start", 3, 3600), ("start", 10, 86400), ("verify", 10, 3600)]
)
async def test_email_budget_shared_across_invitations_kinds_and_families(stage, limit, seconds):
    from fastapi import HTTPException

    from app.services.ratelimit import invitation_attempt_limit

    class BudgetRedis:
        def __init__(self):
            self.counts = {}
            self.now = 0

        async def eval(self, _script, _number, key, ceiling, ttl):
            count, expiry = self.counts.get(key, (0, self.now + ttl))
            if self.now >= expiry:
                count, expiry = 0, self.now + ttl
            if count >= ceiling:
                return 0
            self.counts[key] = count + 1, expiry
            return 1

    store = BudgetRedis()
    variants = [
        "RÉCIPIENTSTRASSE@EXAMPLE.COM",
        "re\u0301cipientstraße@example.com",
        "récipientstrasse@example.com",
    ]
    for n in range(limit):
        if seconds == 86400:
            store.now = (n // 3) * 3600001
        await invitation_attempt_limit(store, uuid.uuid4(), stage=stage, email=variants[n % 3])
    with pytest.raises(HTTPException) as refused:
        await invitation_attempt_limit(store, uuid.uuid4(), stage=stage, email=variants[0])
    assert refused.value.status_code == 429
    assert refused.value.detail["code"] == "invitation_limit"
    assert int(refused.value.headers["Retry-After"]) == seconds
    await invitation_attempt_limit(store, uuid.uuid4(), stage=stage, email="different@example.com")
    assert all("@" not in key and "récipient" not in key for key in store.counts)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address,twin",
    [
        ("straße@example.com", "strasse@example.com"),
        ("alice@faß.example", "alice@fass.example"),
        ("ος@example.com", "οσ@example.com"),
        ("oﬃce@example.com", "office@example.com"),
        ("K@example.com", "k@example.com"),
    ],
)
async def test_invite_proof_keeps_exact_recipient_and_rejects_changed_offer(
    db_session, mail, address, twin
):
    invitation, issued = await _issued(db_session, _invitation(email=address))
    await db_session.commit()
    ip.spawn_invite_proof_mail(
        issued,
        inviter_user_id=invitation.invited_by_user_id,
        family_id=invitation.family_id,
    )
    await mail.flush()
    assert [message["to"] for message in mail.sent] == [address]
    assert issued.challenge.email == address
    assert _check(issued, invitation)
    invitation.email = twin
    assert not _check(issued, invitation)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address,twin",
    [
        ("straße@example.com", "strasse@example.com"),
        ("alice@faß.example", "alice@fass.example"),
        ("ος@example.com", "οσ@example.com"),
        ("oﬃce@example.com", "office@example.com"),
    ],
)
async def test_existing_account_casefold_twin_cannot_issue_or_use_proof(db_session, address, twin):
    user = await _user(db_session)
    user.email = address
    invitation = _invitation(email=address)
    issued = await ip.issue_invite_challenge(
        db_session, invitation, password=None, registration=None, user=user
    )
    assert _check(issued, invitation, password=None, user=user)
    user.email = twin
    assert not _check(issued, invitation, password=None, user=user)
    with pytest.raises(ValueError, match="current email must match"):
        await ip.issue_invite_challenge(
            db_session, invitation, password=None, registration=None, user=user
        )


@pytest.mark.asyncio
async def test_existing_account_identity_matches_schema_normalization(db_session):
    from pydantic import TypeAdapter

    from app.schemas import NormalizedEmail

    user = await _user(db_session)
    # Kelvin is canonically K under NFC; unlike ß/ss or ς/σ it is the same schema identity.
    user.email = TypeAdapter(NormalizedEmail).validate_python("RÉCIPIENTK@example.com")
    invitation = _invitation(email="RE\u0301CIPIENTK@example.com")
    issued = await ip.issue_invite_challenge(
        db_session, invitation, password=None, registration=None, user=user
    )
    assert _check(issued, invitation, password=None, user=user)


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["invite", "signup"])
async def test_registration_refuses_unrelated_challenge_without_writing(db_session, purpose):
    from fastapi import HTTPException

    from app.api.auth import InviteProofInput, _check_registration_proof

    invitation = _invitation()
    if purpose == "invite":
        _, issued = await _issued(db_session)
    else:
        issued = await ev.issue_challenge(
            db_session,
            purpose=ev.ChallengePurpose.signup,
            email=invitation.email,
            payload={"signup": "untouched"},
        )
    await db_session.commit()
    ch = issued.challenge
    await db_session.refresh(ch)
    original = (ch.payload.copy(), ch.expires_at, ch.attempts, ch.consumed_at)
    req = InviteProofInput(ch.id, code=issued.code)
    with pytest.raises(HTTPException) as refused:
        await _check_registration_proof(db_session, invitation, req, PASSWORD)
    assert refused.value.detail == ev.CODE_INVALID
    await db_session.refresh(ch)
    assert (ch.payload, ch.expires_at, ch.attempts, ch.consumed_at) == original


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["invite", "signup"])
async def test_authenticated_accept_refuses_unrelated_challenge_without_writing(
    client, invite_case, purpose
):
    import app.db as db
    from app.api.auth import _issue_tokens
    from app.models.family import FamilyMember, Membership

    async with db.SessionLocal() as session:
        user = await _user(session)
        user_id = user.id
        headers = {"Authorization": "Bearer " + _issue_tokens(user).access_token}
        if purpose == "invite":
            _, issued = await _issued(session)
        else:
            # Even a matching invite_id cannot turn a signup into invitation proof.
            issued = await ev.issue_challenge(
                session,
                purpose=ev.ChallengePurpose.signup,
                email=invite_case["email"],
                payload={"invite_id": str(invite_case["invite_id"])},
            )
        await session.commit()
        ch = issued.challenge
        await session.refresh(ch)
        original = (ch.payload.copy(), ch.expires_at, ch.attempts, ch.consumed_at)
        challenge_id = ch.id
    wrong = "000000" if issued.code != "000000" else "111111"
    refused = await client.post(
        "/capabilities/invite/accept",
        headers={**headers, **await _offer(client, invite_case)},
        json={"challenge_id": str(challenge_id), "code": wrong},
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == ev.CODE_INVALID
    async with db.SessionLocal() as session:
        ch = await session.get(EmailChallenge, challenge_id)
        assert (ch.payload, ch.expires_at, ch.attempts, ch.consumed_at) == original
        assert (await session.get(FamilyMember, invite_case["member_id"])).user_id is None
        assert (
            await session.get(Invitation, invite_case["invite_id"])
        ).status == InvitationStatus.pending
        assert await session.scalar(select(Membership).where(Membership.user_id == user_id)) is None
        assert (await session.get(User, user_id)).email_verified_at is None


@pytest.mark.asyncio
async def test_join_starter_requires_name_before_minting_proof(client, invite_case):
    from sqlalchemy import func

    import app.db as db

    async with db.SessionLocal() as session:
        (await session.get(Invitation, invite_case["invite_id"])).member_id = None
        await session.commit()
        before = await session.scalar(select(func.count()).select_from(EmailChallenge))
    response = await client.post(
        invite_case["path"], json=invite_case["body"], headers=await _offer(client, invite_case)
    )
    assert response.status_code == 422, response.text
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(EmailChallenge)) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [409, 429, 503])
async def test_accept_preserves_retryable_lock_refusals(client, invite_case, monkeypatch, status):
    from fastapi import HTTPException

    import app.api.capabilities as capabilities
    import app.db as db
    from app.api.auth import _issue_tokens

    async with db.SessionLocal() as session:
        user = await _user(session)
        await session.commit()
        headers = {"Authorization": "Bearer " + _issue_tokens(user).access_token}
    offer = await _offer(client, invite_case)
    original = capabilities.get_valid_invitation_by_hash

    async def refuse_locked(session, token_hash, **kwargs):
        if kwargs.get("lock", True):
            raise HTTPException(
                status, "Family membership changed; try again.", headers={"Retry-After": "1"}
            )
        return await original(session, token_hash, **kwargs)

    monkeypatch.setattr(capabilities, "get_valid_invitation_by_hash", refuse_locked)
    response = await client.post(
        "/capabilities/invite/accept",
        headers={**headers, **offer},
        json={"challenge_id": str(uuid.uuid4()), "code": "123456"},
    )
    assert response.status_code == status, response.text
    if status == 429:
        assert response.json()["detail"] == {
            "code": "rate_limited",
            "message": "Please wait 1 seconds and try again.",
            "retry_after_seconds": 1,
        }
    else:
        assert response.json()["detail"] == "Family membership changed; try again."
    assert response.headers["Retry-After"] == "1"


@pytest.mark.asyncio
async def test_cli_expires_invite_proofs_in_committed_batches(client, monkeypatch, capsys):
    import app.cli as cli
    import app.db as db

    ids = []
    async with db.SessionLocal() as session:
        for _ in range(3):
            _, issued = await _issued(session)
            ids.append(issued.challenge.id)
        signup = await ev.issue_challenge(
            session,
            purpose=ev.ChallengePurpose.signup,
            email="control@example.com",
            payload={"keep": True},
        )
        await session.commit()
    args = cli.build_parser().parse_args(["expire-invite-proofs", "--batch", "2"])
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    await cli._expire_invite_proofs(args)
    assert capsys.readouterr().out == "3\n"
    async with db.SessionLocal() as session:
        for id in ids:
            ch = await session.get(EmailChallenge, id)
            assert ch.payload is None and not ev.is_live(ch)
        assert ev.is_live(await session.get(EmailChallenge, signup.challenge.id))
    await cli._expire_invite_proofs(args)
    assert capsys.readouterr().out == "0\n"


@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
async def test_invitation_final_password_checks_never_repeat_vendor_lookup(
    client, mail, invite_case, monkeypatch
):
    from app.api import auth
    from app.services import password_screening

    monkeypatch.setattr(get_settings(), "password_hibp_enabled", True)
    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    finalizing = False
    lookups = []
    original = auth._finish_proved_invitation

    async def lookup(candidate):
        assert not finalizing, "HIBP lookup ran inside final family/target locks"
        lookups.append(True)
        return False

    async def finalize(*args, **kwargs):
        nonlocal finalizing
        finalizing = True
        try:
            return await original(*args, **kwargs)
        finally:
            finalizing = False

    monkeypatch.setattr(password_screening, "lookup_pwned_password", lookup)
    monkeypatch.setattr(auth, "_finish_proved_invitation", finalize)
    proof = await _start(client, mail, invite_case)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 201, response.text
    assert lookups


@pytest.mark.parametrize("invite_case", ["join", "graduation"], indirect=True)
@pytest.mark.parametrize("change", ["person", "password_policy"])
async def test_invitation_refuses_changed_password_context_after_kdf(
    client, mail, invite_case, monkeypatch, change
):
    import app.db as db
    from app.api import auth
    from app.models.family import FamilyMember

    proof = await _start(client, mail, invite_case)
    original = auth._invitation_kdf

    async def changed(*args, **kwargs):
        result = await original(*args, **kwargs)
        if change == "password_policy":
            monkeypatch.setattr(get_settings(), "password_hibp_enabled", True)
        else:
            async with db.SessionLocal() as session:
                person = await session.get(FamilyMember, invite_case["member_id"])
                person.display_name = "Changed recipient"
                await session.commit()
        return result

    monkeypatch.setattr(auth, "_invitation_kdf", changed)
    response = await _verify(client, invite_case, proof)
    assert response.status_code == 409, response.text
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(select(User.id).where(User.email == invite_case["email"])) is None
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("invite_case", ["graduation"], indirect=True)
async def test_proved_graduation_requests_but_never_countersigns_bridge(client, mail, invite_case):
    from app import db
    from app.models.audit import AuditAction, AuditLog
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.member_link import LinkStatus, MemberLink

    case = invite_case
    # The fixture normally opts out. This is a genuinely delivered/proved graduation.
    async with db.SessionLocal() as session:
        invite = await session.get(Invitation, case["invite_id"])
        invite.moveout_connect = True
        proposer = invite.invited_by_user_id
        await session.commit()
    proof = await _start(client, mail, case)
    completed = await _verify(client, invite_case, proof)
    assert completed.status_code == 201, completed.text
    async with db.SessionLocal() as session:
        conn = await session.scalar(
            select(UnitConnection).where(UnitConnection.requester_family_id == case["family_id"])
        )
        assert conn is not None and conn.status == ConnectionStatus.pending
        assert conn.requested_by_user_id == proposer and conn.responded_by_user_id is None
        link = await session.scalar(select(MemberLink).where(MemberLink.connection_id == conn.id))
        assert link.status == LinkStatus.pending and link.a_member_id == case["member_id"]
        assert link.b_member_id is None and link.confirmed_by_user_id is None
        assert not list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.resource.in_([str(conn.id), str(link.id)]),
                    AuditLog.action.in_([AuditAction.connection_respond, AuditAction.link_confirm]),
                )
            )
        )
