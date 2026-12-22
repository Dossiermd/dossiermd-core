"""Fictional operator fixtures over the REAL operator services.

``VirtualOperatorAuthenticator`` signs genuine P-256 "none" attestations and assertions
with ``cryptography`` + ``cbor2`` (already a WebAuthn dependency), so the real py_webauthn
verifiers run; nothing here patches verification to succeed. The cases drive the
services directly, and the HTTP layer (``operator_settings``, ``ConsoleBrowser``,
``operator_bearer``) over the real routes and the one UV issuer.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from cbor2 import dumps as cbor
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import AsyncClient
from sqlalchemy import func, select
from webauthn.helpers import bytes_to_base64url

from app.config import get_settings
from app.models.admin_user import AdminRole, AdminUser
from app.security.passwords import hash_password
from app.services import admin_bootstrap, admin_factors
from app.services import sessions as core
from app.services.admin_sessions import lock_operator
from app.services.browser_sessions import read_context
from tests.edition import hosted_cases

NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)
PASSWORD = "fictional operator passphrase 7"  # noqa: S105 - fixture value
# A private-network console (admin_private). A deployment's extension may narrow the host it
# accepts, so the hosted edition supplies a host of its own shape.
_HOSTED_CONSOLE = hosted_cases("console_cases")
HOSTED = (
    _HOSTED_CONSOLE.PRIVATE_CONSOLE
    if _HOSTED_CONSOLE is not None
    else ("ops-admin.private.example.test", "https://ops-admin.private.example.test")
)
LOCAL = ("localhost", "http://localhost:7402")
SELF_HOSTED = ("admin.selfhost.example.test", "https://admin.selfhost.example.test")
CONSOLES = {"hosted": HOSTED, "local": LOCAL, "self_hosted": SELF_HOSTED}

_PASSWORD_HASH: str | None = None


def password_hash() -> str:
    global _PASSWORD_HASH
    if _PASSWORD_HASH is None:
        _PASSWORD_HASH = hash_password(PASSWORD)
    return _PASSWORD_HASH


def _b64(data: bytes) -> str:
    return bytes_to_base64url(data)


class VirtualOperatorAuthenticator:
    """A software authenticator; UV and every signed field are explicit test inputs."""

    def __init__(self, seed: int = 7) -> None:
        self.private = ec.derive_private_key(seed, ec.SECP256R1())
        self.raw_id = hashlib.sha256(f"operator-credential-{seed}".encode()).digest()
        self.credential_id = _b64(self.raw_id)
        numbers = self.private.public_key().public_numbers()
        self.cose_key = cbor(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: numbers.x.to_bytes(32, "big"),
                -3: numbers.y.to_bytes(32, "big"),
            }
        )

    @staticmethod
    def _client_data(kind: str, challenge: str, origin: str) -> bytes:
        return json.dumps(
            {"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False},
            separators=(",", ":"),
        ).encode()

    def registration(
        self,
        options: dict[str, Any],
        *,
        origin: str,
        rp_id: str | None = None,
        uv: bool = True,
        challenge: str | None = None,
        kind: str = "webauthn.create",
    ) -> dict[str, Any]:
        client = self._client_data(kind, challenge or options["challenge"], origin)
        flags = 0x01 | 0x40 | (0x04 if uv else 0)
        auth = (
            hashlib.sha256((rp_id or options["rp"]["id"]).encode()).digest()
            + bytes([flags])
            + (0).to_bytes(4, "big")
            + bytes(16)
            + len(self.raw_id).to_bytes(2, "big")
            + self.raw_id
            + self.cose_key
        )
        attestation = cbor({"fmt": "none", "attStmt": {}, "authData": auth})
        return {
            "id": self.credential_id,
            "rawId": self.credential_id,
            "type": "public-key",
            "response": {"clientDataJSON": _b64(client), "attestationObject": _b64(attestation)},
        }

    def assertion(
        self,
        options: dict[str, Any],
        *,
        origin: str,
        rp_id: str | None = None,
        uv: bool = True,
        challenge: str | None = None,
        kind: str = "webauthn.get",
        count: int = 1,
    ) -> dict[str, Any]:
        client = self._client_data(kind, challenge or options["challenge"], origin)
        auth = (
            hashlib.sha256((rp_id or options["rpId"]).encode()).digest()
            + bytes([0x01 | (0x04 if uv else 0)])
            + count.to_bytes(4, "big")
        )
        signature = self.private.sign(
            auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": self.credential_id,
            "rawId": self.credential_id,
            "type": "public-key",
            "response": {
                "clientDataJSON": _b64(client),
                "authenticatorData": _b64(auth),
                "signature": _b64(signature),
            },
        }


@dataclass
class ServiceOperator:
    """Plain captured values: the password proof's read rollback expires ORM rows."""

    admin_id: UUID
    email: str
    capability: str


