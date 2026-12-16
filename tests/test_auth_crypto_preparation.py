"""Password derivation in account flows happens before family/target locking."""

import pytest

from app import db
from app.api import auth
from tests.account_acceptance import valid_acceptance
from tests.test_assistant import _auth, _ctx

pytestmark = pytest.mark.security_foundation


async def test_invitation_password_hash_precedes_locked_invitation(client, monkeypatch, mail):
    token, family, _ = await _ctx(client, "kdf-inviter@example.com")
    invitation = await client.post(
        f"/units/{family}/invitations",
        headers=_auth(token),
        json={"email": "kdf-invitee@example.com", "role": "member", "name": "Synthetic"},
    )
    assert invitation.status_code == 201
    locked = False
    real_get = auth.get_valid_invitation_by_hash
    real_hash = auth.hash_password

    async def get(*args, **kwargs):
        nonlocal locked
        locked |= kwargs.get("lock", True)
        return await real_get(*args, **kwargs)

    def hash_password(password):
        assert not locked, "password KDF ran after locking the invitation/family"
        return real_hash(password)

    monkeypatch.setattr(auth, "get_valid_invitation_by_hash", get)
    monkeypatch.setattr(auth, "hash_password", hash_password)
    from tests.invitation_helpers import complete_invite_signup

    response = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invitation.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert response.status_code == 201, response.text


async def test_email_change_refuses_membership_drift_during_password_verification(
    client, monkeypatch
):
    import uuid

    from sqlalchemy import delete

    from app.models.family import Membership

    token, family, _ = await _ctx(client, "email-membership-fence@example.com")
    real_verify = auth.verify_password_async

    async def verify(*args, **kwargs):
        result = await real_verify(*args, **kwargs)
        async with db.SessionLocal() as competing:
            await competing.execute(
                delete(Membership).where(Membership.family_id == uuid.UUID(family))
            )
            await competing.commit()
        return result

    monkeypatch.setattr(auth, "verify_password_async", verify)
    response = await client.post(
        "/auth/change-email",
        headers=_auth(token),
        json={
            "current_password": "correct horse battery staple",
            "new_email": "email-updated@example.com",
        },
    )
    assert response.status_code == 409, response.text
