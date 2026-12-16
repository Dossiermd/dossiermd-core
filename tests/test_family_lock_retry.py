"""A family-set restart must preserve callers and their authenticated version."""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db
from app.api import units as units_api
from app.models.admin_user import AdminUser
from app.models.family import Invitation, InvitationStatus, Membership
from app.models.user import User
from app.services.inbound_mail import retention
from tests.invitation_helpers import complete_invite_accept
from tests.test_viewer_permissions import _add_co_member, _auth, _ctx

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


def _retry_once(monkeypatch, moving_id, *, actor_id=None, actor_model=User):
    original = retention._user_family_ids
    state = {"calls": 0}

    async def growing(session, target):
        found = await original(session, target)
        if target == moving_id:
            state["calls"] += 1
            if state["calls"] == 2:
                if actor_id is not None:
                    async with db.SessionLocal() as other:
                        (await other.get(actor_model, actor_id)).token_version += 1
                        await other.commit()
                return found | {uuid.UUID(int=1)}
        return found

    monkeypatch.setattr(retention, "_user_family_ids", growing)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
@pytest.mark.parametrize(
    "entry", ["admin_self_moveout", "self_moveout", "leave_copy", "close", "preview", "accept"]
)
async def test_request_survives_one_family_set_retry(client, monkeypatch, entry, revoke, *, mail):
    owner, family, person_id = await _ctx(client, "retry-owner@example.com")
    moving = await _add_co_member(
        client, owner, family, "retry-member@example.com", "member", mail=mail
    )
    moving_id = uuid.UUID((await client.get("/me", headers=_auth(moving))).json()["id"])
    from tests.claim_helpers import advance_mail_budget_window, authorize_claim

    person = await client.post(
        f"/families/{family}/members",
        headers=_auth(owner),
        json={"display_name": "Retry subject", "birth_year": 1990},
    )
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]
    grant = await authorize_claim(client, mail, moving, family, person_id, issuer=owner)
    claimed = await client.post(
        f"/families/{family}/members/{person_id}/claim-self",
        headers=_auth(moving),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    if entry == "admin_self_moveout":
        elevated = await client.patch(
            f"/families/{family}/memberships/{moving_id}",
            headers=_auth(owner),
            json={"role": "admin"},
        )
        assert elevated.status_code == 200, elevated.text
    offer = None
    if entry == "accept":
        advance_mail_budget_window(monkeypatch)
        removed = await client.delete(
            f"/families/{family}/memberships/{moving_id}", headers=_auth(owner)
        )
        assert removed.status_code == 204

        # The join invite, its proof, this re-invite and its accept proof would be four invitation
        # mails to one address inside an hour; the recipient budget (3/hour) then suppresses the
        # accept proof. Skip only this advisory invite mail; both inbox proofs stay real.
        async def _no_advisory_mail(**_kwargs):
            return None

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(units_api, "_send_invite_email", _no_advisory_mail)
            offer = await client.post(
                f"/units/{family}/invitations",
                headers=_auth(owner),
                json={
                    "email": "retry-member@example.com",
                    "role": "member",
                    "member_id": person_id,
                },
            )
        assert offer.status_code == 201
    actor_id = moving_id
    state = _retry_once(monkeypatch, moving_id, actor_id=actor_id if revoke else None)
    headers = _auth(moving)
    if entry in {"admin_self_moveout", "self_moveout"}:
        response = await client.post(
            f"/families/{family}/members/{person_id}/move-out",
            headers=headers,
            json={"create_connection": False, "password": "correct horse battery staple"},
        )
        expected = 200
    elif entry == "leave_copy":
        response = await client.post(
            f"/families/{family}/leave",
            headers=headers,
            json={"password": PASSWORD, "stays": "everything", "take_copy": True},
        )
        expected = 202
    elif entry == "close":
        response = await client.post(
            "/auth/close-account", headers=headers, json={"confirm": True, "password": PASSWORD}
        )
        expected = 202
    elif entry == "preview":
        response = await client.get("/auth/close-account/preview", headers=headers)
        expected = 200
    else:
        response = await complete_invite_accept(
            client, mail, headers=headers, body={"token": offer.json()["token"]}
        )
        expected = 200
    assert state["calls"] == 4, "one complete discovery/rollback/retry must run"
    refusal = 409 if entry == "close" else 401
    assert response.status_code == (refusal if revoke else expected), response.json().get("detail")
    if revoke and entry == "close":
        assert response.json()["detail"] == "reauthentication_required: confirm this action again"
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership.id).where(
                Membership.family_id == uuid.UUID(family), Membership.user_id == moving_id
            )
        )
        if entry == "accept":
            invitation = await session.get(Invitation, uuid.UUID(offer.json()["id"]))
            assert invitation.status == (
                InvitationStatus.pending if revoke else InvitationStatus.accepted
            )
            assert bool(membership) == (not revoke)
        elif entry == "preview" or revoke:
            assert membership is not None
            if revoke and entry in {"admin_self_moveout", "self_moveout"}:
                assert list(
                    await session.scalars(
                        select(Membership.family_id).where(Membership.user_id == moving_id)
                    )
                ) == [uuid.UUID(family)], "a revoked session must not create a destination"
        else:
            assert membership is None
            if entry != "close":
                assert await session.scalar(
                    select(Membership.id).where(Membership.user_id == moving_id)
                )


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", ["new", "dirty", "deleted"])
async def test_retryable_family_lock_refuses_pending_writes(client, monkeypatch, pending):
    token, family, _ = await _ctx(client, "retry-writes@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    state = _retry_once(monkeypatch, user_id)
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        if pending == "new":
            session.add(
                User(email="pending@example.com", password_hash="test", display_name="Pending")
            )
        elif pending == "dirty":
            user.display_name = "Pending name"
        else:
            await session.delete(user)
        with pytest.raises(HTTPException) as refusal:
            await retention.lock_user_inbound_families(session, user_id)
        assert refusal.value.status_code == 409
        assert refusal.value.detail == "Your family access changed. Please try again."
        assert state["calls"] == 0, "pending work must be refused before queries/autoflush"
        assert getattr(session, pending), "the helper must not roll back pending work"


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
async def test_operator_erase_survives_retry_and_rechecks_operator(client, monkeypatch, revoke):
    from tests.operator_cases import with_step_up
    from tests.test_erasure_admin import _operator

    owner, family, _ = await _ctx(client, "retry-operator-patient@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    admin_id, headers = await _operator(client)
    # The erase consumes one fresh patient_erase receipt, minted before the retry hook.
    headers = await with_step_up(client, headers, "patient_erase", user_id)
    state = _retry_once(
        monkeypatch, user_id, actor_id=admin_id if revoke else None, actor_model=AdminUser
    )
    response = await client.post(
        f"/admin/users/{user_id}/erase", headers=headers, json={"reason": "retry regression"}
    )
    assert state["calls"] == 4
    assert response.status_code == (401 if revoke else 202), response.json().get("detail")
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership.id).where(Membership.family_id == uuid.UUID(family))
        )
        assert bool(membership) == revoke


