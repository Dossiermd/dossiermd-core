"""``recheck_reauth`` notices an OPAQUE credential change between the proof and the mutation.

An OPAQUE account's ``password_hash`` is constant, so the snapshot that compared only the
hash, the token version and the TOTP state missed a password change (a new
``opaque_record`` / ``opaque_cred_version``) made after the proof was taken.
"""

from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import auth as auth_api

pytestmark = pytest.mark.asyncio


def _user(**overrides):
    base = dict(
        id=uuid.uuid4(),
        is_active=True,
        token_version=3,
        password_hash="opaque-constant",
        totp_enabled=False,
        totp_secret=None,
        opaque_record=b"\x01" * 130,
        opaque_cred_version=4,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _proof(user, **overrides):
    fields = dict(
        opaque_record=user.opaque_record,
        opaque_cred_version=user.opaque_cred_version,
    )
    fields.update(overrides)
    return auth_api.VerifiedReauth(
        user.id,
        user.token_version,
        user.password_hash,
        user.totp_enabled,
        user.totp_secret,
        **fields,
    )


async def test_an_unchanged_opaque_credential_passes():
    user = _user()
    await auth_api.recheck_reauth(None, user, _proof(user))


@pytest.mark.parametrize(
    "change",
    [
        {"opaque_record": b"\x02" * 130, "opaque_cred_version": 5},
        {"opaque_record": b"\x02" * 130},
        {"opaque_cred_version": 5},
    ],
)
async def test_an_opaque_credential_changed_after_the_proof_is_refused(change):
    user = _user()
    proof = _proof(user)
    for key, value in change.items():
        setattr(user, key, value)
    with pytest.raises(HTTPException) as refused:
        await auth_api.recheck_reauth(None, user, proof)
    assert refused.value.status_code == 409
    assert refused.value.detail == "Your sign-in settings changed. Please try again."


async def test_a_mutation_proof_carries_the_opaque_snapshot_to_the_recheck():
    user = _user()
    proof = auth_api.MutationReauthProof(
        user.id,
        user.token_version,
        "close_account",
        user.password_hash,
        user.totp_enabled,
        user.totp_secret,
        datetime.datetime.now(datetime.UTC),
        None,
        opaque_record=user.opaque_record,
        opaque_cred_version=user.opaque_cred_version,
    )
    user.opaque_record = b"\x03" * 130
    user.opaque_cred_version = 5
    with pytest.raises(HTTPException) as refused:
        await auth_api.consume_mutation_reauthentication(
            user,
            proof,
            session=None,
            purpose="close_account",
            redis=None,
            redis_degraded=False,
        )
    assert refused.value.status_code == 409