async def admin_context(session, *, now: datetime = NOW) -> core.BrowserBinding:
    """A real reserved admin browser context."""
    result = await read_context(session, secret=None, realm="admin", now=now)
    return core.BrowserBinding(result.context_id, result.epoch, result.secret or "")


async def provision_with_capability(
    session,
    *,
    email: str = "ops@example.test",
    role: AdminRole = AdminRole.super_admin,
    now: datetime = NOW,
) -> ServiceOperator:
    """Provision through the real bootstrap core, then issue a real CLI capability."""
    first = await session.scalar(select(func.count()).select_from(AdminUser)) == 0
    admin = await admin_bootstrap.provision_admin_locked(
        session,
        email=email,
        password_hash=password_hash(),
        display_name="Fictional operator",
        role=role,
        now=now,
        require_first=first,
    )
    await session.commit()
    locked = await lock_operator(session, admin.id)
    capability = await admin_factors.issue_enrollment_locked(session, admin=locked, now=now)
    await session.commit()
    return ServiceOperator(locked.id, locked.email, capability)


async def enrollment_options(session, operator: ServiceOperator, binding, console, *, now=NOW):
    rp_id, origin = console
    proof = await admin_factors.prove_operator_password(
        session, email=operator.email, password=PASSWORD
    )
    assert proof is not None
    return await admin_factors.begin_operator_enrollment(
        session,
        binding=binding,
        admin_id=operator.admin_id,
        capability=operator.capability,
        password_proof=proof,
        rp_id=rp_id,
        origin=origin,
        now=now,
    )


async def enroll(session, operator, authenticator, binding, console, *, now=NOW):
    """Password + capability -> UV registration -> locked completion, committed."""
    rp_id, origin = console
    challenge = await enrollment_options(session, operator, binding, console, now=now)
    proof = await admin_factors.verify_operator_factor(
        session,
        challenge_id=challenge.challenge_id,
        credential=authenticator.registration(challenge.options, origin=origin),
        purpose="enrollment",
        rp_id=rp_id,
        origin=origin,
        now=now + timedelta(seconds=1),
    )
    await admin_factors.complete_operator_enrollment_locked(
        session, binding=binding, proof=proof, now=now + timedelta(seconds=1)
    )
    await session.commit()
    return proof


async def signin_options(session, email: str, binding, console, *, now=NOW):
    rp_id, origin = console
    proof = await admin_factors.prove_operator_password(session, email=email, password=PASSWORD)
    assert proof is not None
    return await admin_factors.begin_operator_signin(
        session, binding=binding, password_proof=proof, rp_id=rp_id, origin=origin, now=now
    )


# --- HTTP layer: the real routes, cookies and UV issuer ------------------------


@contextlib.contextmanager
def operator_settings(
    *, console_origin: str = HOSTED[1], admin_private: bool = True, mode: str = "enforce"
):
    """Trusted installation configuration for operator ceremonies on the cached Settings.

    Enforce (the browser guard), one configured console origin with matching singleton
    browser origins; loopback cookies only for an http://localhost console in development.
    Everything is restored afterwards, including Pydantic's explicitly-set field record.
    """
    settings = get_settings()
    loopback = console_origin.startswith("http://")
    values: dict[str, Any] = {
        "session_mode": mode,
        "admin_private": admin_private,
        "admin_console_origin": console_origin,
        "browser_admin_origins": [console_origin],
        "browser_cookie_mode": "loopback" if loopback else "secure",
    }
    if loopback:
        values["environment"] = "development"
        values["browser_user_origins"] = ["http://localhost:7401"]
    saved = {name: getattr(settings, name) for name in values}
    fields_set = set(settings.model_fields_set)
    for name, value in values.items():
        setattr(settings, name, value)
    try:
        yield settings
    finally:
        for name, value in saved.items():
            setattr(settings, name, value)
        settings.__pydantic_fields_set__.clear()
        settings.__pydantic_fields_set__.update(fields_set)


