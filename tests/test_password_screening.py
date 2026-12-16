"""All patient writers refuse weak credentials without spending proof or state."""

# tests/test_password_screening.py
import hashlib
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

import app.db as db
from app.api import auth as auth_api
from app.models.email_challenge import EmailChallenge
from app.models.user import User
from app.security import password_policy
from app.security.tokens import create_token
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.test_auth_flow import _auth, _register
from tests.test_graduation import _add_member, _ctx, _graduation_invite


def test_password_policy_client_fixture_matches_service_copy():
    from app.services import password_screening as screening

    vectors = json.loads(
        (Path(__file__).parent / "fixtures/password_policy_errors.json").read_text()
    )
    assert vectors["hint"] == screening.PASSWORD_HINT
    combinations = set()
    for vector in vectors["cases"]:
        if vector["expected"] is None:
            continue
        detail = vector["detail"]
        combinations.add((detail["code"], detail["field"]))
        assert vector["status"] == 422
        assert vector["expected"] == {
            "field": detail["field"],
            "message": screening.PASSWORD_LENGTH_MESSAGE
            if detail["code"] == "password_length"
            else screening.PASSWORD_PREDICTABLE_MESSAGE,
        }
        assert detail["message"] == vector["expected"]["message"]
    assert combinations == {
        (code, field)
        for code in ("password_too_common", "password_contains_context", "password_length")
        for field in ("password", "new_password")
    }


@pytest.fixture(autouse=True)
def synthetic_corpus(monkeypatch):
    monkeypatch.setattr(
        password_policy,
        "common_password_hashes",
        lambda: frozenset(
            {
                hashlib.sha256(b"harbor lantern").digest(),
            }
        ),
    )


_INVITE_PATHS = ("/auth/register-and-accept", "/auth/register-and-graduate")


async def _offer(client, token):  # type: ignore[no-untyped-def]
    opened = await client.post("/capabilities/open", json={"purpose": "invite", "token": token})
    assert opened.status_code == 200, opened.text
    return {"X-Capability-Handle": opened.json()["handle"]}


async def _post(client, path, json, headers=None):  # type: ignore[no-untyped-def]
    """An invitation start sends its opened offer as a header, never the raw token
    the inviter received (kept in ``body["token"]`` for the test's own lookups)."""
    if path in _INVITE_PATHS and "token" in json:
        offer = await _offer(client, json["token"])
        json = {k: v for k, v in json.items() if k != "token"}
        headers = {**(headers or {}), **offer}
    return await client.post(path, json=json, headers=headers)


