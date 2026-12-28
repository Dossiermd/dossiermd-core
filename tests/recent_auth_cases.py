"""Explicit receipt fixtures; egress is never automatically authorized."""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cbor2 import dumps as encode
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.requests import Request
from webauthn.helpers import bytes_to_base64url

from app import db
from app.deps import CurrentUser, get_redis
from app.main import app
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.security.principal import Principal
from app.security.tokens import decode_token
from app.services.api_key import lock_credential_user


@dataclass(frozen=True)
class EgressActor:
    token: str
    headers: dict[str, str]
    family_id: str
    self_id: str
    user_id: uuid.UUID
    device_id: uuid.UUID | None
    password: str
    recovery_phrase: str


async def actor_for(client):
    from tests.test_scaling_backup import _ctx

    previous = client.headers.get("X-Device-Id")
    client.headers["X-Device-Id"] = "bulk-" + uuid.uuid4().hex
    try:
        token, fid, mid, recovery = await _ctx(client, f"bulk-{uuid.uuid4().hex}@example.com")
    finally:
        if previous is None:
            del client.headers["X-Device-Id"]
        else:
            client.headers["X-Device-Id"] = previous
    claims = decode_token(token, expected_type="access")
    return EgressActor(
        token,
        {"Authorization": f"Bearer {token}"},
        fid,
        mid,
        uuid.UUID(claims["sub"]),
        uuid.UUID(claims["did"]) if claims.get("did") else None,
        "correct horse battery staple",
        recovery,
    )


@pytest.fixture
async def egress_actor(client):
    return await actor_for(client)


@pytest.fixture
def clock(monkeypatch):
    from app.services import recent_auth

    class Clock:
        now = datetime(2026, 10, 25, 0, 59, 59, tzinfo=UTC)

        def advance(self, seconds):
            self.now += timedelta(seconds=seconds)

    clock = Clock()
    monkeypatch.setattr(recent_auth, "_now", lambda: clock.now)
    return clock


@pytest.fixture
def receipt_store(client, clock):
    from app.services.passkeys import _STEP_UP_CONSUME
    from tests.test_cost_admission import ScriptClient

    class Store:
        def __init__(self):
            self.values, self.deadlines = {}, {}

        @property
        def receipts(self):
            return {k: v for k, v in self.values.items() if k.startswith("recent-auth:v1:receipt:")}

        async def set(self, key, value, *, nx, ex):
            assert nx and ex == 300
            if await self.get(key) is not None:
                return False
            self.values[key] = value
            self.deadlines[key] = clock.now + timedelta(seconds=ex)
            return True

        async def get(self, key):
            if key in self.deadlines and self.deadlines[key] <= clock.now:
                await self.delete(key)
            return self.values.get(key)

        async def delete(self, key):
            self.values.pop(key, None)
            self.deadlines.pop(key, None)

        async def eval(self, script, n, key, *args):
            if script != _STEP_UP_CONSUME:
                # Any other closed admission (e.g. report work) is admitted, as by the
                # functional client's script store this fixture replaces.
                return await ScriptClient().eval(script, n, key, *args)
            [expected] = args
            assert n == 1
            if await self.get(key) != expected:
                return 0
            await self.delete(key)
            if json.loads(expected)["expires_at_ms"] <= int(clock.now.timestamp() * 1000):
                return 0
            return 1

    store = Store()
    app.dependency_overrides[get_redis] = lambda: store
    return store


async def mint_receipt(client, actor, **proof_fields):
    r = await client.post(
        "/auth/step-up",
        headers=actor.headers,
        json={
            "purpose": "bulk_egress",
            "family_id": actor.family_id,
            "current_password": actor.password,
            **proof_fields,
        },
    )
    assert r.status_code == 200, r.text
    return {**actor.headers, "X-Step-Up-Token": r.json()["step_up_token"]}