def browser_headers(origin: str, epoch: int | None = None) -> dict[str, str]:
    headers = {"Origin": origin, "X-DossierMD-CSRF": "1", "X-Session-Transport": "browser"}
    if epoch is not None:
        headers["X-Auth-Context-Epoch"] = str(epoch)
    return headers


def authenticator_for(admin_id: UUID) -> VirtualOperatorAuthenticator:
    """One deterministic software passkey per fictional operator (stable across sign-ins)."""
    return VirtualOperatorAuthenticator(seed=int.from_bytes(admin_id.bytes[:8], "big") | 1)


class ConsoleBrowser:
    """One browser profile at the console origin: real cookies, a real context."""

    def __init__(self, client: Any, origin: str) -> None:
        self.origin = origin
        self.http = AsyncClient(transport=client._transport, base_url=origin)
        self.epoch: int | None = None
        self._operations = 0

    async def __aenter__(self) -> ConsoleBrowser:
        read = await self.http.post(
            "/admin/auth/browser-context",
            json={"action": "read"},
            headers=browser_headers(self.origin),
        )
        assert read.status_code == 200, read.text
        self.epoch = read.json()["epoch"]
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.http.aclose()

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        return await self.http.post(
            path, json=body, headers=browser_headers(self.origin, self.epoch)
        )

    async def begin_signin(self) -> None:
        from tests.session_cases import request_id

        self._operations += 1
        reply = await self.post(
            "/admin/auth/browser-context",
            {
                "action": "begin_signin",
                "expected_epoch": self.epoch,
                "operation_id": str(request_id(self._operations + 7_000)),
            },
        )
        assert reply.status_code == 200, reply.text
        self.epoch = reply.json()["epoch"]

    async def enroll(self, *, email: str, password: str, capability: str, key: Any) -> None:
        options = await self.post(
            "/admin/auth/enrollment/options",
            {"email": email, "password": password, "enrollment_capability": capability},
        )
        assert options.status_code == 200, options.text
        body = options.json()
        done = await self.post(
            "/admin/auth/enrollment/complete",
            {
                "challenge_id": body["challenge_id"],
                "credential": key.registration(body["options"], origin=self.origin),
            },
        )
        assert done.status_code == 204, done.text

    async def signin(self, *, email: str, password: str, key: Any, count: int) -> dict[str, Any]:
        await self.begin_signin()
        challenge = await self.post("/admin/auth/login", {"email": email, "password": password})
        assert challenge.status_code == 200, challenge.text
        body = challenge.json()
        assert body["next"] == "factor", body
        issued = await self.post(
            "/admin/auth/factor/complete",
            {
                "challenge_id": body["challenge_id"],
                "credential": key.assertion(body["options"], origin=self.origin, count=count),
            },
        )
        assert issued.status_code == 200, issued.text
        return issued.json()


