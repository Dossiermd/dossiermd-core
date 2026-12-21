"""A person opens a family restored from an encrypted backup with the operator's one-time link.

A restore brings back no logins, so the family here is made the way a restore leaves it: its
keys and records stay, and every membership and member key copy is removed. The claimant's
device holds the vault keys (what the recovery phrase unwraps on the device), answers the
possession challenge and sends its own signed key copy.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import uuid
from typing import Any

import pytest
from sqlalchemy import delete, select

import app.db as appdb
from app.models.family import Family, Membership, Role
from app.models.family_key import FamilyMemberKey
from app.models.instance_setting import InstanceSetting
from app.security.opaque import b64u_decode, b64u_encode
from app.security.xwing import xwing_decaps
from app.services import family_claim
from tests.test_tno_account_support import bearer, reauth_proof, register, wrap_family_key

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"


async def _restored_family(client) -> dict[str, Any]:
    """A family with its keys but no logins, as a restore leaves it."""
    old = await register(client, email="restored-owner@example.com", password=PASSWORD)
    async with appdb.SessionLocal() as db:
        for model in (Membership, FamilyMemberKey):
            await db.execute(delete(model).where(model.family_id == old["family_id"]))
        await db.commit()
    return old


async def _issue(family_id: uuid.UUID) -> str:
    async with appdb.SessionLocal() as db:
        token = await family_claim.issue(db, family_id)
        await db.commit()
    return token


def _proof(shared: bytes, *, family_id, user_id, epoch: int, kem: bytes, wrapped: bytes) -> str:
    message = (
        b"dm-claim-pop-v1|"
        + f"{family_id}|{user_id}|{epoch}|".encode("ascii")
        + hashlib.sha256(kem + wrapped).digest()
    )
    return b64u_encode(hmac.new(shared, message, hashlib.sha256).digest())


async def _claim(
    client, claimant: dict[str, Any], family_id, token: str, *, pv_seed: bytes, vk: bytes
):
    started = await client.post(
        "/family-claims/start",
        json={"family_id": str(family_id), "token": token},
        headers=bearer(claimant["tokens"]),
    )
    if started.status_code != 200:
        return started
    start = started.json()
    shared = xwing_decaps(b64u_decode(start["possession_challenge"]), pv_seed)
    wrapped, signature = wrap_family_key(
        claimant,
        family_id=family_id,
        user_id=claimant["user_id"],
        vk=vk,
        key_epoch=start["key_epoch"],
    )
    return await client.post(
        "/family-claims/finish",
        json={
            "family_id": str(family_id),
            "token": token,
            "key_epoch": start["key_epoch"],
            "wrapped_vk": b64u_encode(wrapped),
            "signature": b64u_encode(signature),
            "possession_proof": _proof(
                shared,
                family_id=family_id,
                user_id=claimant["user_id"],
                epoch=start["key_epoch"],
                kem=claimant["kem_public"],
                wrapped=wrapped,
            ),
            **(await _erase_proof(client, claimant)),
        },
        headers=bearer(claimant["tokens"]),
    )


async def _erase_proof(client, claimant: dict[str, Any]) -> dict[str, Any]:
    """What the finish needs to erase the family the claimant holds now."""
    return {
        "replace_family_id": str(claimant["family_id"]),
        "confirm": "DELETE",
        **(await reauth_proof(client, claimant)),
    }


async def _owner_rows(family_id) -> list[tuple[uuid.UUID, Role]]:
    async with appdb.SessionLocal() as db:
        rows = await db.execute(
            select(Membership.user_id, Membership.role).where(Membership.family_id == family_id)
        )
        return [(r[0], r[1]) for r in rows]


async def test_the_link_and_the_keys_make_the_claimant_owner(client):
    old = await _restored_family(client)
    claimant = await register(client, email="claimant@example.com", password=PASSWORD)
    token = await _issue(old["family_id"])

    done = await _claim(
        client, claimant, old["family_id"], token, pv_seed=old["pv_seed"], vk=old["vk"]
    )
    assert done.status_code == 201, done.text
    assert await _owner_rows(old["family_id"]) == [(claimant["user_id"], Role.owner)]
    async with appdb.SessionLocal() as db:
        wrap = await db.scalar(
            select(FamilyMemberKey).where(FamilyMemberKey.family_id == old["family_id"])
        )
        assert wrap is not None and wrap.user_id == claimant["user_id"]
        assert wrap.signer_user_id == claimant["user_id"]
        assert await db.get(InstanceSetting, f"family_claim:{old['family_id']}") is None
        # The family the claimant held is erased in the same step; one account, one family.
        replaced = await db.get(Family, claimant["family_id"])
        # (The test dispatcher runs the sweep at once, which deletes the row.)
        assert replaced is None or replaced.erasure_requested_at is not None
        held = await db.scalars(
            select(Membership.family_id).where(Membership.user_id == claimant["user_id"])
        )
        assert list(held) == [old["family_id"]]

    # The link works once.
    again = await _claim(
        client, claimant, old["family_id"], token, pv_seed=old["pv_seed"], vk=old["vk"]
    )
    assert again.status_code == 400
    assert again.json()["detail"]["code"] == "family_claim_invalid"


async def test_keys_the_phrase_did_not_open_change_nothing(client):
    old = await _restored_family(client)
    claimant = await register(client, email="guesser@example.com", password=PASSWORD)
    token = await _issue(old["family_id"])

    forged = await _claim(
        client, claimant, old["family_id"], token, pv_seed=os.urandom(32), vk=os.urandom(128)
    )
    assert forged.status_code == 400, forged.text
    assert forged.json()["detail"]["code"] == "family_claim_proof_invalid"
    assert await _owner_rows(old["family_id"]) == []

    # The link is not spent by a failed proof.
    done = await _claim(
        client, claimant, old["family_id"], token, pv_seed=old["pv_seed"], vk=old["vk"]
    )
    assert done.status_code == 201, done.text


async def test_a_wrong_or_missing_link_is_refused_alike(client):
    old = await _restored_family(client)
    claimant = await register(client, email="no-link@example.com", password=PASSWORD)
    refused = await _claim(
        client, claimant, old["family_id"], "x" * 43, pv_seed=old["pv_seed"], vk=old["vk"]
    )
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "family_claim_invalid"

    token = await _issue(old["family_id"])
    other = await _claim(
        client, claimant, uuid.uuid4(), token, pv_seed=old["pv_seed"], vk=old["vk"]
    )
    assert other.status_code == 400
    assert other.json()["detail"]["code"] == "family_claim_invalid"


async def test_a_made_up_link_touches_nothing_of_the_family_it_names(client, monkeypatch):
    """Neither the re-auth nor the erasure preparation (which locks the named family and runs a
    key derivation per login) may run before the link is checked."""
    from app.api import units

    victim = await register(client, email="victim@example.com", password=PASSWORD)
    claimant = await register(client, email="prober@example.com", password=PASSWORD)
    ran: list[str] = []

    async def _never(*_args, **_kwargs):
        ran.append("reauth")
        raise AssertionError("re-auth ran for a made-up link")

    monkeypatch.setattr(units, "prepare_reauth", _never)
    refused = await client.post(
        "/family-claims/finish",
        json={
            "family_id": str(victim["family_id"]),
            "token": "x" * 43,
            "key_epoch": 1,
            "wrapped_vk": "AA",
            "signature": "A" * 86,
            "possession_proof": "A" * 43,
            "replace_family_id": str(claimant["family_id"]),
            "confirm": "DELETE",
        },
        headers=bearer(claimant["tokens"]),
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["code"] == "family_claim_invalid"
    assert ran == []


async def test_a_challenge_belongs_to_the_login_that_asked(client):
    old = await _restored_family(client)
    first = await register(client, email="first@example.com", password=PASSWORD)
    second = await register(client, email="second@example.com", password=PASSWORD)
    token = await _issue(old["family_id"])

    started = await client.post(
        "/family-claims/start",
        json={"family_id": str(old["family_id"]), "token": token},
        headers=bearer(first["tokens"]),
    )
    assert started.status_code == 200, started.text
    shared = xwing_decaps(b64u_decode(started.json()["possession_challenge"]), old["pv_seed"])
    wrapped, signature = wrap_family_key(
        second, family_id=old["family_id"], user_id=second["user_id"], vk=old["vk"]
    )
    stolen = await client.post(
        "/family-claims/finish",
        json={
            "family_id": str(old["family_id"]),
            "token": token,
            "key_epoch": 1,
            "wrapped_vk": b64u_encode(wrapped),
            "signature": b64u_encode(signature),
            "possession_proof": _proof(
                shared,
                family_id=old["family_id"],
                user_id=second["user_id"],
                epoch=1,
                kem=second["kem_public"],
                wrapped=wrapped,
            ),
            **(await _erase_proof(client, second)),
        },
        headers=bearer(second["tokens"]),
    )
    assert stolen.status_code == 400
    assert stolen.json()["detail"]["code"] == "family_claim_invalid"
    assert await _owner_rows(old["family_id"]) == []


async def test_only_a_family_without_logins_gets_a_link(client):
    account = await register(client, email="has-logins@example.com", password=PASSWORD)
    async with appdb.SessionLocal() as db:
        with pytest.raises(family_claim.ClaimRefused):
            await family_claim.issue(db, account["family_id"])
        with pytest.raises(family_claim.ClaimRefused):
            await family_claim.issue(db, uuid.uuid4())


async def test_a_shared_family_is_not_replaced(client, monkeypatch):
    """The family a claim erases must be the claimant's alone: someone else's login there
    refuses the claim and leaves both families and the link as they were."""
    old = await _restored_family(client)
    claimant = await register(client, email="shared-home@example.com", password=PASSWORD)
    other = await register(client, email="housemate@example.com", password=PASSWORD)
    async with appdb.SessionLocal() as db:
        db.add(
            Membership(user_id=other["user_id"], family_id=claimant["family_id"], role=Role.member)
        )
        await db.commit()
    token = await _issue(old["family_id"])

    refused = await _claim(
        client, claimant, old["family_id"], token, pv_seed=old["pv_seed"], vk=old["vk"]
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "family_claim_replace_refused"
    assert await _owner_rows(old["family_id"]) == []
    async with appdb.SessionLocal() as db:
        kept = await db.get(Family, claimant["family_id"])
        assert kept is not None and kept.erasure_requested_at is None
        assert await db.get(InstanceSetting, f"family_claim:{old['family_id']}") is not None


async def test_the_erase_needs_the_typed_confirmation_and_the_password(client):
    old = await _restored_family(client)
    claimant = await register(client, email="unconfirmed@example.com", password=PASSWORD)
    token = await _issue(old["family_id"])
    body = {
        "family_id": str(old["family_id"]),
        "token": token,
        "key_epoch": 1,
        "wrapped_vk": "AA",
        "signature": "AA",
        "possession_proof": "A" * 43,
        "replace_family_id": str(claimant["family_id"]),
    }
    unconfirmed = await client.post(
        "/family-claims/finish",
        json={**body, "confirm": "delete", **(await reauth_proof(client, claimant))},
        headers=bearer(claimant["tokens"]),
    )
    assert unconfirmed.status_code == 400, unconfirmed.text
    wrong = await client.post(
        "/family-claims/finish",
        json={
            **body,
            "confirm": "DELETE",
            **(await reauth_proof(client, claimant, password="Wrong-Password-12345!")),
        },
        headers=bearer(claimant["tokens"]),
    )
    assert wrong.status_code in (400, 401, 403), wrong.text
    assert await _owner_rows(old["family_id"]) == []


async def test_the_cli_prints_the_link_in_the_fragment(client, capsys, monkeypatch):
    from app import selfhost_cli
    from app.config import get_settings

    old = await _restored_family(client)
    monkeypatch.setattr(get_settings(), "web_base_url", "")
    monkeypatch.setattr(get_settings(), "public_base_url", "")
    monkeypatch.setattr(get_settings(), "environment", "production")
    with pytest.raises(selfhost_cli.SelfHostCliError, match="DM_WEB_BASE_URL"):
        await selfhost_cli.claim_link(argparse.Namespace(family=str(old["family_id"])))
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.example.org")
    monkeypatch.setattr(get_settings(), "environment", "development")
    await selfhost_cli.claim_link(argparse.Namespace(family=str(old["family_id"])))
    printed = capsys.readouterr().out.strip()
    prefix = f"https://app.example.org/claim-family#family={old['family_id']}&claim="
    assert printed.startswith(prefix)
    claimant = await register(client, email="cli-claimant@example.com", password=PASSWORD)
    done = await _claim(
        client,
        claimant,
        old["family_id"],
        printed.removeprefix(prefix),
        pv_seed=old["pv_seed"],
        vk=old["vk"],
    )
    assert done.status_code == 201, done.text
    with pytest.raises(selfhost_cli.SelfHostCliError):
        await selfhost_cli.claim_link(argparse.Namespace(family=str(old["family_id"])))
