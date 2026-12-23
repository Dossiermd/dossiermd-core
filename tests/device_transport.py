"""The test client's device half: what a signed-in app does around each request.

A real client keeps its family's keys and seals an ``X-Vault-Grant`` to every request, bound to
that request's bearer, method and path. ``DeviceTransport`` does the same for the shared
``client`` fixtures, so a test that signs up and calls the API runs on the real key path
without saying so. It learns which login a token belongs to from the answers that carry one.

Tests written for the older password sign-in post a password to ``/auth/register`` or
``/auth/login``. The transport runs the OPAQUE ceremony for them instead and answers in the
older shape. Only the test's request is translated: the server sees the ceremony alone.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.security.envelope import unwrap_key_from_xwing
from app.security.opaque import b64u_decode, b64u_encode, wrap_recovery_v4
from app.security.recovery import generate_recovery_code
from app.security.xwing import xwing_keygen_derand

# The keys each family's devices hold in this test, for code that opens a family directly.
_family_devices: dict[uuid.UUID, Device] = {}

_FAMILY_IN_PATH = re.compile(r"/(?:families|units)/([0-9a-f-]{36})(?:/|$)")


@dataclass
class Device:
    """One login on one device: its key pair and the family keys it has unwrapped."""

    email: str
    password: str
    user_id: uuid.UUID
    xwing_seed: bytes
    ed_seed: bytes
    families: dict[uuid.UUID, tuple[int, bytes]] = field(default_factory=dict)

    def bundle(self, family_id: uuid.UUID) -> Any:
        from app.security.vault_grant import VaultKeyBundle

        epoch, vk = self.families[family_id]
        return VaultKeyBundle(
            family_id=family_id,
            key_epoch=epoch,
            dk_standard=bytearray(vk[:32]),
            priv_vault_seed=bytearray(vk[32:64]),
            dk_private=bytearray(vk[64:96]),
            priv_vault_private_seed=bytearray(vk[96:128]),
        )

    def learn(self, vault_keys: dict[str, Any]) -> None:
        pair = xwing_keygen_derand(self.xwing_seed)
        for row in vault_keys["family_keys"]:
            aad = f"fmk:v3:{row['family_id']}:{self.user_id}:{row['key_epoch']}".encode()
            vk = unwrap_key_from_xwing(pair, b64u_decode(row["wrapped_vk"]), aad=aad)
            self.hold(uuid.UUID(row["family_id"]), row["key_epoch"], vk)

    def hold(self, family_id: uuid.UUID, epoch: int, vk: bytes) -> None:
        self.families[family_id] = (epoch, vk)
        _family_devices[family_id] = self


@contextmanager
def family_keys(family_id: uuid.UUID | str) -> Iterator[None]:
    """Hold a family's keys as its signed-in device does, for a service called directly.
    A family no device of this test holds changes nothing."""
    from app.security.grant_context import peek_vault_bundle_for_family, with_vault_bundle

    family_id = uuid.UUID(str(family_id))
    device = _family_devices.get(family_id)
    if device is None or peek_vault_bundle_for_family(family_id) is not None:
        yield
        return
    with with_vault_bundle(device.bundle(family_id)):
        yield


@asynccontextmanager
async def open_family_cipher(
    session: Any, family_id: uuid.UUID, principal: Any, **kwargs: Any
) -> AsyncIterator[Any]:
    """``app.security.boundary.open_family_cipher`` with the family's keys at hand."""
    from app.security import boundary

    with family_keys(family_id):
        async with boundary.open_family_cipher(session, family_id, principal, **kwargs) as cipher:
            yield cipher


def forget_devices() -> None:
    _family_devices.clear()