async def operator_bearer(
    client: Any,
    *,
    email: str,
    password: str = PASSWORD,
    console_origin: str = HOSTED[1],
    admin_private: bool = True,
) -> str:
    """Bearer for an EXISTING operator, obtained only through the real issuer.

    Mints a real CLI enrollment capability when the operator has no passkey, enrolls a
    deterministic software passkey over HTTP, then signs in with password + UV assertion.
    Ceremonies run under enforce and the caller's session mode is restored; the returned
    access token is still validated on every request by the session + UV assurance check.
    Never a seeded session, assurance row or verifier bypass.
    """
    import app.db as appdb
    from app.models.admin_security import AdminWebauthnCredential

    email = email.strip().lower()
    async with appdb.SessionLocal() as session:
        admin = await session.scalar(select(AdminUser).where(AdminUser.email == email))
        assert admin is not None, "seed the operator first"
        admin_id = admin.id
        stored = await session.scalar(
            select(AdminWebauthnCredential).where(AdminWebauthnCredential.admin_user_id == admin_id)
        )
        count = (stored.sign_count + 1) if stored is not None else 1
        capability = None
        if stored is None:
            locked = await lock_operator(session, admin_id)
            capability = await admin_factors.issue_enrollment_locked(
                session, admin=locked, now=datetime.now(UTC)
            )
        await session.commit()
    key = authenticator_for(admin_id)
    with operator_settings(console_origin=console_origin, admin_private=admin_private):
        async with ConsoleBrowser(client, console_origin) as browser:
            if capability is not None:
                await browser.enroll(email=email, password=password, capability=capability, key=key)
            issued = await browser.signin(email=email, password=password, key=key, count=count)
            _SIGNED_IN[issued["access_token"]] = SignedInOperator(
                admin_id=admin_id,
                origin=console_origin,
                admin_private=admin_private,
                cookies=httpx.Cookies(browser.http.cookies),
                epoch=browser.epoch,
                key=key,
            )
    return issued["access_token"]


@dataclass
class SignedInOperator:
    """What a real console browser kept after sign-in: its cookies/context and passkey."""

    admin_id: UUID
    origin: str
    admin_private: bool
    cookies: Any
    epoch: int | None
    key: VirtualOperatorAuthenticator


# Access token -> the browser state that signed it in (test process memory only).
_SIGNED_IN: dict[str, SignedInOperator] = {}


async def step_up_receipt(
    client: Any,
    token: str,
    purpose: str,
    target: Any,
    key: VirtualOperatorAuthenticator | None = None,
) -> str:
    """A REAL fresh step-up for ``token``'s own session: options -> UV assertion on the
    same passkey (or ``key``) -> one-use receipt. Never a seeded receipt or patched verifier."""
    import app.db as appdb
    from app.models.admin_security import AdminWebauthnCredential

    state = _SIGNED_IN[token]
    key = key or state.key
    async with appdb.SessionLocal() as session:
        stored = await session.scalar(
            select(AdminWebauthnCredential).where(
                AdminWebauthnCredential.credential_id == key.credential_id
            )
        )
        count = stored.sign_count + 1 if stored is not None else 1
    headers = {**browser_headers(state.origin, state.epoch), "Authorization": f"Bearer {token}"}
    with operator_settings(console_origin=state.origin, admin_private=state.admin_private):
        async with AsyncClient(
            transport=client._transport, base_url=state.origin, cookies=state.cookies
        ) as http:
            options = await http.post(
                "/admin/auth/step-up/options",
                json={"purpose": purpose, "target": str(target)},
                headers=headers,
            )
            assert options.status_code == 200, options.text
            body = options.json()
            done = await http.post(
                "/admin/auth/step-up/complete",
                json={
                    "challenge_id": body["challenge_id"],
                    "credential": key.assertion(body["options"], origin=state.origin, count=count),
                },
                headers=headers,
            )
            assert done.status_code == 200, done.text
            return done.json()["receipt"]


async def step_up_headers(
    client: Any,
    token: str,
    purpose: str,
    target: Any,
    key: VirtualOperatorAuthenticator | None = None,
) -> dict[str, str]:
    """Bearer plus ONE fresh receipt for exactly this purpose/target (one operation)."""
    receipt = await step_up_receipt(client, token, purpose, target, key)
    return {"Authorization": f"Bearer {token}", "X-Operator-Step-Up": receipt}


async def with_step_up(client: Any, headers: dict[str, str], purpose: str, target: Any) -> dict:
    """``headers`` (a bearer from ``operator_bearer``) plus one fresh receipt for this one
    privileged call. Preserved mutation tests use it per operation."""
    token = headers["Authorization"].removeprefix("Bearer ")
    return {**headers, **(await step_up_headers(client, token, purpose, target))}
