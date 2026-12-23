"""Zero-knowledge invitation acceptance for a NEW account.

Before the fix the only completion route created a password-hash login: under enforce
custody nobody could sign in to it (the password sign-in answers 409), and the OPAQUE
registration took no invitation. Now ``/auth/opaque/invitations/start|finish`` consume the
invitation exactly as the password ceremony does and create a zero-knowledge login.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

import app.db as appdb
from app.config import get_settings
from app.models.family import FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.family_key import FamilyMemberKey
from app.models.measurement import Measurement
from app.models.user import User
from app.schemas import CapabilityInvitationAcceptRequest, InvitationAcceptStartRequest
from app.security.khs_client import get_khs_client
from app.security.kms import KMSBusy
from app.security.opaque import b64u_decode, b64u_encode, oprf_blind
from tests.account_acceptance import valid_acceptance
from tests.capability_client import handle_headers
from tests.test_tno_account_support import (
    bearer,
    ceremony_secret,
    login,
    new_credential,
    password_era_custody,
    register,
    sent_code,
    wrap_family_key,
)
from tests.test_tno_one_way_measurements import MARKER
from tests.test_tno_v3_sealed_names import _vault

pytestmark = pytest.mark.asyncio


PASSWORD = "Correct-Horse-Battery-77!"
INVITEE_PASSWORD = "A-Different-Invitee-Phrase-9!"


async def _invite(client, owner, email: str, **body) -> dict:
    reply = await client.post(
        f"/units/{owner['family_id']}/invitations",
        headers=bearer(owner["tokens"]),
        json={"email": email, **body},
    )
    assert reply.status_code == 201, reply.text
    return reply.json()


async def _start(client, handle, *, password: str, secret: str, kind: str = "join", name="Sam"):
    blind_scalar, blinded = oprf_blind(password)
    reply = await client.post(
        "/auth/opaque/invitations/start",
        headers=handle,
        json={
            "kind": kind,
            "blinded_element": b64u_encode(blinded),
            "ceremony_secret": secret,
            "display_name": name,
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    return reply, blind_scalar


def _finish_body(start: dict, blind_scalar: int, *, email: str, password: str, secret: str, code):
    credential = new_credential(
        password,
        email=email,
        user_id=start["user_id"],
        blind_scalar=blind_scalar,
        evaluated_element=start["evaluated_element"],
        server_public_key=start["server_public_key"],
    )
    body = {
        "challenge_id": start["challenge_id"],
        "code": code,
        "ceremony_secret": secret,
        "has_secret_key": False,
        **credential["body"],
    }
    return body, credential


async def _users(email: str) -> int:
    async with appdb.SessionLocal() as db:
        return int(await db.scalar(select(func.count()).where(User.email == email)) or 0)


async def test_an_invited_person_joins_with_a_zero_knowledge_login(client, mail):
    owner = await register(client, email="inv-owner@example.com", password=PASSWORD)
    email = "inv-sam@example.com"
    invitation = await _invite(client, owner, email, role="admin")
    handle = await handle_headers(client, "invite", invitation["token"])
    secret = ceremony_secret()

    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    assert started.status_code == 202, started.text
    start = started.json()
    assert set(start) == {
        "status",
        "challenge_id",
        "user_id",
        "evaluated_element",
        "server_public_key",
    }
    assert await _users(email) == 0  # nothing exists before the inbox proof
    await mail.flush()
    # The mail asks for no password: this ceremony finishes in the tab that started it.
    proof_mail = mail.to(email)[-1]["text"]
    assert "password" not in proof_mail.lower()
    assert "Enter the code in the browser tab where you started." in proof_mail
    body, credential = _finish_body(
        start,
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    finished = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert finished.status_code == 201, finished.text
    assert finished.json()["kind"] == "accepted"

    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        assert str(user.id) == start["user_id"]
        assert user.opaque_record is not None and user.email_verified_at is not None
        assert bytes(user.pub_user_kem) == credential["kem_public"]
        memberships = list(
            await db.scalars(select(Membership).where(Membership.user_id == user.id))
        )
        # The same seat/role rules: one family (no personal unit), viewer until an owner
        # confirms the offered admin role.
        assert [m.family_id for m in memberships] == [owner["family_id"]]
        assert memberships[0].role == Role.viewer and memberships[0].pending_role == Role.admin
        stored = await db.get(Invitation, uuid.UUID(invitation["id"]))
        assert stored.status == InvitationStatus.accepted
        assert await db.scalar(select(func.count()).where(FamilyMemberKey.user_id == user.id)) == 0

    signed_in, _ = await login(client, email=email, password=INVITEE_PASSWORD)
    assert signed_in.status_code == 200, signed_in.text
    sam = bearer(signed_in.json())

    # A well-defined waiting state, by code, not an error.
    keys = (await client.get("/auth/vault-keys", headers=sam)).json()
    assert keys["family_keys"] == []
    assert keys["pending_family_keys"] == [
        {"family_id": str(owner["family_id"]), "key_epoch": 1, "code": "awaiting_family_key"}
    ]

    # The owner, who holds the family key, shares it through the existing endpoint.
    roster = await client.get(
        f"/units/{owner['family_id']}/member-keys/public", headers=bearer(owner["tokens"])
    )
    assert roster.status_code == 200, roster.text
    waiting = next(m for m in roster.json() if m["user_id"] == start["user_id"])
    assert waiting["has_family_key"] is False
    assert b64u_decode(waiting["pub_user_kem"]) == credential["kem_public"]
    wrapped, _ = wrap_family_key(
        credential, family_id=owner["family_id"], user_id=start["user_id"], vk=owner["vk"]
    )
    aad = f"fmk:v3:{owner['family_id']}:{start['user_id']}:1".encode("ascii")
    shared = await client.post(
        f"/units/{owner['family_id']}/member-keys",
        headers=bearer(owner["tokens"]),
        json={
            "user_id": start["user_id"],
            "key_epoch": 1,
            "wrapped_vk": b64u_encode(wrapped),
            "signature": b64u_encode(
                owner["signer"].sign(b"dm-fmk-sig-v3|" + aad + b"|" + wrapped)
            ),
        },
    )
    assert shared.status_code == 201, shared.text
    keys = (await client.get("/auth/vault-keys", headers=sam)).json()
    assert keys["pending_family_keys"] == []
    assert [k["family_id"] for k in keys["family_keys"]] == [str(owner["family_id"])]


async def test_the_code_alone_does_not_finish_someone_elses_ceremony(client, mail):
    owner = await register(client, email="inv-bind-owner@example.com", password=PASSWORD)
    email = "inv-bind@example.com"
    invitation = await _invite(client, owner, email)
    handle = await handle_headers(client, "invite", invitation["token"])
    secret = ceremony_secret()
    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    await mail.flush()
    code = sent_code(mail, email)

    body, _ = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=ceremony_secret(),  # the mailed code, but not the starter's secret
        code=code,
    )
    refused = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "ceremony_mismatch"

    # The password-era completion cannot adopt a zero-knowledge ceremony either (under enforce
    # custody that route refuses outright, before it reads the ceremony).
    legacy = await client.post(
        "/auth/invitations/verify",
        headers=handle,
        json={"challenge_id": started.json()["challenge_id"], "password": secret, "code": code},
    )
    assert legacy.status_code == (409 if get_settings().tno_mode == "enforce" else 400)
    assert await _users(email) == 0

    body, _ = _finish_body(
        started.json(), blind, email=email, password=INVITEE_PASSWORD, secret=secret, code=code
    )
    done = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert done.status_code == 201, done.text


async def test_a_malformed_credential_spends_no_inbox_attempt(client, mail):
    owner = await register(client, email="inv-bad-owner@example.com", password=PASSWORD)
    email = "inv-bad@example.com"
    invitation = await _invite(client, owner, email)
    handle = await handle_headers(client, "invite", invitation["token"])
    secret = ceremony_secret()
    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    await mail.flush()
    body, _ = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    for _ in range(6):  # more than the five inbox guesses a ceremony allows
        bad = await client.post(
            "/auth/opaque/invitations/finish",
            headers=handle,
            json={**body, "pub_user_kem": b64u_encode(b"\xff" * 1216)},
        )
        assert bad.status_code == 422, bad.text
    done = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert done.status_code == 201, done.text


async def test_an_unavailable_invitation_answers_like_a_live_one(client, mail):
    owner = await register(client, email="inv-gone-owner@example.com", password=PASSWORD)
    email = "inv-gone@example.com"
    invitation = await _invite(client, owner, email)
    handle = await handle_headers(client, "invite", invitation["token"])
    async with appdb.SessionLocal() as db:
        stored = await db.get(Invitation, uuid.UUID(invitation["id"]))
        stored.status = InvitationStatus.revoked
        await db.commit()
    await mail.flush()
    mailed_before = len(mail.to(email))

    secret = ceremony_secret()
    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    assert started.status_code == 202, started.text
    start = started.json()
    assert set(start) == {
        "status",
        "challenge_id",
        "user_id",
        "evaluated_element",
        "server_public_key",
    }
    assert len(b64u_decode(start["evaluated_element"])) == 33
    await mail.flush()
    assert len(mail.to(email)) == mailed_before  # nothing was mailed

    wrong_kind, _ = await _start(
        client, handle, password=INVITEE_PASSWORD, secret=secret, kind="graduation"
    )
    assert wrong_kind.status_code == 202 and set(wrong_kind.json()) == set(start)
    assert await _users(email) == 0


async def test_enforce_custody_refuses_the_password_ceremony(client, mail, monkeypatch):
    owner = await register(client, email="inv-enf-owner@example.com", password=PASSWORD)
    email = "inv-enf@example.com"
    invitation = await _invite(client, owner, email)
    handle = await handle_headers(client, "invite", invitation["token"])
    secret = ceremony_secret()
    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    await mail.flush()
    code = sent_code(mail, email)

    monkeypatch.setattr(get_settings(), "tno_mode", "enforce")
    for path, body in (
        (
            "/auth/register-and-accept",
            {
                "password": INVITEE_PASSWORD,
                "display_name": "Sam",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        ),
        (
            "/auth/register-and-graduate",
            {"password": INVITEE_PASSWORD, "country": "GB", "acceptance": valid_acceptance()},
        ),
        (
            "/auth/invitations/verify",
            {
                "challenge_id": started.json()["challenge_id"],
                "password": INVITEE_PASSWORD,
                "code": code,
            },
        ),
    ):
        refused = await client.post(path, headers=handle, json=body)
        assert refused.status_code == 409, (path, refused.text)
        assert refused.json()["detail"]["code"] == "opaque_required"
    assert await _users(email) == 0

    # The zero-knowledge twin completes the same invitation under enforce.
    body, _ = _finish_body(
        started.json(), blind, email=email, password=INVITEE_PASSWORD, secret=secret, code=code
    )
    done = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert done.status_code == 201, done.text
    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        assert user.opaque_record is not None


async def test_an_existing_account_accepts_without_any_password_field():
    """The signed-in accept path carries the inbox proof only; there is nothing to hash."""
    assert set(CapabilityInvitationAcceptRequest.model_fields) == {"challenge_id", "code"}
    assert CapabilityInvitationAcceptRequest.model_config.get("extra") == "forbid"
    assert set(InvitationAcceptStartRequest.model_fields) == set()
    with pytest.raises(ValueError):
        CapabilityInvitationAcceptRequest(challenge_id=None, code="1", password="x")


async def test_a_member_who_resets_without_the_key_waits_for_a_co_member(client, mail):
    """The third key source: a member who cannot recover the family key (no phrase, no
    escrow) still resets, and a co-member who holds the key shares it again."""
    from datetime import UTC, datetime, timedelta

    from app.models.password_reset_hold import PasswordResetHold
    from app.services import password_reset_hold as holds
    from tests.test_tno_account_reset import _reset, _reset_token

    owner = await register(client, email="inv-reset-owner@example.com", password=PASSWORD)
    email = "inv-reset-sam@example.com"
    invitation = await _invite(client, owner, email)
    handle = await handle_headers(client, "invite", invitation["token"])
    secret = ceremony_secret()
    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    await mail.flush()
    body, credential = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    joined = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert joined.status_code == 201, joined.text
    sam_id, fid = started.json()["user_id"], owner["family_id"]

    async def share(with_credential) -> int:
        wrapped, _ = wrap_family_key(with_credential, family_id=fid, user_id=sam_id, vk=owner["vk"])
        aad = f"fmk:v3:{fid}:{sam_id}:1".encode("ascii")
        reply = await client.post(
            f"/units/{fid}/member-keys",
            headers=bearer(owner["tokens"]),
            json={
                "user_id": sam_id,
                "key_epoch": 1,
                "wrapped_vk": b64u_encode(wrapped),
                "signature": b64u_encode(
                    owner["signer"].sign(b"dm-fmk-sig-v3|" + aad + b"|" + wrapped)
                ),
            },
        )
        return reply.status_code

    assert await share(credential) == 201

    # Sam forgets the password. Not the only key holder, so no proof is demanded.
    sam = {"email": email, "user_id": uuid.UUID(sam_id), "family_id": fid}
    token = await _reset_token(client, mail, email)
    finished, new_credential_, start = await _reset(client, sam, {"reset_token": token})
    assert finished.status_code == 200, finished.text
    assert finished.json()["held"] is True
    assert start["families"][0]["sole_key_holder"] is False
    assert start["families"][0]["recovery_wrapped"] is None  # the phrase wrap is the owner's

    async with appdb.SessionLocal() as db:
        # Until the hold releases Sam's wrap is untouched.
        assert (
            await db.scalar(
                select(func.count()).where(FamilyMemberKey.user_id == uuid.UUID(sam_id))
            )
            == 1
        )
        hold = await db.scalar(
            select(PasswordResetHold).where(PasswordResetHold.user_id == uuid.UUID(sam_id))
        )
        hold.release_at = datetime.now(UTC) - timedelta(minutes=1)
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert await holds.release_due_holds(db) == 1

    signed_in, _ = await login(client, email=email, password="Entirely-Different-Words-88!")
    assert signed_in.status_code == 200, signed_in.text
    keys = (await client.get("/auth/vault-keys", headers=bearer(signed_in.json()))).json()
    assert keys["family_keys"] == []  # the old wrap was sealed to the replaced key
    assert [p["code"] for p in keys["pending_family_keys"]] == ["awaiting_family_key"]
    async with appdb.SessionLocal() as db:
        # ...and it is still there: a reset never deletes a wrap it does not replace.
        assert (
            await db.scalar(
                select(func.count()).where(FamilyMemberKey.user_id == uuid.UUID(sam_id))
            )
            == 1
        )
    # The owner's own wrap and the family are untouched; the owner shares the key again.
    assert await share(new_credential_) == 201
    keys = (await client.get("/auth/vault-keys", headers=bearer(signed_in.json()))).json()
    assert keys["pending_family_keys"] == [] and len(keys["family_keys"]) == 1


async def test_a_graduate_gets_a_zero_knowledge_login_and_their_own_family(
    client, mail, monkeypatch
):
    """The handover twin: the same move-out, with the new login created from an OPAQUE
    record. (Compat custody here: the inviting family is a password-era one.)"""
    password_era_custody(monkeypatch)
    created = await client.post(
        "/auth/register",
        json={
            "email": "grad-parent@example.com",
            "password": "parent correct horse battery",
            "display_name": "Parent",
            "family_name": "Parent Unit",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert created.status_code == 201, created.text
    parent = bearer(created.json())
    unit = (await client.get("/me", headers=parent)).json()["units"][0]["id"]
    kid = await client.post(
        f"/families/{unit}/members",
        headers=parent,
        json={"display_name": "Grown Kid", "relationship_label": "Son"},
    )
    assert kid.status_code == 201, kid.text
    email = "grad-kid@example.com"
    invite = await client.post(
        f"/families/{unit}/members/{kid.json()['id']}/graduation-invite",
        headers=parent,
        json={"email": email},
    )
    assert invite.status_code == 201, invite.text
    handle = await handle_headers(client, "invite", invite.json()["token"])
    secret = ceremony_secret()

    started, blind = await _start(
        client, handle, password=INVITEE_PASSWORD, secret=secret, kind="graduation", name=None
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    body, _ = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    finished = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert finished.status_code == 201, finished.text
    out = finished.json()
    assert out["kind"] == "graduated" and out["recovery_code"]

    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        assert str(user.id) == started.json()["user_id"] and user.opaque_record is not None
    signed_in, _ = await login(client, email=email, password=INVITEE_PASSWORD)
    assert signed_in.status_code == 200, signed_in.text
    me = (await client.get("/me", headers=bearer(signed_in.json()))).json()
    assert me["display_name"] == "Grown Kid"
    assert [u["role"] for u in me["units"]] == ["owner"] and me["units"][0]["id"] != unit


async def test_a_rotation_during_the_hold_keeps_the_members_wrap_and_reports_waiting(client, mail):
    """Multi-holder family, key rotated between stage and release: the member's staged wrap
    is for a dead epoch. The reset still applies (others hold the key), the member's existing
    wrap is KEPT, and the member reads as waiting until someone shares the current key."""
    from datetime import UTC, datetime, timedelta

    from app.models.password_reset_hold import PasswordResetHold
    from app.services import password_reset_hold as holds
    from tests.test_tno_account_reset import _reset, _reset_token, _rotate_family_key

    owner = await register(client, email="inv-rot-owner@example.com", password=PASSWORD)
    email = "inv-rot-sam@example.com"
    invitation = await _invite(client, owner, email)
    handle = await handle_headers(client, "invite", invitation["token"])
    secret = ceremony_secret()
    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    await mail.flush()
    body, credential = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    joined = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert joined.status_code == 201, joined.text
    sam_id, fid = uuid.UUID(started.json()["user_id"]), owner["family_id"]

    async def share(with_credential, epoch: int) -> int:
        wrapped, _ = wrap_family_key(
            with_credential, family_id=fid, user_id=sam_id, vk=owner["vk"], key_epoch=epoch
        )
        aad = f"fmk:v3:{fid}:{sam_id}:{epoch}".encode("ascii")
        reply = await client.post(
            f"/units/{fid}/member-keys",
            headers=bearer(owner["tokens"]),
            json={
                "user_id": str(sam_id),
                "key_epoch": epoch,
                "wrapped_vk": b64u_encode(wrapped),
                "signature": b64u_encode(
                    owner["signer"].sign(b"dm-fmk-sig-v3|" + aad + b"|" + wrapped)
                ),
            },
        )
        return reply.status_code

    assert await share(credential, 1) == 201

    # Sam still has the family key on this device and stages a reset WITH a proven wrap...
    sam = {"email": email, "user_id": sam_id, "family_id": fid}
    token = await _reset_token(client, mail, email)
    finished, new_credential_, _ = await _reset(
        client, sam, {"reset_token": token}, keys={str(fid): (owner["pv_seed"], owner["vk"])}
    )
    assert finished.status_code == 200 and finished.json()["held"] is True
    # ...and the owner rotates the family key before the hold releases.
    rotated = await _rotate_family_key(fid)

    async with appdb.SessionLocal() as db:
        hold = await db.scalar(select(PasswordResetHold).where(PasswordResetHold.user_id == sam_id))
        hold.release_at = datetime.now(UTC) - timedelta(minutes=1)
        await db.commit()
    async with appdb.SessionLocal() as db:
        assert await holds.release_due_holds(db) == 1  # others hold the key: it applies

    async with appdb.SessionLocal() as db:
        rows = list(
            await db.scalars(select(FamilyMemberKey).where(FamilyMemberKey.user_id == sam_id))
        )
        # Kept, byte for byte: the dead-epoch stage replaced nothing and deleted nothing.
        assert [(r.key_epoch, bytes(r.wrapped_vk)) for r in rows] == [(2, rotated[sam_id])]
        assert (await db.get(User, sam_id)).rekeyed_family_wraps == [
            {
                "family_id": str(fid),
                "key_epoch": 2,
                "digest": holds.wrap_digest(rotated[sam_id]),
                "at": datetime.now(UTC).date().isoformat(),
            }
        ]
        owner_rows = await db.scalar(
            select(func.count()).where(FamilyMemberKey.user_id == owner["user_id"])
        )
        assert owner_rows == 1

    signed_in, _ = await login(client, email=email, password="Entirely-Different-Words-88!")
    assert signed_in.status_code == 200, signed_in.text
    keys = (await client.get("/auth/vault-keys", headers=bearer(signed_in.json()))).json()
    assert keys["family_keys"] == []  # the kept wrap is sealed to the replaced key
    assert keys["pending_family_keys"] == [
        {"family_id": str(fid), "key_epoch": 2, "code": "awaiting_family_key"}
    ]

    # Whoever decides to share the key again sees that this member reset, and when.
    # Only an owner or admin does; the member's own listing carries no date.
    async def reset_day(tokens) -> str | None:
        listed = await client.get(f"/units/{fid}/member-keys/public", headers=bearer(tokens))
        return next(r["reset_on"] for r in listed.json() if r["user_id"] == str(sam_id))

    assert await reset_day(owner["tokens"]) == datetime.now(UTC).date().isoformat()
    assert await reset_day(signed_in.json()) is None
    # The owner shares the current key; the rewritten row is a held key again.
    assert await share(new_credential_, 2) == 201
    assert await reset_day(owner["tokens"]) is None
    keys = (await client.get("/auth/vault-keys", headers=bearer(signed_in.json()))).json()
    assert keys["pending_family_keys"] == [] and len(keys["family_keys"]) == 1


async def test_a_busy_key_service_does_not_cost_the_invitation_its_code(client, mail, monkeypatch):
    owner = await register(client, email="busy-owner@example.com", password=PASSWORD)
    email = "busy-invitee@example.com"
    invitation = await _invite(client, owner, email, role="member")
    handle = await handle_headers(client, "invite", invitation["token"])

    async def busy(**_kwargs):
        raise KMSBusy(17)

    secret = ceremony_secret()
    with monkeypatch.context() as patched:
        patched.setattr(get_khs_client(), "evaluate_oprf", busy)
        for _ in range(6):  # more than one invitation's own attempt limits
            refused, _ = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
            assert refused.status_code == 503, refused.text
            assert refused.headers["Retry-After"] == "17"

    started, blind = await _start(client, handle, password=INVITEE_PASSWORD, secret=secret)
    assert started.status_code == 202, started.text
    await mail.flush()
    body, _ = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    done = await client.post("/auth/opaque/invitations/finish", headers=handle, json=body)
    assert done.status_code == 201, done.text


async def _person(v, name: str) -> str:
    return (await v.post(f"/families/{v.fid}/members", {"display_name": name}))["id"]


async def _sign_up(client, mail, token: str, email: str, *, kind: str, name: str | None, key=None):
    """Open the invitation and create the login it asks for, as the accept page does."""
    handle = await handle_headers(client, "invite", token)
    preview = await client.post("/capabilities/invite/preview", json={}, headers=handle)
    assert preview.status_code == 200, preview.text
    secret = ceremony_secret()
    started, blind = await _start(
        client, handle, password=INVITEE_PASSWORD, secret=secret, kind=kind, name=name
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    body, _ = _finish_body(
        started.json(),
        blind,
        email=email,
        password=INVITEE_PASSWORD,
        secret=secret,
        code=sent_code(mail, email),
    )
    headers = {**handle, "X-Graduation-Key": key} if key is not None else handle
    finished = await client.post("/auth/opaque/invitations/finish", headers=headers, json=body)
    return preview.json(), finished


async def test_an_invitation_for_a_person_lets_a_new_login_claim_them(client, mail):
    """The person's name is sealed under the family's keys, which the invited device does not
    hold. The page asks for a name instead, and the join must not need to read it."""
    v = await _vault(client, "claim-new-owner@example.com")
    person, email = await _person(v, "Sam Carter"), "claim-new-sam@example.com"
    invitation = await v.post(
        f"/units/{v.fid}/invitations", {"email": email, "role": "member", "member_id": person}
    )

    preview, finished = await _sign_up(
        client, mail, invitation["token"], email, kind="join", name="Sam"
    )
    assert preview["valid"] is True and preview["invited_name"] is None
    assert finished.status_code == 201, finished.text
    async with appdb.SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        member = await db.get(FamilyMember, uuid.UUID(person))
        assert user.display_name == "Sam" and member.user_id == user.id
    people = await v.get(f"/families/{v.fid}/members")
    assert [m["display_name"] for m in people if m["id"] == person] == ["Sam Carter"]


async def test_a_graduation_that_would_leave_private_items_behind_is_refused(client, mail):
    """The link holds no private key, and this choice erases the original afterwards."""
    v = await _vault(client, "grad-private-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-private-kid@example.com"
    record = await v.post(
        f"/families/{v.fid}/records",
        {
            "member_id": person,
            "record_type": "note",
            "title": "Kept private",
            "exclude_from_processing": True,
        },
    )
    invitation = await v.post(
        f"/families/{v.fid}/members/{person}/graduation-invite",
        {"email": email, "retention": "placeholder"},
    )
    token, key = invitation["token"].split("&gk=", 1)

    _, finished = await _sign_up(client, mail, token, email, kind="graduation", name=None, key=key)
    assert finished.status_code == 409, finished.text
    assert finished.json()["detail"]["code"] == "graduation_private_items"
    assert await _users(email) == 0
    kept = await v.get(f"/families/{v.fid}/records")
    assert [r["title"] for r in kept if r["id"] == record["id"]] == ["Kept private"]


async def test_a_graduate_takes_readings_a_connector_stored_after_the_link_was_made(client, mail):
    """Such readings wait for the family's ingest seed, so the link always carries it."""
    v = await _vault(client, "grad-pending-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-pending-kid@example.com"
    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    lean = v.bundle()
    lean.priv_vault_seed = lean.priv_vault_private_seed = None
    asked = await client.post(path, headers=v.headers("POST", path, lean), json={"email": email})
    assert asked.status_code == 428, asked.text
    assert asked.json()["detail"]["code"] == "vault_pending_batches"

    invitation = await v.post(path, {"email": email})
    token, key = invitation["token"].split("&gk=", 1)
    stored = await client.post(
        f"/families/{v.fid}/measurements/batch",
        headers={"Authorization": f"Bearer {v.access}", **MARKER},
        json={
            "measurements": [
                {
                    "member_id": person,
                    "metric_type": "weight",
                    "value": 70,
                    "unit": "kg",
                    "measured_at": "2026-06-01T10:00:00Z",
                }
            ]
        },
    )
    assert stored.status_code == 201, stored.text

    _, finished = await _sign_up(client, mail, token, email, kind="graduation", name=None, key=key)
    assert finished.status_code == 201, finished.text
    async with appdb.SessionLocal() as db:
        moved = await db.scalar(
            select(func.count())
            .select_from(Measurement)
            .join(Membership, Membership.family_id == Measurement.family_id)
            .join(User, User.id == Membership.user_id)
            .where(User.email == email)
        )
    assert moved == 1


@pytest.mark.parametrize("keyed", [True, False])
async def test_a_graduate_takes_their_record_with_the_key_in_the_link(client, mail, keyed):
    v = await _vault(client, "grad-key-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-key-kid@example.com"
    invitation = await v.post(
        f"/families/{v.fid}/members/{person}/graduation-invite", {"email": email}
    )
    token, key = invitation["token"].split("&gk=", 1)

    preview, finished = await _sign_up(
        client, mail, token, email, kind="graduation", name=None, key=key if keyed else "wrong"
    )
    assert preview["kind"] == "graduation" and preview["invited_name"] is None
    if not keyed:
        assert (finished.status_code, finished.json()["detail"]) == (400, "invalid graduation key")
        assert await _users(email) == 0
        return
    assert finished.status_code == 201, finished.text
    signed_in, _ = await login(client, email=email, password=INVITEE_PASSWORD)
    me = (await client.get("/me", headers=bearer(signed_in.json()))).json()
    assert me["display_name"] == "Grown Kid"
    assert [u["role"] for u in me["units"]] == ["owner"] and me["units"][0]["id"] != str(v.fid)