class DeviceTransport(httpx.ASGITransport):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.logins: dict[str, Device] = {}
        self.tokens: dict[str, Device] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path in ("/auth/register", "/auth/login"):
            await request.aread()
            answer = await self._ceremony(request, json.loads(request.content))
            if answer is not None:
                return answer
        return await self._send_sealed(request)

    async def _send_sealed(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        device = self.tokens.get(token)
        if device is not None and "x-vault-grant" not in request.headers:
            match = _FAMILY_IN_PATH.search(request.url.path)
            family_id = uuid.UUID(match[1]) if match else next(iter(device.families), None)
            if family_id is not None and family_id not in device.families:
                await self._refresh_keys(device, token)
            if family_id in device.families:
                request.headers["x-vault-grant"] = self._grant(request, device, token, family_id)
        response = await super().handle_async_request(request)
        if request.url.path.startswith("/auth/") and response.status_code in (200, 201):
            await self._learn_tokens(request, response, device)
        return response

    @staticmethod
    def _grant(request: httpx.Request, device: Device, token: str, family_id: uuid.UUID) -> str:
        from app.security.grant_context import EPOCH_STORE
        from app.security.vault_grant import seal_vault_grant

        return seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=device.bundle(family_id),
            bearer_token=token,
            method=request.method,
            path=request.url.path,
            timestamp=int(time.time()),
        )

    async def _call(
        self, request: httpx.Request, method: str, path: str, body: Any = None, token: str = ""
    ) -> httpx.Response:
        headers = {
            k: v
            for k, v in request.headers.items()
            if k not in ("content-length", "content-type", "transfer-encoding", "authorization")
        }
        if token:
            headers["authorization"] = f"Bearer {token}"
        inner = httpx.Request(
            method, request.url.copy_with(raw_path=path.encode()), headers=headers, json=body
        )
        response = await super().handle_async_request(inner)
        response.request = inner
        await response.aread()
        return response

    async def _refresh_keys(self, device: Device, token: str) -> None:
        probe = httpx.Request("GET", "http://test/")
        answer = await self._call(probe, "GET", "/auth/vault-keys", token=token)
        if answer.status_code == 200:
            device.learn(answer.json())

    async def _learn_tokens(
        self, request: httpx.Request, response: httpx.Response, device: Device | None
    ) -> None:
        await response.aread()
        try:
            body = response.json()
        except ValueError:
            return
        if not isinstance(body, dict):
            return
        if device is None and request.url.path == "/auth/refresh":
            device = self.tokens.get(json.loads(request.content or b"{}").get("refresh_token"))
        if device is not None:
            self._remember(device, body)

    def _remember(self, device: Device, body: dict[str, Any]) -> None:
        for name in ("access_token", "refresh_token"):
            if isinstance(body.get(name), str):
                self.tokens[body[name]] = device

    # --- the older password calls, run as ceremonies ---------------------------------------

    async def _ceremony(self, request: httpx.Request, body: Any) -> httpx.Response | None:
        if not isinstance(body, dict) or not {"email", "password"} <= body.keys():
            return None
        if request.url.path == "/auth/register":
            return await self._register(request, body)
        return await self._login(request, body)

    async def _register(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        from app.security.opaque import oprf_blind
        from tests.test_tno_account_support import register_finish_body

        email, password = body["email"], body["password"]
        blind, blinded = oprf_blind(password)
        start_body = {k: v for k, v in body.items() if k != "password"}
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/register/start",
            {**start_body, "blinded_element": b64u_encode(blinded)},
        )
        if started.status_code != 200:
            return started
        start = started.json()
        finish, kept = register_finish_body(start, blind, email=email, password=password)
        phrase = generate_recovery_code()
        _salt, wrapped = wrap_recovery_v4(start["family_id"], phrase, kept["vk"])
        finish["recovery_wrapped"] = b64u_encode(wrapped)
        finished = await self._call(request, "POST", "/auth/opaque/register/finish", finish)
        if finished.status_code != 201:
            return finished
        family_id = uuid.UUID(start["family_id"])
        device = Device(
            email,
            password,
            uuid.UUID(start["user_id"]),
            kept["xwing_seed"],
            kept["ed_seed"],
        )
        device.hold(family_id, 1, kept["vk"])
        self.logins[email.lower()] = device
        answer = finished.json()
        self._remember(device, answer)
        return httpx.Response(201, json={**answer, "recovery_code": phrase}, request=request)

    async def _login(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        import os

        from app.security.opaque import opaque_client_finish_login, opaque_client_start_login

        email, password = body["email"], body["password"]
        state = opaque_client_start_login(password, user_identity=email.lower())
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/login/start",
            {"email": email, "ke1": b64u_encode(state.ke1)},
        )
        if started.status_code != 200:
            return started
        try:
            ke3, _, _ = opaque_client_finish_login(state, b64u_decode(started.json()["ke2"]))
        except Exception:  # noqa: BLE001 - the wrong password: the server must refuse it itself
            ke3 = os.urandom(32)
        rest = {k: v for k, v in body.items() if k not in ("email", "password")}
        finished = await self._call(
            request,
            "POST",
            "/auth/opaque/login/finish",
            {**rest, "ceremony_id": started.json()["ceremony_id"], "ke3": b64u_encode(ke3)},
        )
        device = self.logins.get(email.lower())
        if finished.status_code == 200 and device is not None:
            self._remember(device, finished.json())
        return finished
