"""Password derivation in account flows happens before family/target locking."""

import pytest

from app import db
from app.api import auth
from tests.account_acceptance import valid_acceptance
from tests.test_assistant import _auth, _ctx

pytestmark = pytest.mark.security_foundation


async def test_email_change_refuses_membership_drift_during_password_verification(
    client, monkeypatch
):
    import uuid

    from sqlalchemy import delete

    from app.models.family import Membership

    token, family, _ = await _ctx(client, "email-membership-fence@example.com")
    real_prepare = auth.prepare_reauth

    async def prepare(*args, **kwargs):
        result = await real_prepare(*args, **kwargs)
        async with db.SessionLocal() as competing:
            await competing.execute(
                delete(Membership).where(Membership.family_id == uuid.UUID(family))
            )
            await competing.commit()
        return result

    monkeypatch.setattr(auth, "prepare_reauth", prepare)
    response = await client.post(
        "/auth/change-email",
        headers=_auth(token),
        json={
            "current_password": "correct horse battery staple",
            "new_email": "email-updated@example.com",
        },
    )
    assert response.status_code == 409, response.text