async def prepare_write(client, kind):
    if kind == "register":
        return (
            "/auth/register",
            {
                "email": "fresh@fiction.example",
                "display_name": "Leonie",
                "family_name": "Records",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
            {},
            "password",
        )
    if kind in {"accept", "graduate"}:
        owner, family = await _ctx(client, "inviter@fiction.example")
        if kind == "accept":
            inv = await client.post(
                f"/units/{family}/invitations",
                json={"email": "invitee@fiction.example", "role": "member"},
                headers=_auth(owner),
            )
            path = "/auth/register-and-accept"
        else:
            person = await _add_member(client, owner, family, "Leonie")
            inv = await _graduation_invite(
                client, owner, family, person["id"], "graduate@fiction.example"
            )
            path = "/auth/register-and-graduate"
        assert inv.status_code == 201, inv.text
        return (
            path,
            {
                "token": inv.json()["token"],
                "display_name": "Leonie",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
            {},
            "password",
        )
    account = await _register(client, "holder@fiction.example")
    if kind == "change":
        return (
            "/auth/change-password",
            {"current_password": "correct horse battery staple"},
            _auth(account["access_token"]),
            "new_password",
        )
    if kind == "recover":
        return (
            "/auth/recover-account",
            {"email": "holder@fiction.example", "recovery_code": account["recovery_code"]},
            {},
            "new_password",
        )
    async with db.SessionLocal() as s:
        user = await s.scalar(select(User).where(User.email == "holder@fiction.example"))
        reset = create_token(
            str(user.id),
            "reset",
            token_version=0,
            pwf=auth_api._pw_fingerprint(user.password_hash),
            em=auth_api._email_fingerprint(user.email),
        )
    return "/auth/reset-password", {"token": reset}, {}, "new_password"


@pytest.mark.parametrize("kind", ["register", "accept", "graduate", "change", "reset", "recover"])
@pytest.mark.parametrize(
    "candidate,code",
    [
        ("harbor lantern", "password_too_common"),
        ("DossierMD2026!!!", "password_contains_context"),
        ("short", "password_length"),
        ("x" * 257, "password_length"),
    ],
)
async def test_all_six_routes_screen_before_new_password_kdf(
    client, monkeypatch, caplog, kind, candidate, code
):
    path, body, headers, field = await prepare_write(client, kind)
    kdf = AsyncMock(side_effect=AssertionError("new credential KDF must not run"))
    monkeypatch.setattr(auth_api, "hash_password_async", kdf)
    response = await _post(client, path, json={**body, field: candidate}, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json() == {
        "detail": {
            "code": code,
            "field": field,
            "message": "Use 12 to 256 characters."
            if code == "password_length"
            else "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD.",
        }
    }
    kdf.assert_not_awaited()
    assert candidate not in response.text
    assert candidate not in caplog.text


async def test_rejected_reset_does_not_spend_link(client):
    path, body, headers, field = await prepare_write(client, "reset")
    refused = await _post(client, path, json={**body, field: "harbor lantern"})
    assert refused.status_code == 422
    retry = await _post(client, path, json={**body, field: "velvet kites over seven islands"})
    assert retry.status_code == 204
    used = await _post(client, path, json={**body, field: "other independent long phrase"})
    assert used.status_code == 400


async def credential_state():
    from app.models.api_key import PersonalAccessToken
    from app.models.audit import AuditAction, AuditLog
    from app.models.device import UserDevice
    from app.models.export_job import ExportJob
    from app.models.family import Family, FamilyMember, Invitation, Membership
    from app.models.family_key import FamilyKey
    from app.models.passkey import WebauthnCredential

    async with db.SessionLocal() as session:
        result = {}
        for model in (
            User,
            Family,
            FamilyMember,
            Membership,
            ExportJob,
            Invitation,
            FamilyKey,
            UserDevice,
            PersonalAccessToken,
            WebauthnCredential,
        ):
            table = model.__table__
            # Device last_seen_at may legitimately change on a valid authenticated refusal.
            columns = [
                column
                for column in table.c
                if column.name not in {"last_seen_at", "last_ip", "updated_at"}
            ]
            rows = (await session.execute(select(*columns).order_by(table.c.id))).all()
            result[table.name] = [tuple(row) for row in rows]
        result["success_audit"] = (
            await session.execute(
                select(AuditLog.id).where(AuditLog.action == AuditAction.password_change)
            )
        ).all()
        return result


@pytest.mark.parametrize("kind", ["register", "accept", "graduate", "change", "reset", "recover"])
async def test_refusal_preserves_state_and_same_authority_can_retry(
    client, mail, monkeypatch, kind
):
    path, body, headers, field = await prepare_write(client, kind)
    before = await credential_state()
    email = Mock()
    with monkeypatch.context() as context:
        context.setattr(auth_api, "spawn_email", email)
        refused = await _post(client, path, json={**body, field: "harbor lantern"}, headers=headers)
        assert refused.status_code == 422, refused.text
        assert await credential_state() == before
        email.assert_not_called()
    if kind == "change":
        assert (await client.get("/me", headers=headers)).status_code == 200
    retry_body = {**body, field: "velvet kites over seven islands"}
    retry = (
        await complete_invite_signup(client, mail, path=path, body=retry_body)
        if kind in {"accept", "graduate"}
        else await _post(client, path, json=retry_body, headers=headers)
    )
    assert (
        retry.status_code
        == {
            "register": 201,
            "accept": 201,
            "graduate": 201,
            "change": 200,
            "reset": 204,
            "recover": 204,
        }[kind]
    ), retry.text


@pytest.mark.parametrize("kind", ["accept", "graduate"])
async def test_inherited_person_name_wins_over_request_name(client, kind):
    owner, family = await _ctx(client, "inviter@fiction.example")
    person = await _add_member(client, owner, family, "InheritedName")
    if kind == "accept":
        invite = await client.post(
            f"/units/{family}/invitations",
            json={"email": "invitee@fiction.example", "role": "member", "member_id": person["id"]},
            headers=_auth(owner),
        )
    else:
        invite = await _graduation_invite(
            client, owner, family, person["id"], "graduate@fiction.example"
        )
    assert invite.status_code == 201, invite.text
    body = {
        "token": invite.json()["token"],
        "display_name": "Independent",
        "country": "GB",
        "password": "InheritedName2026!!!",
        "acceptance": valid_acceptance(),
    }
    before = await credential_state()
    response = await _post(
        client, f"/auth/register-and-{'accept' if kind == 'accept' else 'graduate'}", json=body
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "password_contains_context"
    assert await credential_state() == before


@pytest.mark.parametrize("kind", ["accept", "graduate"])
@pytest.mark.parametrize("context", ["name", "email"])
async def test_invite_start_uses_invitation_context(client, kind, context):
    path, body, headers, field = await prepare_write(client, kind)
    candidate = (
        "Leonie2026!!!"
        if context == "name"
        else f"{'invitee' if kind == 'accept' else 'graduate'}2026!!!"
    )
    response = await _post(client, path, json={**body, field: candidate}, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "password_contains_context"


@pytest.mark.parametrize("kind", ["accept", "graduate"])
async def test_invite_start_erasing_person_keeps_uniform_envelope(client, mail, monkeypatch, kind):
    from datetime import UTC, datetime

    from app.models.family import FamilyMember, Invitation
    from app.services.invitation_proof import hash_token

    if kind == "accept":
        # A claim invitation, rather than prepare_write's login-only join.
        owner, family = await _ctx(client, "inviter@fiction.example")
        person = await _add_member(client, owner, family, "Leonie")
        invite = await client.post(
            f"/units/{family}/invitations",
            json={"email": "invitee@fiction.example", "member_id": person["id"]},
            headers=_auth(owner),
        )
        assert invite.status_code == 201, invite.text
        path, body = (
            "/auth/register-and-accept",
            {
                "token": invite.json()["token"],
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        )
    else:
        path, body, _, _ = await prepare_write(client, kind)
    async with db.SessionLocal() as session:
        invite = await session.scalar(
            select(Invitation).where(Invitation.token == hash_token(body["token"]))
        )
        person = await session.get(FamilyMember, invite.member_id)
        person.erasure_requested_at = datetime.now(UTC)
        await session.commit()
        previous = (await session.execute(select(EmailChallenge.id))).all()
    await mail.flush()
    mail.sent.clear()
    attempt = AsyncMock(side_effect=AssertionError("unavailable target spends no attempt"))
    monkeypatch.setattr(auth_api, "invitation_attempt_limit", attempt)
    response = await _post(client, path, json={**body, "password": "independent long phrase"})
    assert response.status_code == 202, response.text
    assert set(response.json()) == {"status", "challenge_id"}
    attempt.assert_not_awaited()
    await mail.flush()
    assert mail.sent == []
    async with db.SessionLocal() as session:
        assert (await session.execute(select(EmailChallenge.id))).all() == previous


@pytest.mark.parametrize("kind", ["accept", "graduate"])
@pytest.mark.parametrize("candidate", ["harbor lantern", "Leonie2026!!!", "x" * 257, "short"])
async def test_invite_start_refusal_sends_no_mail_or_challenge_or_spends_attempt(
    client, mail, monkeypatch, kind, candidate
):
    path, body, headers, field = await prepare_write(client, kind)
    await mail.flush()
    mail.sent.clear()
    before = await credential_state()
    async with db.SessionLocal() as session:
        challenges = (await session.execute(select(EmailChallenge.id))).all()
    attempt = AsyncMock(side_effect=AssertionError("refusal must precede invite attempt"))
    monkeypatch.setattr(auth_api, "invitation_attempt_limit", attempt)
    response = await _post(client, path, json={**body, field: candidate}, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["field"] == "password"
    attempt.assert_not_awaited()
    await mail.flush()
    assert mail.sent == []
    assert await credential_state() == before
    async with db.SessionLocal() as session:
        assert (await session.execute(select(EmailChallenge.id))).all() == challenges


@pytest.mark.parametrize("kind", ["accept", "graduate"])
@pytest.mark.parametrize("confirmation", ["code", "link"])
@pytest.mark.parametrize(
    "candidate,code",
    [
        ("harbor lantern", "password_too_common"),
        ("Leonie2026!!!", "password_contains_context"),
        ("x" * 257, "password_length"),
    ],
)
async def test_invite_verify_rechecks_policy_without_spending_proof(
    client, mail, monkeypatch, kind, confirmation, candidate, code
):
    import uuid

    path, body, headers, field = await prepare_write(client, kind)

    # The link case reads the released proof-only fragment (release guard).
    # Emulate a pending ceremony issued before the current policy.
    with monkeypatch.context() as context:
        context.setattr(auth_api, "screen_new_password", AsyncMock())
        started = await _post(client, path, json={**body, field: candidate})
    assert started.status_code == 202, started.text
    await mail.flush()
    challenge_id = uuid.UUID(started.json()["challenge_id"])
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, challenge_id)
        payload, attempts = challenge.payload, challenge.attempts
        email = challenge.email
    proof = {"code": mail.last_code(email)}
    proof_handle = None
    if confirmation == "link":
        message = mail.to(email)[-1]["text"]
        link = re.search(r"\S+/accept-invite#\S+", message).group()
        # The proof link opens into a proof handle that carries the proof.
        proof = {}
        proof_handle = await _offer(client, parse_qs(urlsplit(link).fragment)["token"][0])
    before = await credential_state()
    kdf = AsyncMock(side_effect=AssertionError("screen before invitation KDF"))
    monkeypatch.setattr(auth_api, "_invitation_kdf", kdf)
    response = await client.post(
        "/auth/invitations/verify",
        json={"challenge_id": str(challenge_id), "password": candidate, **proof},
        headers=proof_handle or await _offer(client, body["token"]),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == code
    assert response.json()["detail"]["field"] == "password"
    kdf.assert_not_awaited()
    assert await credential_state() == before
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, challenge_id)
        assert challenge.consumed_at is None
        assert challenge.payload == payload and challenge.attempts == attempts


@pytest.mark.parametrize("kind,status", [("change", 400), ("reset", 400), ("recover", 400)])
async def test_failed_proof_never_reaches_policy(client, monkeypatch, kind, status):
    path, body, headers, field = await prepare_write(client, kind)
    body[{"change": "current_password", "reset": "token", "recover": "recovery_code"}[kind]] = (
        "incorrect proof"
    )
    screen = AsyncMock(side_effect=AssertionError("screening before proof"))
    monkeypatch.setattr(auth_api, "screen_new_password", screen)
    response = await _post(client, path, json={**body, field: "short"}, headers=headers)
    assert response.status_code == status, response.text
    assert "password_length" not in response.text
    screen.assert_not_awaited()


async def test_register_verification_on_is_uniform_and_creates_no_weak_challenge(
    client, mail, verification_on, memory_auth_policy
):
    from app.models.email_challenge import EmailChallenge
    from tests.test_email_verification import _body, _signup

    await _signup(client, mail, "taken@fiction.example")
    memory_auth_policy.advance(61)
    await mail.flush()
    mail.sent.clear()
    async with db.SessionLocal() as session:
        previous = (await session.execute(select(EmailChallenge.id))).all()
    responses = [
        await client.post("/auth/register", json=_body(email, password="harbor lantern"))
        for email in ("taken@fiction.example", "free@fiction.example")
    ]
    assert responses[0].status_code == responses[1].status_code == 422
    assert responses[0].json() == responses[1].json()
    await mail.flush()
    assert mail.sent == []
    async with db.SessionLocal() as session:
        assert (await session.execute(select(EmailChallenge.id))).all() == previous


async def test_nonpassword_body_errors_keep_safe_validation_array(client):
    response = await client.post(
        "/auth/register", json={"email": "invalid", "password": "sentinel-secret"}
    )
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert all("input" not in issue for issue in response.json()["detail"])
    assert "sentinel-secret" not in response.text
