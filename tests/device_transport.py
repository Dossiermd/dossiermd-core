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

import base64
import contextlib
import functools
import hashlib
import inspect
import json
import os
import re
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography.exceptions import InvalidTag

from app.models.family_key import FamilyKey
from app.security.envelope import (
    decrypt_journal_prose,
    encrypt_journal_prose,
    unwrap_key_from_xwing,
)
from app.security.opaque import b64u_decode, b64u_encode, wrap_recovery_v4
from app.security.recovery import generate_recovery_code
from app.security.vault_grant import VaultKeyBundle
from app.security.xwing import xwing_decaps, xwing_keygen_derand
from tests.device_sharing import SharingDevice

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
INVITED_NAME = "Named On Joining"  # typed by an invited person whose name is sealed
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
    # A reset waits out its hold: the new password and keys it will switch to.
    staged: tuple[str, bytes, bytes] | None = None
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


def as_own_request() -> None:
    """Give the current task its own request, whose devices hold their keys. Two tasks that share
    one can put back each other's bundle when they overlap; two real requests never share."""
    from app.security.grant_context import GrantRequestContext, _grant_ctx

    _grant_ctx.set(
        GrantRequestContext(bundles=_HeldKeys(), installed=_HeldFamilies(), checked=_Forgetful())
    )


def hold_keys_in_tests() -> None:
    """Let a test that calls a service directly use the keys its devices hold, as the request
    of a signed-in device would. Requests, background jobs and operator commands start without
    them, as they do in production."""
    from app import cli
    from app.api import inbound_webhook
    from app.security.grant_context import _grant_ctx
    from app.services import ai_queue
    from app.services.inbound_mail import receive
    from app.services.inbound_mail.adapters import imap
    from app.worker import main as worker

    as_own_request()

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
    for module, names in (
        (worker, jobs),
        (cli, commands),
        (ai_queue, {"process_next_ai_job"}),
        (receive, {"receive_message"}),
    ):
        for name in names & vars(module).keys():
            setattr(module, name, without_keys(getattr(module, name)))
    # Both importers took the original; every caller must hold the same function.
    for importer in (inbound_webhook, imap):
        importer.receive_message = receive.receive_message  # type: ignore[attr-defined]


async def provision_family_key(
    session: Any,
    family_id: uuid.UUID,
    *,
    recovery_holder_user_id: uuid.UUID | None = None,
    prepared: Any = None,
) -> tuple[FamilyKey, str]:
    """Give a family a test wrote straight to the database its keys, held by a device of this
    test. Returns the key row and the recovery phrase."""
    from app.security.locks import acquire_family_crypto_lock
    from app.security.recovery import prepare_recovery_wrap

    owner_id = recovery_holder_user_id or uuid.uuid4()
    prepared = prepared or await prepare_recovery_wrap(family_id)
    phrase = prepared.phrase
    key = await family_key_on_a_device(prepared, owner_id)
    key.recovery_holder_user_id = recovery_holder_user_id
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    session.add(key)
    return key, phrase


async def family_key_on_a_device(prepared: Any, owner_id: uuid.UUID) -> FamilyKey:
    """A new family's key row, its keys held by a device of this test."""
    from app.security.rotation import build_tno_family_key

    key, _, bundle = await build_tno_family_key(
        prepared, owner_user_id=owner_id, owner_pub_kem=None
    )
    device = Device(f"{owner_id}@example.com", "", owner_id, os.urandom(32), os.urandom(32))
    vk = (bundle.dk_standard, bundle.priv_vault_seed, bundle.dk_private)
    device.hold(prepared.family_id, 1, bytes(b"".join((*vk, bundle.priv_vault_private_seed))))
    bundle.zeroize()
    return key


def _kept(answer: httpx.Response) -> dict[str, str]:
    """An answer's headers, for one rewritten in the older shape."""
    return {k: v for k, v in answer.headers.items() if k != "content-length"}


def open_families_on_the_server(setattr: Any = setattr) -> None:
    """Treat every family of this test like the public demo's: the server can open it with no
    device present. For what only the demo's families can still do without a request."""
    from app.security import boundary

    real_check = boundary._is_demo_only_family
    real_bundle = boundary.deterministic_demo_vault_bundle

    async def is_demo(session: Any, family_id: uuid.UUID) -> bool:
        return family_id in _family_devices or await real_check(session, family_id)

    def bundle(family_id: uuid.UUID, *, key_epoch: int = 1) -> Any:
        device = _family_devices.get(family_id)
        return device.bundle(family_id) if device else real_bundle(family_id, key_epoch=key_epoch)

    setattr(boundary, "_is_demo_only_family", is_demo)
    setattr(boundary, "deterministic_demo_vault_bundle", bundle)


