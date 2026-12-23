"""The test client's device half: what a signed-in app does around each request.

A real client keeps its family's keys and seals an ``X-Vault-Grant`` to every request, bound to
that request's bearer, method and path. ``DeviceTransport`` does the same for the shared
``client`` fixtures, so a test that signs up and calls the API runs on the real key path
without saying so. It learns which login a token belongs to from the answers that carry one.

Tests written for the older password sign-in post a password to ``/auth/register`` or
``/auth/login``. The transport runs the OPAQUE ceremony for them instead and answers in the
older shape. The same goes for the password on a sensitive form, a password change and an
invitation. Only the test's request is translated: the server sees the ceremony alone.
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.models.family_key import FamilyKey
from app.security.envelope import (
    decrypt_journal_prose,
    encrypt_journal_prose,
    unwrap_key_from_xwing,
)
from app.security.opaque import b64u_encode, wrap_recovery_v4
from app.security.recovery import generate_recovery_code
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import xwing_keygen_derand

# The keys each family's devices hold in this test, for code that opens a family directly.
_family_devices: dict[uuid.UUID, Device] = {}

_FAMILY_IN_PATH = re.compile(r"/(?:families|units)/([0-9a-f-]{36})(?:/|$)")
# The sensitive forms whose body names the current password, by the field they name it in.
_REAUTH_FORMS = {
    "current_password": re.compile(
        r"/auth/(2fa/(disable|enable|setup)|passkeys/.+|reset-hold|step-up)"
        r"|/families/[^/]+/members/[^/]+/claim-grants|/me/api-tokens"
    ),
    "password": re.compile(
        r"/auth/close-account|/families/[^/]+/(erase|key-change|leave)"
        r"|/families/[^/]+/members/[^/]+(/move-out)?|/family-claims/finish"
        r"|/units(/[^/]+/recovery-phrase)?"
    ),
}
# These still ask for the field, and an account whose password is never sent leaves it empty.
_BLANK_PASSWORD = re.compile(
    r"/auth/(2fa/enable|passkeys/.+)|/families/.*|/units.*|/family-claims.*|/me/api-tokens"
)
_INVITE_STARTS = {"/auth/register-and-accept": "join", "/auth/register-and-graduate": "graduation"}


@dataclass
class Device:
    """One login on one device: its key pair and the family keys it has unwrapped."""

    email: str
    password: str
    user_id: uuid.UUID
    xwing_seed: bytes
    ed_seed: bytes
    vk_journal: bytes = field(default_factory=lambda: os.urandom(32))
    families: dict[uuid.UUID, tuple[int, bytes]] = field(default_factory=dict)

    def bundle(self, family_id: uuid.UUID) -> VaultKeyBundle:
        epoch, vk = self.families[family_id]
        return _HeldBundle(
            family_id=family_id,
            key_epoch=epoch,
            dk_standard=bytearray(vk[:32]),
            priv_vault_seed=bytearray(vk[32:64]),
            dk_private=bytearray(vk[64:96]),
            priv_vault_private_seed=bytearray(vk[96:128]),
        )

    def hold(self, family_id: uuid.UUID, epoch: int, vk: bytes) -> None:
        self.families[family_id] = (epoch, vk)
        _family_devices.setdefault(family_id, self)


class _HeldBundle(VaultKeyBundle):
    """A bundle made for one lookup by ``_Keyring``, never kept."""


class _HeldKeys(dict[uuid.UUID, VaultKeyBundle]):
    """Bundles a test was given, then those its devices hold."""

    def get(self, family_id: uuid.UUID, default: Any = None) -> Any:
        if family_id in self.keys():
            return self[family_id]
        device = _family_devices.get(family_id)
        return default if device is None else device.bundle(family_id)

    def __contains__(self, family_id: object) -> bool:
        return super().__contains__(family_id) or family_id in _family_devices

    def __setitem__(self, family_id: uuid.UUID, bundle: VaultKeyBundle) -> None:
        if isinstance(bundle, _HeldBundle):  # a lookup being put back: look it up again instead
            self.pop(family_id, None)
        else:
            super().__setitem__(family_id, bundle)


class _HeldFamilies(set[uuid.UUID]):
    def __contains__(self, family_id: object) -> bool:
        return super().__contains__(family_id) or family_id in _family_devices


class _Forgetful(set[uuid.UUID]):
    """Keys are checked at every use, because a test may change them in between."""

    def add(self, family_id: uuid.UUID) -> None:
        pass


def hold_keys_in_tests() -> None:
    """Let a test that calls a service directly use the keys its devices hold, as the request
    of a signed-in device would. Requests, background jobs and operator commands start without
    them, as they do in production."""
    from app import cli
    from app.security.grant_context import GrantRequestContext, _grant_ctx
    from app.worker import main as worker

    _grant_ctx.set(
        GrantRequestContext(bundles=_HeldKeys(), installed=_HeldFamilies(), checked=_Forgetful())
    )

    def without_keys(run: Any) -> Any:
        @functools.wraps(run)
        async def start(*args: Any, **kwargs: Any) -> Any:
            token = _grant_ctx.set(None)
            try:
                return await run(*args, **kwargs)
            finally:
                _grant_ctx.reset(token)

        return start

    settings = worker.WorkerSettings
    jobs = {getattr(job, "coroutine", job).__name__ for job in settings.functions}
    jobs |= {job.coroutine.__name__ for job in settings.cron_jobs}
    commands = {
        name
        for name, run in vars(cli).items()
        if inspect.iscoroutinefunction(run) and "args" in inspect.signature(run).parameters
    }
    for module, names in ((worker, jobs), (cli, commands)):
        for name in names & vars(module).keys():
            setattr(module, name, without_keys(getattr(module, name)))


async def provision_family_key(
    session: Any,
    family_id: uuid.UUID,
    *,
    recovery_holder_user_id: uuid.UUID | None = None,
    prepared: Any = None,
) -> tuple[FamilyKey, str]:
    """Give a family a test wrote straight to the database its keys, held by a device of this
    test. Returns the key row and the recovery phrase."""
    from app.config import get_settings
    from app.security import boundary
    from app.security.locks import acquire_family_crypto_lock
    from app.security.rotation import build_tno_family_key

    if get_settings().tno_mode != "enforce":
        return await boundary.provision_family_key(
            session, family_id, recovery_holder_user_id=recovery_holder_user_id, prepared=prepared
        )
    owner_id = recovery_holder_user_id or uuid.uuid4()
    key, _, bundle, phrase = await build_tno_family_key(
        family_id,
        owner_user_id=owner_id,
        owner_pub_kem=None,
        recovery_phrase=prepared.phrase if prepared is not None else None,
    )
    key.recovery_holder_user_id = recovery_holder_user_id
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    session.add(key)
    device = Device(f"{owner_id}@example.com", "", owner_id, os.urandom(32), os.urandom(32))
    vk = (bundle.dk_standard, bundle.priv_vault_seed, bundle.dk_private)
    device.hold(family_id, 1, bytes(b"".join((*vk, bundle.priv_vault_private_seed))))
    bundle.zeroize()
    return key, phrase


def _kept(answer: httpx.Response) -> dict[str, str]:
    """An answer's headers, for one rewritten in the older shape."""
    return {k: v for k, v in answer.headers.items() if k != "content-length"}