async def current_request(session, actor, headers=None):
    user = await session.get(User, actor.user_id)
    return CurrentUser(user, Principal.user(str(user.id)), actor.device_id), Request(
        {
            "type": "http",
            "headers": [
                (k.lower().encode(), v.encode()) for k, v in (headers or actor.headers).items()
            ],
        }
    )


async def add_passkey(actor):
    private = ec.derive_private_key(42, ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    key = encode(
        {1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")}
    )
    async with db.SessionLocal() as session:
        await lock_credential_user(session, actor.user_id)
        cred = WebauthnCredential(
            user_id=actor.user_id,
            credential_id=bytes_to_base64url(uuid.uuid4().bytes),
            public_key=key,
            sign_count=0,
        )
        session.add(cred)
        await session.commit()
        return SimpleNamespace(
            id=cred.id, credential_id=cred.credential_id, public_key=key, private=private
        )


def assertion(credential, options, *, uv=True, origin=None, rp=None, challenge=None, count=1):
    import hashlib

    from app.config import get_settings

    settings = get_settings()
    client_data = json.dumps(
        {
            "type": "webauthn.get",
            "challenge": challenge or options["challenge"],
            "origin": origin or settings.webauthn_origin_list[0],
        },
        separators=(",", ":"),
    ).encode()
    auth_data = (
        hashlib.sha256((rp or settings.webauthn_rp_id).encode()).digest()
        + bytes([5 if uv else 1])
        + count.to_bytes(4, "big")
    )
    signature = credential.private.sign(
        auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
    )
    return {
        "id": credential.credential_id,
        "rawId": credential.credential_id,
        "type": "public-key",
        "response": {
            "clientDataJSON": bytes_to_base64url(client_data),
            "authenticatorData": bytes_to_base64url(auth_data),
            "signature": bytes_to_base64url(signature),
        },
    }


async def proof_headers(
    client,
    headers,
    family_id,
    *,
    password="correct horse battery staple",
    totp_code=None,
    proof=None,
):
    """Explicit successful HTTP-egress setup, retaining the test's existing budget store.

    Only receipt transport is supplied when the test has no Redis; real proof/role/factor
    checks still run. Callers choose which individual export receives the returned header.
    """
    import inspect
    import time

    previous = app.dependency_overrides.get(get_redis, get_redis)
    if not getattr(previous, "explicit_receipt_store", False):
        values = {}

        class ReceiptTransport:
            def __init__(self, base):
                self.base = base

            def __getattr__(self, name):
                return getattr(self.base, name)

            def _kept_here(self, key):
                return key.startswith("recent-auth:v1:") or not hasattr(self.base, "set")

            async def set(self, key, value, **kwargs):
                if not self._kept_here(key):
                    return await self.base.set(key, value, **kwargs)
                if kwargs.get("nx") and await self.get(key) is not None:
                    return False
                values[key] = (value, time.monotonic() + kwargs["ex"])
                return True

            # A key can be kept here by a request without a base store and read by one with it.
            async def get(self, key):
                if key not in values and not self._kept_here(key):
                    return await self.base.get(key)
                value, deadline = values.get(key, (None, 0))
                return value if time.monotonic() < deadline else None

            async def delete(self, key):
                if values.pop(key, None) is None and not self._kept_here(key):
                    await self.base.delete(key)

            async def getdel(self, key):
                value = await self.get(key)
                await self.delete(key)
                return value

        def supplied(request: Request):
            base = previous(request) if inspect.signature(previous).parameters else previous()
            return ReceiptTransport(base)

        supplied.explicit_receipt_store = True
        app.dependency_overrides[get_redis] = supplied
    response = await client.post(
        "/auth/step-up",
        headers=headers,
        json={
            "purpose": "bulk_egress",
            "family_id": str(family_id),
            **(proof or {"current_password": password}),
            **({"totp_code": totp_code} if totp_code is not None else {}),
        },
    )
    assert response.status_code == 200, response.text
    return {**headers, "X-Step-Up-Token": response.json()["step_up_token"]}
