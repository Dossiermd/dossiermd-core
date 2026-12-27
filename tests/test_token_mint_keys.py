"""Creating an API key or connecting an AI assistant wraps the family's keys under the new
credential. None of these paths names the family, so the app attaches the keys of the family its
body names. The server asks for missing keys before it spends the password proof, the sharing
proof or the assistant's request, so the app can send the same request again."""

from __future__ import annotations

import time
import uuid

import pytest
from sqlalchemy import func, select, update

import app.db as db
from app.api import me_mcp
from app.models.api_key import PersonalAccessToken
from app.models.family_key import FamilyKey
from app.models.mcp_connector import McpGrant, McpToken
from app.security.capability_wrap import unwrap_dk_for_mcp, unwrap_dk_for_pat
from app.security.grant_context import EPOCH_STORE
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services.api_key import hash_token
from app.services.inbound_mail import retention
from tests.hub_helpers import enable_flag
from tests.test_devices import PASSWORD
from tests.test_mcp_oauth import _authorize, _authorize_params, _handle, _pkce, _register_client
from tests.test_mcp_tokens import _account, connector_on, store  # noqa: F401 - fixtures

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("store", "connector_on")]


class Keyed:
    """A signed-in person, and the family's keys as their device holds them."""

    def __init__(self, client, access: str, family_id: str) -> None:
        self.client, self.access, self.fid = client, access, uuid.UUID(family_id)

    async def send(self, path: str, body: dict, keys: str):
        """One request with no keys, with the standard key alone (what an app sends first), or
        with the seed as well (what it sends when asked)."""
        grant = ""
        if keys != "none":
            bundle = self.bundle()
            bundle.dk_private = bundle.priv_vault_private_seed = None
            if keys == "standard":
                bundle.priv_vault_seed = None
            grant = seal_vault_grant(
                epoch=EPOCH_STORE.current_epoch(),
                bundle=bundle,
                bearer_token=self.access,
                method="POST",
                path=path,
                timestamp=int(time.time()),
            )
        headers = {"Authorization": f"Bearer {self.access}", "X-Vault-Grant": grant}
        return await self.client.post(path, json=body, headers=headers)

    def bundle(self) -> VaultKeyBundle:
        device = self.client._transport._device_named(self.access)
        return device.bundle(self.fid)

    def wrapped(self) -> tuple[bytearray, bytearray | None]:
        bundle = self.bundle()
        return bundle.dk_standard, bundle.priv_vault_seed


async def _signed_up(client, email: str) -> Keyed:
    reg, family_id = await _account(client, email)
    return Keyed(client, reg["access_token"], family_id)


async def _request_from_an_assistant(client) -> str:
    registered = await _register_client(client)
    _, challenge = _pkce()
    asked = await _authorize(client, _authorize_params(registered["client_id"], challenge))
    return f"/me/mcp/authorize/{_handle(asked)}"


async def _asks_for_keys(keyed: Keyed, path: str, body: dict) -> None:
    for keys, code in (("none", "vault_locked"), ("standard", "vault_pending_batches")):
        refused = await keyed.send(path, body, keys)
        assert refused.status_code == 428, refused.text
        assert refused.json()["detail"]["code"] == code
        assert refused.json()["detail"]["family_id"] == str(keyed.fid)


async def test_an_api_key_asks_for_the_familys_keys_before_the_password(client):
    await enable_flag("public_api")
    keyed = await _signed_up(client, "keys-pat@example.com")
    body = {"name": "Home Assistant", "family_id": str(keyed.fid)}

    # The keys are asked for before anyone looks at the password, so no proof is spent.
    await _asks_for_keys(keyed, "/me/api-tokens", body | {"current_password": "not checked"})

    made = await keyed.send("/me/api-tokens", body | {"current_password": PASSWORD}, "seed")
    assert made.status_code == 201, made.text
    raw = made.json()["token"]
    async with db.SessionLocal() as session:
        wrapped = await session.scalar(
            select(PersonalAccessToken.wrapped_dk_standard).where(
                PersonalAccessToken.token_hash == hash_token(raw)
            )
        )
    keys = unwrap_dk_for_pat(raw, family_id=keyed.fid, wrapped=wrapped)
    assert keys == keyed.wrapped()


