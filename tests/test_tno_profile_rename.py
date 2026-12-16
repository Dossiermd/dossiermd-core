"""PATCH /me never writes the account name in clear into a family that holds its own keys."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.models.family import FamilyMember
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


async def test_profile_rename_leaves_no_plaintext_name_in_a_tno_v3_family(client):
    reg = await _opaque_register_helper(
        client, email="tno-rename@example.com", password="Rename-Without-Leaks-42!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    access: str = reg["tokens"]["access_token"]
    async with _appdb.SessionLocal() as db:
        before = await db.scalar(
            select(FamilyMember).where(FamilyMember.family_id == fid, FamilyMember.user_id == uid)
        )
        assert before is not None
        ciphertext_before = before.display_name_ciphertext

    r = await client.patch(
        "/me",
        headers={"Authorization": f"Bearer {access}"},
        json={"display_name": "Secret New Name"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Secret New Name"

    async with _appdb.SessionLocal() as db:
        after = await db.scalar(
            select(FamilyMember).where(FamilyMember.family_id == fid, FamilyMember.user_id == uid)
        )
        assert after is not None
        assert after.display_name != "Secret New Name"
        assert after.display_name_ciphertext == ciphertext_before