def forget_devices() -> None:
    _family_devices.clear()


class DeviceTransport(httpx.ASGITransport):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.logins: dict[str, Device] = {}
        self.tokens: dict[str, Device] = {}
        self.joins: dict[str, tuple[int, dict[str, Any]]] = {}
        self.join: tuple[int, dict[str, Any]] | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        answer = await self._as_a_ceremony(request)
        if answer is None:
            answer = await self._send_sealed(request)
        device = self.tokens.get(self._bearer(request))
        if device is not None and request.url.path.endswith("/journal-entries"):
            return await self._journal(request, answer, device)
        return answer

    async def _journal(
        self, request: httpx.Request, answer: httpx.Response, device: Device
    ) -> httpx.Response:
        """A diary's words are sealed on its author's device, which also opens them again."""
        await answer.aread()
        if answer.status_code == 422 and "client-encrypted" in answer.text:
            body = json.loads(request.content)
            sealed = encrypt_journal_prose(
                device.vk_journal,
                body["text"].strip(),
                author_user_id=device.user_id,
                entry_date_iso=body["entry_date"],
            )
            headers = {
                k: v
                for k, v in request.headers.items()
                if k not in ("content-length", "x-vault-grant")
            }
            answer = await self._send_sealed(
                httpx.Request(
                    request.method,
                    request.url,
                    headers=headers,
                    json={**body, "text": "", "encrypted_text": sealed},
                )
            )
            await answer.aread()
        if answer.status_code != 200:
            return answer
        rows = answer.json()
        for row in rows if isinstance(rows, list) else [rows]:
            if row.get("encrypted_text") and row["author_user_id"] == str(device.user_id):
                row["text"] = decrypt_journal_prose(
                    device.vk_journal,
                    row.pop("encrypted_text"),
                    author_user_id=device.user_id,
                    entry_date_iso=row["entry_date"],
                )
        return httpx.Response(200, json=rows, headers=_kept(answer), request=request)

    async def _as_a_ceremony(self, request: httpx.Request) -> httpx.Response | None:
        """Run the ceremony an older password call stands for; None for any other request."""
        path = request.url.path
        if request.method not in ("POST", "DELETE") or "json" not in request.headers.get(
            "content-type", ""
        ):
            return None
        await request.aread()
        try:
            body = json.loads(request.content)
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        if path in ("/auth/register", "/auth/login"):
            if not {"email", "password"} <= body.keys():
                return None
            return await (self._register if path == "/auth/register" else self._login)(
                request, body
            )
        if path in _INVITE_STARTS and isinstance(body.get("password"), str):
            return await self._start_join(request, body, _INVITE_STARTS[path])
        if path == "/auth/invitations/verify" and isinstance(body.get("password"), str):
            return await self._finish_join(request, body)
        device = self.tokens.get(self._bearer(request))
        if device is None:
            return None
        if path == "/auth/change-password" and {"current_password", "new_password"} <= body.keys():
            return await self._change_password(request, body, device)
        for name, forms in _REAUTH_FORMS.items():
            if isinstance(body.get(name), str) and body[name] and forms.fullmatch(path):
                return await self._prove(request, body, name, device)
        return None

    @staticmethod
    def _bearer(request: httpx.Request) -> str:
        return request.headers.get("authorization", "").removeprefix("Bearer ")

    async def _send_sealed(self, request: httpx.Request) -> httpx.Response:
        token = self._bearer(request)
        device = self.tokens.get(token)
        if device is not None and "x-vault-grant" not in request.headers:
            match = _FAMILY_IN_PATH.search(request.url.path)
            family_id = uuid.UUID(match[1]) if match else next(iter(device.families), None)
            if family_id is not None and family_id not in device.families:
                await self._find_keys(device, family_id)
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

    @staticmethod
    async def _find_keys(device: Device, family_id: uuid.UUID) -> None:
        """Keys this device did not mint itself. Read from the stored wraps, or taken from the
        device that holds them as if its owner had shared them, so that a test sees no request,
        audit row or spent budget it did not ask for. Whether the login may use them is the
        server's to refuse."""
        from sqlalchemy import select

        from app import db
        from app.models.family_key import FamilyMemberKey

        async with db.SessionLocal() as session:
            row = await session.scalar(
                select(FamilyMemberKey)
                .where(
                    FamilyMemberKey.family_id == family_id,
                    FamilyMemberKey.user_id == device.user_id,
                )
                .order_by(FamilyMemberKey.key_epoch.desc())
                .limit(1)
            )
        if row is not None:
            pair = xwing_keygen_derand(device.xwing_seed)
            aad = f"fmk:v3:{family_id}:{device.user_id}:{row.key_epoch}".encode()
            vk = unwrap_key_from_xwing(pair, bytes(row.wrapped_vk), aad=aad)
            device.hold(family_id, row.key_epoch, vk)
        elif (holder := _family_devices.get(family_id)) is not None:
            device.families[family_id] = holder.families[family_id]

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
        older = {**answer, "recovery_code": phrase}
        return httpx.Response(201, json=older, headers=_kept(finished), request=request)

    async def _login(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        from tests.test_tno_account_support import proof_finish, proof_start

        email, password = body["email"], body["password"]
        state = proof_start(password, email)
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/login/start",
            {"email": email, "ke1": b64u_encode(state.ke1)},
        )
        if started.status_code != 200:
            return started
        ke3 = proof_finish(state, started.json()["ke2"])
        rest = {k: v for k, v in body.items() if k not in ("email", "password")}
        finished = await self._call(
            request,
            "POST",
            "/auth/opaque/login/finish",
            {**rest, "ceremony_id": started.json()["ceremony_id"], "ke3": ke3},
        )
        device = self.logins.get(email.lower())
        if finished.status_code == 200 and device is not None:
            self._remember(device, finished.json())
        return finished

    async def _prove(
        self, request: httpx.Request, body: dict[str, Any], name: str, device: Device
    ) -> httpx.Response:
        """Send a sensitive form with a proof of the password in place of the password."""
        from tests.test_tno_account_support import proof_finish, proof_start

        state = proof_start(body[name], device.email)
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/reauth/start",
            {"ke1": b64u_encode(state.ke1)},
            token=self._bearer(request),
        )
        if started.status_code != 200:
            return started
        proof = {
            "opaque_ceremony_id": started.json()["ceremony_id"],
            "opaque_ke3": proof_finish(state, started.json()["ke2"]),
        }
        headers = {k: v for k, v in request.headers.items() if k != "content-length"}
        kept = {k: v for k, v in body.items() if k != name}
        if _BLANK_PASSWORD.fullmatch(request.url.path) and not request.url.path.endswith("-grants"):
            kept[name] = ""
        return await self._send_sealed(
            httpx.Request(request.method, request.url, headers=headers, json={**kept, **proof})
        )

    async def _change_password(
        self, request: httpx.Request, body: dict[str, Any], device: Device
    ) -> httpx.Response:
        from app.security.opaque import oprf_blind
        from tests.test_tno_account_support import new_credential, proof_finish, proof_start

        token, password = self._bearer(request), body["new_password"]
        state = proof_start(body["current_password"], device.email)
        blind, blinded = oprf_blind(password)
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/change-password/start",
            {"ke1": b64u_encode(state.ke1), "blinded_element": b64u_encode(blinded)},
            token=token,
        )
        if started.status_code != 200:
            return started
        start = started.json()
        credential = new_credential(
            password,
            email=device.email,
            user_id=device.user_id,
            blind_scalar=blind,
            evaluated_element=start["evaluated_element"],
            server_public_key=start["server_public_key"],
            user_seeds=(device.xwing_seed, device.ed_seed),
        )["body"]
        rest = {k: v for k, v in body.items() if k not in ("current_password", "new_password")}
        finished = await self._call(
            request,
            "POST",
            "/auth/opaque/change-password/finish",
            {
                **rest,
                "ceremony_id": start["ceremony_id"],
                "ke3": proof_finish(state, start["ke2"]),
                "cred_version": start["cred_version"],
                "opaque_record": credential["opaque_record"],
                "wrapped_user_keys": credential["wrapped_user_keys"],
            },
            token=token,
        )
        if finished.status_code == 200:
            device.password = password
            self._remember(device, finished.json())
        return finished

    async def _start_join(
        self, request: httpx.Request, body: dict[str, Any], kind: str
    ) -> httpx.Response:
        from app.security.opaque import oprf_blind

        password = body["password"]
        blind, blinded = oprf_blind(password)
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/invitations/start",
            {
                **{k: v for k, v in body.items() if k != "password"},
                "kind": kind,
                "blinded_element": b64u_encode(blinded),
                "ceremony_secret": self._join_secret(password),
            },
        )
        if started.status_code == 202:
            self.join = (blind, started.json())
            self.joins[started.json()["challenge_id"]] = self.join
            older = {k: started.json()[k] for k in ("status", "challenge_id")}
            return httpx.Response(202, json=older, headers=_kept(started), request=request)
        return started

    @staticmethod
    def _join_secret(password: str) -> str:
        """The secret a device keeps for its ceremony. Derived from the password, so finishing
        with another password is refused as finishing on another device is."""
        return b64u_encode(hashlib.sha256(password.encode()).digest())

    async def _finish_join(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        from sqlalchemy import select

        from app import db
        from app.models.email_challenge import EmailChallenge
        from tests.test_tno_account_support import new_credential

        password = body["password"]
        kept = self.joins.get(body.get("challenge_id"), self.join)
        if kept is None:
            return await self._send_sealed(request)
        blind, start = kept
        # The invitation shows its address; the test's device reads it from the challenge.
        async with db.SessionLocal() as session:
            email = await session.scalar(
                select(EmailChallenge.email).where(
                    EmailChallenge.id == uuid.UUID(start["challenge_id"])
                )
            )
        email = email or "nobody@example.com"
        credential = new_credential(
            password,
            email=email,
            user_id=start["user_id"],
            blind_scalar=blind,
            evaluated_element=start["evaluated_element"],
            server_public_key=start["server_public_key"],
        )
        finished = await self._call(
            request,
            "POST",
            "/auth/opaque/invitations/finish",
            {
                **{k: v for k, v in body.items() if k != "password"},
                "ceremony_secret": self._join_secret(password),
                "has_secret_key": False,
                **credential["body"],
            },
        )
        if finished.status_code == 201:
            device = Device(
                email,
                password,
                uuid.UUID(start["user_id"]),
                credential["xwing_seed"],
                credential["ed_seed"],
            )
            self.logins[email.lower()] = device
            self._remember(device, finished.json())
        return finished