@contextlib.contextmanager
def holding_keys(*families: uuid.UUID | str) -> Iterator[None]:
    """Run service code as a request that carries these families' keys."""
    from app.security.grant_context import with_vault_bundle

    with contextlib.ExitStack() as stack:
        for family in families:
            family_id = uuid.UUID(str(family))
            stack.enter_context(with_vault_bundle(_family_devices[family_id].bundle(family_id)))
        yield


def forget_devices() -> None:
    _family_devices.clear()


class DeviceTransport(SharingDevice, httpx.ASGITransport):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.logins: dict[str, Device] = {}
        self.joins: dict[str, tuple[int, dict[str, Any]]] = {}
        self.join: tuple[int, dict[str, Any]] | None = None
        self.sign_ups: dict[str, tuple[int, dict[str, Any], str]] = {}
        self.links: dict[str, str] = {}  # an opened handle, and the token it came from
        self.link_keys: dict[str, str] = {}  # a graduation link's token, and its key

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/capabilities/open":
            return await self._open_link(request)
        if (key := self.link_keys.get(self._handle_link(request))) and (
            "x-graduation-key" not in request.headers
        ):
            request.headers["x-graduation-key"] = key
        for own_work in (self._share, self._read_as_recipient):
            if (done := await own_work(request)) is not None:
                return done
        answer = await self._as_a_ceremony(request)
        if answer is None:
            answer = await self._send_sealed(request)
        if request.url.path.endswith(("/graduation-invite", "/resend")) and answer.is_success:
            await answer.aread()
            made = answer.json()
            if made.get("link_key"):
                self.link_keys[made["token"]] = made["link_key"]
        device = self._device(request)
        if device is not None and request.url.path.endswith("/journal-entries"):
            return await self._journal(request, answer, device)
        if device is not None and "break-glass" in request.url.path:
            answer = await self._grant_saved(request, answer, device)
            return await self._released(request, answer, device)
        return answer

    def _handle_link(self, request: httpx.Request) -> str:
        return self.links.get(request.headers.get("x-capability-handle", ""), "")

    async def _open_link(self, request: httpx.Request) -> httpx.Response:
        """Open a link as its page does: a graduation's key stays on the page, and goes with the
        requests made through the handle."""
        await request.aread()
        try:
            link = str(json.loads(request.content)["token"])
        except (KeyError, TypeError, ValueError):
            return await self._send_sealed(request)
        answer = await self._send_sealed(request)
        if answer.status_code == 200:
            await answer.aread()
            self.links[answer.json()["handle"]] = link
        return await self._opened(request, answer)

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
                place=(request.url.path.split("/families/")[1].split("/")[0], body["member_id"]),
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
                try:
                    row["text"] = decrypt_journal_prose(
                        device.vk_journal,
                        row["encrypted_text"],
                        author_user_id=device.user_id,
                        entry_date_iso=row["entry_date"],
                    )
                except InvalidTag:
                    continue  # words the test sealed itself, under a key of its own
        return httpx.Response(200, json=rows, headers=_kept(answer), request=request)

    async def _as_a_ceremony(self, request: httpx.Request) -> httpx.Response | None:
        """Run the ceremony an older password call stands for; None for any other request."""
        path = request.url.path
        if request.method not in ("POST", "DELETE") or "json" not in request.headers.get(
            "content-type", ""
        ):
            return None
        if not isinstance(request.stream, httpx.ByteStream):
            return None  # a test of the raw body, which the server must cut off by itself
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
        if path == "/auth/register/verify" and {"email", "code", "password"} <= body.keys():
            return await self._finish_sign_up(request, body)
        if path in _INVITE_STARTS and isinstance(body.get("password"), str):
            return await self._start_join(request, body, _INVITE_STARTS[path])
        if path == "/auth/invitations/verify" and isinstance(body.get("password"), str):
            return await self._finish_join(request, body)
        if path == "/capabilities/reset/confirm" and isinstance(body.get("new_password"), str):
            token = self._handle_link(request)
            device = self._device_named(token)
            if device is None:
                return None
            # The page asks for the address the link was mailed to: the account's current one.
            from app.db import SessionLocal
            from app.models.user import User

            async with SessionLocal() as session:
                user = await session.get(User, device.user_id)
            return await self._reset(
                request, body["new_password"], user.email, {"reset_token": token}
            )
        if path == "/auth/recover-account" and {"email", "new_password"} <= body.keys():
            return await self._reset(
                request,
                body["new_password"],
                body["email"],
                {"recovery_phrase": body.get("recovery_code", "")},
            )
        device = self._device(request)
        if device is None:
            return None
        if path == "/auth/change-password" and {"current_password", "new_password"} <= body.keys():
            return await self._change_password(request, body, device)
        if path == "/auth/change-email" and body.get("current_password") and body.get("new_email"):
            return await self._change_email(request, body, device)
        for name, forms in _REAUTH_FORMS.items():
            if isinstance(body.get(name), str) and body[name] and forms.fullmatch(path):
                return await self._prove(request, body, name, device)
        return None

    def _device(self, request: httpx.Request) -> Device | None:
        """The device of the login a session token names, however the token was issued."""
        return self._device_named(self._bearer(request))

    def _device_named(self, token: str) -> Device | None:
        try:
            claims = token.split(".")[1]
            subject = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["sub"]
        except (IndexError, KeyError, TypeError, ValueError):
            return None  # no session: signed out, an API token or a made-up one
        return self._device_with(subject)

    def _device_with(self, user_id: str) -> Device | None:
        return next((d for d in self.logins.values() if str(d.user_id) == user_id), None)

    @staticmethod
    def _bearer(request: httpx.Request) -> str:
        return request.headers.get("authorization", "")[len("Bearer ") :]

    async def _send_sealed(self, request: httpx.Request) -> httpx.Response:
        device = self._device(request)
        if device is not None and "x-vault-grant" not in request.headers:
            match = _FAMILY_IN_PATH.search(request.url.path)  # the apps send keys on these
            family_id = (
                uuid.UUID(match[1])
                if match
                else await self._named_family(request, device) or await self._linked_family(request)
            )
            if family_id is not None and family_id not in device.families:
                await self._find_keys(device, family_id)
            if family_id in device.families:
                request.headers["x-vault-grant"] = self._grant(request, device, family_id)
        return await super().handle_async_request(request)

    @staticmethod
    async def _named_family(request: httpx.Request, device: Device) -> uuid.UUID | None:
        """The family a request names outside its path. The apps send its keys with a new API key
        or AI assistant connection, which keeps a copy, and with a dictated clip, whose hints
        the server checks. A token test that names none means the login's first."""
        path = request.url.path
        if path == "/voice/transcribe" and "family_id" in request.url.params:
            return uuid.UUID(request.url.params["family_id"])  # the web app names it in the query
        if request.method != "POST" or not (
            path in ("/me/api-tokens", "/me/mcp/tokens") or path.startswith("/me/mcp/authorize/")
        ):
            return None
        from sqlalchemy import select

        from app import db
        from app.models.family import Membership

        with contextlib.suppress(KeyError, TypeError, ValueError):
            return uuid.UUID(json.loads(await request.aread())["family_id"])
        async with db.SessionLocal() as session:
            return await session.scalar(
                select(Membership.family_id)
                .where(Membership.user_id == device.user_id)
                .order_by(Membership.created_at, Membership.id)
                .limit(1)
            )

    @staticmethod
    async def _linked_family(request: httpx.Request) -> uuid.UUID | None:
        """The family of the person a link names. Offering and confirming a link still open that
        person's name, with keys no app sends there, so the apps can't link two such families."""
        if request.method != "POST" or not re.search(r"/links(/|$)", request.url.path):
            return None
        from app import db
        from app.models.family import FamilyMember

        member_id = json.loads(await request.aread() or b"{}").get("member_id")
        async with db.SessionLocal() as session:
            member = await session.get(FamilyMember, uuid.UUID(member_id)) if member_id else None
            return member.family_id if member else None

    @staticmethod
    def _grant(request: httpx.Request, device: Device, family_id: uuid.UUID) -> str:
        from app.security.grant_context import EPOCH_STORE
        from app.security.vault_grant import seal_vault_grant

        bundle = device.bundle(family_id)
        if request.url.path.endswith("/prepare") and not request.extensions.get("private_records"):
            # A copy for someone else carries private items only where its owner chose that.
            bundle.dk_private = bundle.priv_vault_private_seed = None
        return seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=bundle,
            bearer_token=DeviceTransport._bearer(request),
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

    # --- the older password calls, run as ceremonies ---------------------------------------

    async def _register(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        from app.security.opaque import oprf_blind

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
        if start["verification_required"]:
            self.sign_ups[email.lower()] = (blind, start, password)
            older = {"status": "verification_sent"}
            return httpx.Response(202, json=older, headers=_kept(started), request=request)
        return await self._create_account(request, email, password, blind, start)

    async def _finish_sign_up(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        """The mailed code, typed on the device that started the sign-up."""
        pending = self.sign_ups.get(body["email"].lower())
        if pending is None or pending[2] != body["password"]:
            return await self._send_sealed(request)
        blind, start, password = pending
        return await self._create_account(
            request, body["email"], password, blind, start, email_code=body["code"]
        )

    async def _create_account(
        self,
        request: httpx.Request,
        email: str,
        password: str,
        blind: int,
        start: dict[str, Any],
        **sent: Any,
    ) -> httpx.Response:
        from tests.test_tno_account_support import register_finish_body

        finish, kept = register_finish_body(start, blind, email=email, password=password)
        phrase = generate_recovery_code()
        _salt, wrapped = wrap_recovery_v4(start["family_id"], phrase, kept["vk"])
        finish["recovery_wrapped"] = b64u_encode(wrapped)
        finished = await self._call(
            request, "POST", "/auth/opaque/register/finish", {**finish, **sent}
        )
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
        older = {**finished.json(), "recovery_code": phrase}
        return httpx.Response(201, json=older, headers=_kept(finished), request=request)

    async def _login(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        from tests.test_tno_account_support import proof_finish, proof_start

        email, password = body["email"], body["password"]
        state = proof_start(password, email)
        # A mailed code's grant goes with the first step, the one the account's wait holds back.
        grant = {k: body[k] for k in ("preauth_nonce", "attempt_grant") if k in body}
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/login/start",
            {"email": email, "ke1": b64u_encode(state.ke1), **grant},
        )
        if started.status_code != 200:
            return started
        ke3 = proof_finish(state, started.json()["ke2"])
        rest = {k: v for k, v in body.items() if k not in ("email", "password", *grant)}
        finished = await self._call(
            request,
            "POST",
            "/auth/opaque/login/finish",
            {**rest, "ceremony_id": started.json()["ceremony_id"], "ke3": ke3},
        )
        device = self.logins.get(email.lower())
        if (
            finished.status_code == 200
            and device
            and device.staged
            and device.staged[0] == password
        ):
            device.password, device.xwing_seed, device.ed_seed = device.staged
            device.staged = None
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
        return finished

    async def _reset(
        self, request: httpx.Request, password: str, email: str, proof: dict[str, str]
    ) -> httpx.Response:
        """A new password, proved by a mailed link (which waits) or the recovery phrase (which
        applies now), on the device that still holds the login's keys."""
        from app.security.opaque import oprf_blind
        from tests.test_tno_account_reset import _possession_proof
        from tests.test_tno_account_support import new_credential, wrap_family_key

        blind, blinded = oprf_blind(password)
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/reset/start",
            {
                "email": email,
                "blinded_element": b64u_encode(blinded),
                **proof,
            },
        )
        if started.status_code != 200:
            return started
        start = started.json()
        email = email.strip().lower()
        device = self._device_with(start["user_id"])
        credential = new_credential(
            password,
            email=email,
            user_id=device.user_id,
            blind_scalar=blind,
            evaluated_element=start["evaluated_element"],
            server_public_key=start["server_public_key"],
        )
        family_keys = []
        for family in start["families"]:
            family_id = uuid.UUID(family["family_id"])
            if family_id not in device.families:
                await self._find_keys(device, family_id)
            if family_id not in device.families or family["possession_challenge"] is None:
                continue
            epoch, vk = device.families[family_id]
            wrapped, signature = wrap_family_key(
                credential, family_id=family_id, user_id=device.user_id, vk=vk, key_epoch=epoch
            )
            shared = xwing_decaps(b64u_decode(family["possession_challenge"]), vk[32:64])
            family_keys.append(
                {
                    "family_id": family["family_id"],
                    "key_epoch": epoch,
                    "wrapped_vk": b64u_encode(wrapped),
                    "signature": b64u_encode(signature),
                    "possession_proof": _possession_proof(
                        shared,
                        family_id=family["family_id"],
                        user_id=str(device.user_id),
                        epoch=epoch,
                        kem=credential["kem_public"],
                        wrapped=wrapped,
                    ),
                }
            )
        finished = await self._call(
            request,
            "POST",
            "/auth/opaque/reset/finish",
            {
                "ceremony_id": start["ceremony_id"],
                "email": email,
                "cred_version": start["cred_version"],
                "has_secret_key": False,
                **credential["body"],
                "family_keys": family_keys,
                # The finish repeats a link's token, never the phrase.
                **{k: v for k, v in proof.items() if k == "reset_token"},
            },
        )
        if finished.status_code != 200:
            return finished
        device.staged = (password, credential["xwing_seed"], credential["ed_seed"])
        device.email = email
        self.logins[email] = device
        if not finished.json()["held"]:
            return httpx.Response(204, headers=_kept(finished), request=request)
        return httpx.Response(202, json=finished.json(), headers=_kept(finished), request=request)

    async def _change_email(
        self, request: httpx.Request, body: dict[str, Any], device: Device
    ) -> httpx.Response:
        """The sign-in record proves the address, so the device rebuilds it under the new one."""
        from app.security.opaque import oprf_blind
        from tests.test_tno_account_support import new_credential, proof_finish, proof_start

        password, new_email = body["current_password"], body["new_email"].strip().lower()
        state = proof_start(password, device.email)
        blind, blinded = oprf_blind(password)
        started = await self._call(
            request,
            "POST",
            "/auth/opaque/reauth/start",
            {"ke1": b64u_encode(state.ke1), "blinded_element": b64u_encode(blinded)},
            token=self._bearer(request),
        )
        if started.status_code != 200:
            return started
        start = started.json()
        credential = new_credential(
            password,
            email=new_email,
            user_id=device.user_id,
            blind_scalar=blind,
            evaluated_element=start["evaluated_element"],
            server_public_key=start["server_public_key"],
            user_seeds=(device.xwing_seed, device.ed_seed),
        )["body"]
        changed = await self._call(
            request,
            "POST",
            "/auth/change-email",
            {
                **body,
                "current_password": "",
                "opaque_ceremony_id": start["ceremony_id"],
                "opaque_ke3": proof_finish(state, start["ke2"]),
                "opaque_rebind": {
                    "cred_version": start["cred_version"],
                    "opaque_record": credential["opaque_record"],
                    "wrapped_user_keys": credential["wrapped_user_keys"],
                },
            },
            token=self._bearer(request),
        )
        if changed.status_code == 204:
            device.email = new_email
            self.logins[new_email] = device
        elif changed.status_code == 202:
            self.logins[new_email] = device
        return changed

    async def _start_join(
        self, request: httpx.Request, body: dict[str, Any], kind: str
    ) -> httpx.Response:
        from app.security.opaque import oprf_blind

        password = body["password"]
        blind, blinded = oprf_blind(password)
        start_body = {
            **{k: v for k, v in body.items() if k != "password"},
            "kind": kind,
            "blinded_element": b64u_encode(blinded),
            "ceremony_secret": self._join_secret(password),
        }
        path = "/auth/opaque/invitations/start"
        started = await self._call(request, "POST", path, start_body)
        if (
            started.status_code == 422
            and "display_name" not in body
            and "a name is required" in (await started.aread()).decode()
        ):
            # Only the family's devices can read the invited person's name, so the page asks.
            named = {**start_body, "display_name": INVITED_NAME}
            started = await self._call(request, "POST", path, named)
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

    async def join_credential(self, challenge_id: str, password: str) -> tuple[str, dict[str, Any]]:
        """The address of a started join, and the login its device builds for it."""
        from sqlalchemy import select

        from app import db
        from app.models.email_challenge import EmailChallenge
        from tests.test_tno_account_support import new_credential

        blind, start = self.joins[challenge_id]
        # The invitation shows its address; the test's device reads it from the challenge.
        async with db.SessionLocal() as session:
            email = await session.scalar(
                select(EmailChallenge.email).where(EmailChallenge.id == uuid.UUID(challenge_id))
            )
        email = email or "nobody@example.com"
        return email, new_credential(
            password,
            email=email,
            user_id=start["user_id"],
            blind_scalar=blind,
            evaluated_element=start["evaluated_element"],
            server_public_key=start["server_public_key"],
        )

    async def _finish_join(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        password = body["password"]
        kept = self.joins.get(body.get("challenge_id"), self.join)
        if kept is None:
            return await self._send_sealed(request)
        start = kept[1]
        email, credential = await self.join_credential(start["challenge_id"], password)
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
            self.logins[email.lower()] = Device(
                email,
                password,
                uuid.UUID(start["user_id"]),
                credential["xwing_seed"],
                credential["ed_seed"],
            )
        return finished