@pytest.mark.asyncio
async def test_cli_login_erase_survives_one_family_set_retry(client, monkeypatch, capsys):
    from app import cli

    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    owner, family, _ = await _ctx(client, "retry-cli@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    state = _retry_once(monkeypatch, user_id)
    args = cli.build_parser().parse_args(
        [
            "erase",
            "--scope",
            "login",
            "--email",
            "retry-cli@example.com",
            "--reason",
            "retry regression",
        ]
    )
    await cli._erase(args)
    assert state["calls"] == 4
    assert json.loads(capsys.readouterr().out)["pending_requests"] == 0
    async with db.SessionLocal() as session:
        assert not await session.scalar(
            select(Membership.id).where(Membership.family_id == uuid.UUID(family))
        )


@pytest.mark.asyncio
async def test_direct_acceptance_refreshes_invitation_after_retry(client, monkeypatch, *, mail):
    from app.services.invitations import apply_acceptance, get_valid_invitation_by_hash
    from app.services.share_link import hash_token

    owner, family, _ = await _ctx(client, "retry-direct-owner@example.com")
    invitee = await _add_co_member(
        client, owner, family, "retry-direct@example.com", "member", mail=mail
    )
    user_id = uuid.UUID((await client.get("/me", headers=_auth(invitee))).json()["id"])
    assert (
        await client.delete(f"/families/{family}/memberships/{user_id}", headers=_auth(owner))
    ).status_code == 204
    offer = await client.post(
        f"/units/{family}/invitations",
        headers=_auth(owner),
        json={"email": "retry-direct@example.com", "role": "member"},
    )
    assert offer.status_code == 201
    state = _retry_once(monkeypatch, user_id)
    async with db.SessionLocal() as session:
        invitation = await get_valid_invitation_by_hash(
            session, hash_token(offer.json()["token"]), lock=False
        )
        user = await session.get(User, user_id)
        accepted_family = await apply_acceptance(session, invitation, user, tz="UTC")
        assert state["calls"] == 4
        assert accepted_family.id == uuid.UUID(family)
        assert invitation.status == InvitationStatus.accepted
        await session.commit()