async def test_a_write_only_api_key_needs_no_keys(client):
    await enable_flag("public_api")
    keyed = await _signed_up(client, "keys-wo@example.com")
    body = {
        "name": "CGM bridge",
        "family_id": str(keyed.fid),
        "current_password": PASSWORD,
        "scopes": ["measurements:write"],
        "write_only": True,
    }
    made = await keyed.send("/me/api-tokens", body, "none")
    assert made.status_code == 201, made.text


async def test_an_assistant_connection_asks_for_the_familys_keys(client):
    keyed = await _signed_up(client, "keys-mcp@example.com")
    body = {"family_id": str(keyed.fid), "name": "Claude Desktop", "scope": "read"}

    await _asks_for_keys(keyed, "/me/mcp/tokens", body)

    made = await keyed.send("/me/mcp/tokens", body, "seed")
    assert made.status_code == 201, made.text
    raw = made.json()["token"]
    async with db.SessionLocal() as session:
        wrapped = await session.scalar(
            select(McpToken.wrapped_dk_standard).where(McpToken.token_hash == hash_token(raw))
        )
    keys = unwrap_dk_for_mcp(raw, family_id=keyed.fid, wrapped=wrapped)
    assert keys == keyed.wrapped()


async def test_approving_an_assistant_asks_for_keys_and_keeps_its_request(client):
    keyed = await _signed_up(client, "keys-oauth@example.com")
    path = await _request_from_an_assistant(client)
    body = {"family_id": str(keyed.fid), "scope": "read", "approve": True}

    await _asks_for_keys(keyed, path, body)

    # The request was not spent, so approving with the keys completes it.
    decided = await keyed.send(path, body, "seed")
    assert decided.status_code == 200, decided.text
    assert "code=" in decided.json()["redirect_to"]


async def test_denying_an_assistant_needs_no_keys(client):
    keyed = await _signed_up(client, "keys-deny@example.com")
    path = await _request_from_an_assistant(client)
    body = {"family_id": str(keyed.fid), "scope": "read", "approve": False}
    denied = await keyed.send(path, body, "none")
    assert denied.status_code == 200, denied.text


@pytest.mark.parametrize("what", ["api key", "token", "approval"])
async def test_a_key_change_while_the_request_waits_is_noticed(client, monkeypatch, what):
    """The change revokes every token before this one exists, so a token wrapped with the old
    keys would stay behind and be refused on each use."""
    await enable_flag("public_api")
    keyed = await _signed_up(client, f"keys-race-{what.replace(' ', '')}@example.com")
    path, body = {
        "api key": ("/me/api-tokens", {"name": "x", "current_password": PASSWORD}),
        "token": ("/me/mcp/tokens", {"name": "x", "scope": "read"}),
        "approval": (await _request_from_an_assistant(client), {"scope": "read", "approve": True}),
    }[what]
    lock = retention.lock_user_inbound_families

    async def lock_after_a_key_change(session, *args, **kwargs):
        await lock(session, *args, **kwargs)
        await session.execute(
            update(FamilyKey).where(FamilyKey.family_id == keyed.fid).values(key_epoch=2)
        )

    monkeypatch.setattr(retention, "lock_user_inbound_families", lock_after_a_key_change)
    monkeypatch.setattr(me_mcp, "lock_user_inbound_families", lock_after_a_key_change)
    refused = await keyed.send(path, body | {"family_id": str(keyed.fid)}, "seed")
    assert refused.status_code == 428, refused.text
    assert refused.json()["detail"]["code"] == "vault_key_epoch_mismatch"
    async with db.SessionLocal() as session:
        for model in (PersonalAccessToken, McpGrant, McpToken):
            assert not await session.scalar(select(func.count()).select_from(model))
