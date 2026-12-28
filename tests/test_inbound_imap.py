# tests/test_inbound_imap.py

"""The self-host Email-in entry point: polling the operator's own IMAP mailbox.

A fake IMAP4_SSL stands in for the server. The rules pinned here are the ones that lose mail
if broken: a message leaves the mailbox ONLY after the core has handled it, a failure leaves
it UNSEEN for the next poll (BODY.PEEK, never RFC822), and a broken server backs off instead
of hammering it every minute.
"""

from __future__ import annotations

import asyncio
import imaplib
import logging
import ssl
import threading
from email.message import EmailMessage

import pytest
from sqlalchemy import select

from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import InboundMessage, InboundVia
from app.services.inbound_mail.adapters import imap as imap_adapter
from app.services.inbound_mail.adapters.imap import (
    BACKOFF_KEY,
    poll_imap_once,
    recipients_from_headers,
)
from tests.test_inbound_foundation import FakeRedis as BaseFakeRedis
from tests.test_inbound_foundation import auth_header as _auth
from tests.test_inbound_foundation import consent_body, register

_ENV = {
    "DM_INBOUND_ADDRESS_DOMAIN": "example.com",
    "DM_INBOUND_LOCAL_PREFIX": "health+",
    "DM_DEPLOYMENT_REGION": "eu",
    "DM_INBOUND_PROCESSOR_ID": "operator-imap",
    "DM_INBOUND_PROCESSING_REGION": "local",
    "DM_INBOUND_PROVIDER_RETENTION_DAYS": "0",
    "DM_INBOUND_PROCESSOR_POLICY_VERSION": "2026-10-19-operator-imap-v1",
    "DM_INBOUND_PROCESSOR_ROUTE_ID": "imap:synthetic-v1",
    "DM_INBOUND_PROCESSOR_PRIVACY_URL": "https://example.test/privacy/email-in",
    "DM_INBOUND_PROCESSOR_DISCLOSURE": "Synthetic local IMAP processing policy.",
    "DM_INBOUND_IMAP_HOST": "imap.example.com",
    "DM_INBOUND_IMAP_USER": "health@example.com",
    "DM_INBOUND_IMAP_PASSWORD": "app-password",
}
_EXTRA = ("DM_INBOUND_IMAP_AFTER",)


class FakeRedis(BaseFakeRedis):
    """The shared FakeRedis (incr / expire / enqueue_job) plus the lock and back-off calls the
    IMAP poller makes; `ttl` records what each key was given."""

    def __init__(self) -> None:
        super().__init__()
        self.ttl: dict[str, int | None] = {}

    async def exists(self, key):
        return int(key in self.store)

    async def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    async def expire(self, key, seconds, *, nx=False):
        if key not in self.store or (nx and self.ttl.get(key) is not None):
            return False
        self.ttl[key] = seconds
        return True

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        self.ttl[key] = ex
        return True

    async def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
            self.ttl.pop(key, None)
        return len(keys)

    async def eval(self, script, numkeys, key, token, *args):
        assert numkeys == 1
        if self.store.get(key) != token:
            return 0
        if args:
            self.ttl[key] = int(args[0])
        else:
            self.store.pop(key, None)
        return 1


def _fake_imap(
    mailbox: dict[bytes, bytes],
    *,
    fail_login: bool = False,
    capabilities=("IMAP4REV1", "UIDPLUS"),
    authenticated_capabilities=None,
    failures=None,
    deleted=(),
    sizes=None,
):
    state = {
        "log": [],
        "instances": 0,
        "deleted": set(deleted),
        "copied": [],
        "contexts": [],
        "unseen": set(mailbox) - set(deleted),
        "removed": [],
        "closed": False,
        "seen": set(),
    }
    failures = failures or {}

    class FakeIMAP:
        def __init__(self, host, port, **kwargs):
            self.capabilities = capabilities
            state["instances"] += 1
            state["log"].append(("connect", host, port))
            state["contexts"].append(kwargs["ssl_context"])
            assert kwargs["timeout"] == 30

        def login(self, user, password):
            if fail_login:
                raise OSError("connection refused")
            state["log"].append(("login", user))
            return failures.get("LOGIN", "OK"), [b"logged in"]

        def select(self, mailbox_name):
            state["log"].append(("select", mailbox_name))
            return failures.get("SELECT", "OK"), [str(len(mailbox)).encode()]

        def capability(self):
            state["log"].append(("capability",))
            caps = authenticated_capabilities or capabilities
            return failures.get("CAPABILITY", "OK"), [" ".join(caps).encode("ascii")]

        def uid(self, command, *args):
            state["log"].append(("uid", command.upper(), *args))
            cmd = command.upper()
            status = failures.get((cmd, args[0]), failures.get(cmd, "OK"))
            if status != "OK":
                return status, [b"fake sensitive server response"]
            if cmd == "SEARCH":
                if args[1] == "UID":
                    return "OK", [args[2] if args[2] in mailbox else b""]
                assert args == (None, "UNSEEN")
                return "OK", [b" ".join(sorted(state["unseen"] & set(mailbox)))]
            if cmd == "FETCH":
                if args[1] == "(UID RFC822.SIZE)":
                    return "OK", [
                        b"1 (UID %s RFC822.SIZE %d)"
                        % (uid, (sizes or {}).get(uid, len(mailbox[uid])))
                        for uid in args[0].split(b",")
                    ]
                assert args[1] == "(BODY.PEEK[])"
                uid = args[0]
                raw = mailbox[uid]
                return "OK", [(b"%s (UID %s BODY[] {%d}" % (uid, uid, len(raw)), raw), b")"]
            if cmd == "STORE":
                if args[2] == "(\\Seen)":
                    state["seen"].add(args[0])
                    state["unseen"].discard(args[0])
                else:
                    assert args[2] == "(\\Deleted)"
                    state["deleted"].add(args[0])
                return "OK", [b""]
            if cmd == "COPY":
                state["copied"].append((args[0], args[1]))
                return "OK", [b""]
            if cmd == "EXPUNGE":
                assert len(args) == 1  # scoped to handled UID(s), never the whole mailbox
                for uid in args[0].split(b","):
                    if uid in state["deleted"] and uid in mailbox:
                        mailbox.pop(uid)
                        state["removed"].append(uid)
                return "OK", [b"1"]
            if cmd == "MOVE":
                assert "MOVE" in self.capabilities
                if args[0] in mailbox:
                    mailbox.pop(args[0])
                    state["removed"].append(args[0])
                    state["copied"].append((args[0], args[1]))
                return "OK", [b"1"]
            raise AssertionError(f"unexpected UID {cmd}")

        def expunge(self):
            raise AssertionError("mailbox-wide EXPUNGE risks unhandled mail")

        def logout(self):
            state["log"].append(("logout",))
            if "LOGOUT" in failures:
                raise OSError("fake sensitive logout response")
            self.shutdown()
            return "BYE", [b""]

        def shutdown(self):
            state["closed"] = True

    return FakeIMAP, state


@pytest.fixture
def imap_env(monkeypatch):
    from app.config import get_settings

    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)

    class QuietSender:
        async def send(self, **kwargs):
            return None

    # Never print the confirmation capability during fixture setup.
    monkeypatch.setattr("app.services.email.get_email_sender", QuietSender)
    get_settings.cache_clear()
    yield
    for key in (*_ENV, *_EXTRA):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()


async def _address(client, email: str) -> str:
    import app.db as _db

    async with _db.SessionLocal() as session:
        exists = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        ).scalar_one_or_none()
        if exists is None:
            session.add(
                FeatureFlag(key="email_in", description="on", default_enabled=True, rules={})
            )
            await session.commit()
    token = (await register(client, email))["token"]  # the shared helper
    on = await client.post(
        "/me/inbound-address", json=await consent_body(client, token), headers=_auth(token)
    )
    assert on.status_code in (200, 201), on.text
    address = on.json()["address"]
    assert address.startswith("health+") and address.endswith("@example.com")
    return address


def _raw(*, delivered_to: str, to: str = "health@example.com", msg_id: str = "<i-1@x>") -> bytes:
    m = EmailMessage()
    m["Delivered-To"] = delivered_to
    m["From"] = "Maya <maya@example.org>"
    m["To"] = to
    m["Subject"] = "Letter from the clinic"
    m["Message-ID"] = msg_id
    m.set_content("Please see the attached letter.")
    return m.as_bytes()


async def _messages() -> list[InboundMessage]:
    import app.db as _db

    async with _db.SessionLocal() as session:
        return list((await session.execute(select(InboundMessage))).scalars())


async def _poll(redis=None) -> int:
    import app.db as _db

    return await poll_imap_once(_db.SessionLocal, redis)


def test_recipients_come_from_delivery_headers_first():
    m = EmailMessage()
    m["Delivered-To"] = "Health+Maya-abc@Example.com"
    m["X-Original-To"] = "health+maya-abc@example.com"
    m["To"] = "Family <family@lists.example>, health@example.com"
    m["Cc"] = "leo@example.net"
    m.set_content("x")
    assert recipients_from_headers(m.as_bytes()) == [
        "health+maya-abc@example.com",
        "family@lists.example",
        "health@example.com",
        "leo@example.net",
    ]


@pytest.mark.asyncio
async def test_the_cron_is_registered_and_a_noop_when_unconfigured(client, monkeypatch):
    from app.worker.main import WorkerSettings, inbound_imap_poll

    names = {getattr(job.coroutine, "__name__", "") for job in WorkerSettings.cron_jobs}
    assert "inbound_imap_poll" in names
    fake, state = _fake_imap({})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await inbound_imap_poll({}) == 0
    assert state["instances"] == 0


@pytest.mark.asyncio
async def test_unseen_mail_is_stored_then_deleted(client, imap_env, monkeypatch):
    address = await _address(client, "maya@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 1
    [msg] = await _messages()
    assert msg.via == InboundVia.imap
    assert mailbox == {}  # expunged
    assert ("select", '"INBOX"') in state["log"]
    assert ("uid", "FETCH", b"7", "(BODY.PEEK[])") in state["log"]
    assert ("uid", "STORE", b"7", "+FLAGS", "(\\Deleted)") in state["log"]
    assert ("uid", "EXPUNGE", b"7") in state["log"]
    assert state["log"][-1] == ("logout",)
    context = state["contexts"][0]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


@pytest.mark.asyncio
async def test_a_failed_ingest_leaves_the_message_unseen_and_backs_off(
    client, imap_env, monkeypatch
):
    address = await _address(client, "fail@example.org")
    mailbox = {b"3": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)

    async def boom(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(imap_adapter, "receive_message", boom)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert b"3" in mailbox  # still there, still unseen (PEEK)
    assert not any(entry[:2] == ("uid", "STORE") for entry in state["log"])
    assert redis.ttl[BACKOFF_KEY] == 60


@pytest.mark.asyncio
async def test_a_busy_key_service_leaves_the_message_unseen_for_the_next_poll(
    client, imap_env, monkeypatch, armed_kms
):
    """A refused family unwrap is a failed ingest (unseen, backoff), never a removal;
    the next poll stores it once."""
    address = await _address(client, "kms-busy@example.org")
    mailbox = {b"5": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    armed_kms.armed = True
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert b"5" in mailbox
    assert not any(entry[:2] == ("uid", "STORE") for entry in state["log"])
    assert redis.ttl[BACKOFF_KEY] == 60
    assert await _messages() == []
    armed_kms.armed = False
    assert await _poll() == 1
    assert len(await _messages()) == 1


@pytest.mark.asyncio
async def test_an_unknown_address_is_still_removed(client, imap_env, monkeypatch):
    await _address(client, "known@example.org")
    mailbox = {b"9": _raw(delivered_to="health+nobody-zzzzzzzzzzzz@example.com")}
    fake, _state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 1
    assert mailbox == {}
    assert await _messages() == []


@pytest.mark.asyncio
async def test_move_mode_uses_one_native_move(client, imap_env, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("DM_INBOUND_IMAP_AFTER", "move:Processed Mail")
    get_settings.cache_clear()
    address = await _address(client, "move@example.org")
    mailbox = {b"5": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox, capabilities=("UIDPLUS", "MOVE"))
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 1
    assert state["copied"] == [(b"5", '"Processed Mail"')]
    assert mailbox == {}
    assert [entry for entry in state["log"] if entry[:2] == ("uid", "MOVE")] == [
        ("uid", "MOVE", b"5", '"Processed Mail"')
    ]
    assert not any(entry[:2] == ("uid", "COPY") for entry in state["log"])


@pytest.mark.asyncio
async def test_a_broken_server_backs_off(client, imap_env, monkeypatch):
    fake, state = _fake_imap({}, fail_login=True)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert redis.ttl[BACKOFF_KEY] == 60
    assert await _poll(redis) == 0  # skipped while backing off — no new connection
    assert state["instances"] == 1
    await redis.delete(BACKOFF_KEY)
    assert await _poll(redis) == 0
    assert redis.ttl[BACKOFF_KEY] == 120  # second consecutive failure doubles


@pytest.mark.asyncio
async def test_a_held_lock_skips_the_poll(client, imap_env, monkeypatch):
    fake, state = _fake_imap({})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    await redis.set(imap_adapter.LOCK_KEY, "1", nx=True, ex=300)
    assert await _poll(redis) == 0
    assert state["instances"] == 0


def test_imaplib_is_the_real_module():
    # The adapter must go through imaplib.IMAP4_SSL (what the fakes above replace).
    assert imap_adapter.imaplib is imaplib


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["LOGIN", "SELECT", "CAPABILITY", "SEARCH", "FETCH"])
async def test_non_ok_read_commands_keep_mail_and_back_off(client, imap_env, monkeypatch, command):
    address = await _address(client, "read-failure@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox, failures={command: "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert b"7" in mailbox and not state["removed"]
    assert await _messages() == []
    assert redis.ttl[BACKOFF_KEY] == 60
    assert state["log"][-1] == ("logout",)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["STORE", "EXPUNGE", "MOVE"])
async def test_non_ok_cleanup_is_not_counted_as_removed(client, imap_env, monkeypatch, command):
    from app.config import get_settings

    if command == "MOVE":
        monkeypatch.setenv("DM_INBOUND_IMAP_AFTER", "move:Processed Mail")
        get_settings.cache_clear()
    caps = ("IMAP4REV1", "UIDPLUS", "MOVE") if command == "MOVE" else ("UIDPLUS",)
    address = await _address(client, "cleanup-failure@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox, capabilities=caps, failures={command: "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert len(await _messages()) == 1  # receive committed; cleanup failed
    assert b"7" in mailbox and not state["removed"]
    assert redis.ttl[BACKOFF_KEY] == 60
    if command == "STORE":
        assert not any(entry[:2] == ("uid", "EXPUNGE") for entry in state["log"])


@pytest.mark.asyncio
async def test_partial_cleanup_counts_only_confirmed_removals(client, imap_env, monkeypatch):
    address = await _address(client, "partial@example.org")
    mailbox = {
        b"1": _raw(delivered_to=address, msg_id="<partial-1@x>"),
        b"2": _raw(delivered_to=address, msg_id="<partial-2@x>"),
    }
    fake, state = _fake_imap(mailbox, failures={("EXPUNGE", b"2"): "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    assert await _poll(redis) == 1
    assert len(await _messages()) == 2
    assert state["removed"] == [b"1"] and set(mailbox) == {b"2"}
    assert redis.ttl[BACKOFF_KEY] == 60


@pytest.mark.asyncio
async def test_cleanup_does_not_expunge_preexisting_deleted_mail(client, imap_env, monkeypatch):
    address = await _address(client, "scoped@example.org")
    mailbox = {b"1": _raw(delivered_to=address), b"99": b"unhandled"}
    fake, state = _fake_imap(mailbox, deleted=[b"99"])
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 1
    assert mailbox == {b"99": b"unhandled"} and state["removed"] == [b"1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", ["", " "])
async def test_uid_move_works_without_uidplus(client, imap_env, monkeypatch, padding):
    from app.config import get_settings

    monkeypatch.setenv("DM_INBOUND_IMAP_AFTER", f'{padding}move:Processed "Mail"{padding}')
    get_settings.cache_clear()
    address = await _address(client, "uidmove@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox, capabilities=("MOVE",))
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 1
    assert mailbox == {}
    assert state["copied"] == [(b"7", '"Processed \\"Mail\\""')]
    assert not state["deleted"]
    assert not any(entry[:2] == ("uid", "COPY") for entry in state["log"])


@pytest.mark.asyncio
async def test_unsupported_safe_cleanup_keeps_mail_and_backs_off(client, imap_env, monkeypatch):
    address = await _address(client, "old-server@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox, capabilities=("IMAP4REV1",))
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert set(mailbox) == {b"7"} and not state["deleted"]
    assert redis.ttl[BACKOFF_KEY] == 60


@pytest.mark.asyncio
async def test_cleanup_waits_for_the_committed_receive(client, imap_env, monkeypatch):
    address = await _address(client, "commit-order@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    real_receive = imap_adapter.receive_message

    async def receive(*args, **kwargs):
        assert not state["removed"] and not state["deleted"]
        result = await real_receive(*args, **kwargs)
        assert len(await _messages()) == 1
        state["log"].append(("committed",))
        return result

    monkeypatch.setattr(imap_adapter, "receive_message", receive)
    assert await _poll() == 1
    assert state["log"].index(("committed",)) < state["log"].index(
        ("uid", "STORE", b"7", "+FLAGS", "(\\Deleted)")
    )
    assert state["instances"] == 1  # keep the selected mailbox's UID namespace


@pytest.mark.asyncio
async def test_cleanup_retry_deduplicates_an_already_committed_message(
    client, imap_env, monkeypatch
):
    address = await _address(client, "retry@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    failures = {"EXPUNGE": "NO"}
    fake, state = _fake_imap(mailbox, failures=failures)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 0
    assert len(await _messages()) == 1
    failures.clear()
    assert await _poll() == 1
    assert len(await _messages()) == 1 and not mailbox


@pytest.mark.asyncio
async def test_a_replacement_lock_survives_and_stops_cleanup(client, imap_env, monkeypatch):
    address = await _address(client, "replacement@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    real_receive = imap_adapter.receive_message

    async def receive(*args, **kwargs):
        result = await real_receive(*args, **kwargs)
        redis.store[imap_adapter.LOCK_KEY] = "replacement-poller"
        return result

    monkeypatch.setattr(imap_adapter, "receive_message", receive)
    assert await _poll(redis) == 0
    assert redis.store[imap_adapter.LOCK_KEY] == "replacement-poller"
    assert set(mailbox) == {b"7"} and not state["deleted"]


@pytest.mark.asyncio
async def test_the_lease_is_renewed_during_slow_receive(client, imap_env, monkeypatch):
    address = await _address(client, "renew@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    monkeypatch.setattr(imap_adapter, "_LOCK_RENEW_SECONDS", 0.01)
    real_receive = imap_adapter.receive_message
    redis = FakeRedis()
    tokens = []
    real_eval = redis.eval

    async def evaluate(script, numkeys, key, token, *args):
        if args:
            tokens.append(token)
        return await real_eval(script, numkeys, key, token, *args)

    async def receive(*args, **kwargs):
        count = len(tokens)
        await asyncio.sleep(0.06)
        assert len(tokens) > count
        return await real_receive(*args, **kwargs)

    redis.eval = evaluate
    monkeypatch.setattr(imap_adapter, "receive_message", receive)
    assert await _poll(redis) == 1
    assert len(tokens) >= 3 and len(set(tokens)) == 1 and tokens[0] != "1"
    assert imap_adapter.LOCK_KEY not in redis.store


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["exists", "set", "incr", "expire", "delete", "eval"])
async def test_redis_calls_have_deadlines_and_fail_safely(client, imap_env, monkeypatch, method):
    fake, state = _fake_imap({}, fail_login=True)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    monkeypatch.setattr(imap_adapter, "_REDIS_TIMEOUT_S", 0.01)
    redis = FakeRedis()

    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    setattr(redis, method, stall)
    # A hung backoff check/lock must skip connecting; bookkeeping failures return promptly.
    assert await asyncio.wait_for(_poll(redis), timeout=0.5) == 0
    if method in ("exists", "set"):
        assert state["instances"] == 0


@pytest.mark.asyncio
async def test_a_hung_success_reset_cannot_stall_the_poll(client, imap_env, monkeypatch):
    fake, _state = _fake_imap({})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    monkeypatch.setattr(imap_adapter, "_REDIS_TIMEOUT_S", 0.01)
    redis = FakeRedis()

    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    redis.delete = stall
    assert await asyncio.wait_for(_poll(redis), timeout=0.5) == 0


@pytest.mark.asyncio
async def test_lost_renewal_never_deletes_mail(client, imap_env, monkeypatch):
    address = await _address(client, "lost-renewal@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    monkeypatch.setattr(imap_adapter, "_LOCK_RENEW_SECONDS", 0.01)
    monkeypatch.setattr(imap_adapter, "_REDIS_TIMEOUT_S", 0.01)
    real_receive = imap_adapter.receive_message
    redis = FakeRedis()
    real_eval = redis.eval

    async def evaluate(script, numkeys, key, token, *args):
        if args:
            await asyncio.Event().wait()
        return await real_eval(script, numkeys, key, token, *args)

    async def receive(*args, **kwargs):
        await asyncio.sleep(0.06)
        return await real_receive(*args, **kwargs)

    redis.eval = evaluate
    monkeypatch.setattr(imap_adapter, "receive_message", receive)
    assert await asyncio.wait_for(_poll(redis), timeout=0.5) == 0
    assert set(mailbox) == {b"7"} and not state["deleted"]


@pytest.mark.asyncio
async def test_error_logs_never_include_sensitive_responses_or_tracebacks(
    client, imap_env, monkeypatch, caplog
):
    fake, _state = _fake_imap({}, failures={"LOGOUT": "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()

    async def fail(*args, **kwargs):
        raise RuntimeError("fake sensitive Redis response")

    redis.delete = fail
    redis.eval = fail
    caplog.set_level(logging.DEBUG, logger="mm.inbound_mail.imap")
    assert await _poll(redis) == 0
    records = [r for r in caplog.records if r.name == "mm.inbound_mail.imap"]
    assert records
    assert all(r.exc_info is None for r in records)
    assert all("sensitive" not in r.getMessage() for r in records)


@pytest.mark.asyncio
async def test_cleanup_uses_authenticated_capabilities(client, imap_env, monkeypatch):
    address = await _address(client, "authenticated-caps@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(
        mailbox,
        capabilities=("IMAP4REV1",),
        authenticated_capabilities=("IMAP4REV1", "UIDPLUS"),
    )
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 1
    assert mailbox == {} and ("capability",) in state["log"]


@pytest.mark.asyncio
async def test_a_failed_logout_still_closes_the_transport(client, imap_env, monkeypatch):
    fake, state = _fake_imap({}, failures={"LOGOUT": "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    assert await _poll() == 0
    assert state["closed"]


@pytest.mark.asyncio
async def test_cancelling_a_blocked_fetch_drains_its_thread_before_releasing_lock(
    client, imap_env, monkeypatch
):
    address = await _address(client, "cancel-fetch@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    started = asyncio.Event()
    interrupted = threading.Event()
    drained = threading.Event()
    loop = asyncio.get_running_loop()
    redis = FakeRedis()
    real_eval = redis.eval

    class FakeSocket:
        def shutdown(self, how):
            interrupted.set()

    class BlockingIMAP(fake):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.sock = FakeSocket()

        def uid(self, command, *args):
            if command == "FETCH":
                loop.call_soon_threadsafe(started.set)
                assert interrupted.wait(timeout=1), "poll did not interrupt blocked I/O"
                drained.set()
            return super().uid(command, *args)

    async def evaluate(script, numkeys, key, token, *args):
        if not args:
            assert drained.is_set(), "lease released while IMAP thread was running"
        return await real_eval(script, numkeys, key, token, *args)

    redis.eval = evaluate
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", BlockingIMAP)
    task = asyncio.create_task(_poll(redis))
    try:
        await asyncio.wait_for(started.wait(), timeout=0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=0.5)
        assert drained.is_set() and state["closed"]
        assert imap_adapter.LOCK_KEY not in redis.store
        assert set(mailbox) == {b"7"} and not state["deleted"]
        assert await _messages() == []
    finally:
        interrupted.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_tagged_ok_without_removal_is_not_counted(client, imap_env, monkeypatch):
    address = await _address(client, "noop-cleanup@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)

    class NoopExpunge(fake):
        def uid(self, command, *args):
            if command == "EXPUNGE":
                return "OK", [None]
            return super().uid(command, *args)

    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", NoopExpunge)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert set(mailbox) == {b"7"} and not state["removed"]
    assert redis.ttl[BACKOFF_KEY] == 60


@pytest.mark.asyncio
async def test_logout_connection_failure_backs_off(client, imap_env, monkeypatch):
    fake, state = _fake_imap({}, failures={"LOGOUT": "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert state["closed"]
    assert redis.ttl[BACKOFF_KEY] == 60


@pytest.mark.asyncio
async def test_oversized_message_is_not_downloaded_and_is_marked_seen(
    client, imap_env, monkeypatch, caplog
):
    from app.config import get_settings

    address = await _address(client, "oversized@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    limit = get_settings().inbound_max_mb * 1024 * 1024
    fake, state = _fake_imap(mailbox, sizes={b"7": limit + 1})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    caplog.set_level(logging.INFO, logger="mm.inbound_mail.imap")
    assert await _poll() == 0  # skipped is distinct from confirmed removal
    assert set(mailbox) == {b"7"} and state["seen"] == {b"7"}
    assert not state["removed"] and not state["deleted"]
    assert not any(
        entry[:2] == ("uid", "FETCH") and entry[-1] == "(BODY.PEEK[])" for entry in state["log"]
    )
    assert await _messages() == []
    assert "imap skipped oversized: 1" in caplog.text
    assert await _poll() == 0  # Seen mail is not repeatedly selected next poll


@pytest.mark.asyncio
async def test_failed_oversized_seen_store_backs_off_without_counting_a_skip(
    client, imap_env, monkeypatch, caplog
):
    address = await _address(client, "oversized-store-failure@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox, sizes={b"7": 40 * 1024 * 1024}, failures={"STORE": "NO"})
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    caplog.set_level(logging.INFO, logger="mm.inbound_mail.imap")
    assert await _poll(redis) == 0
    assert not state["seen"] and not state["removed"]
    assert redis.ttl[BACKOFF_KEY] == 60
    assert "imap skipped oversized:" not in caplog.text


@pytest.mark.asyncio
async def test_batch_sizes_precede_bodies_and_only_one_body_is_retained(
    client, imap_env, monkeypatch
):
    import weakref

    address = await _address(client, "sequential@example.org")
    mailbox = {
        b"1": _raw(delivered_to=address, msg_id="<sequence-1@x>"),
        b"2": _raw(delivered_to=address, msg_id="<sequence-2@x>"),
    }
    fake, state = _fake_imap(mailbox)
    received = []
    real_receive = imap_adapter.receive_message
    real_message_type = imap_adapter.FetchedMessage
    messages = []

    def message(*args, **kwargs):
        obj = real_message_type(*args, **kwargs)
        messages.append(weakref.ref(obj))
        return obj

    class SequentialIMAP(fake):
        def uid(self, command, *args):
            if command == "FETCH" and args[1] == "(BODY.PEEK[])":
                assert ("uid", "FETCH", b"1,2", "(UID RFC822.SIZE)") in state["log"]
                assert not any(ref() is not None for ref in messages)
                if args[0] == b"2":
                    assert len(received) == 1, "second body fetched before first receipt"
            return super().uid(command, *args)

    async def receive(*args, **kwargs):
        result = await real_receive(*args, **kwargs)
        received.append(result)
        return result

    monkeypatch.setattr(imap_adapter, "FetchedMessage", message)
    monkeypatch.setattr(imap_adapter, "receive_message", receive)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", SequentialIMAP)
    assert await _poll() == 2
    assert len(received) == 2 and mailbox == {}


@pytest.mark.asyncio
async def test_move_without_move_capability_touches_nothing_and_logs_only_class(
    client, imap_env, monkeypatch, caplog
):
    from app.config import get_settings

    monkeypatch.setenv("DM_INBOUND_IMAP_AFTER", "move:Processed Mail")
    get_settings.cache_clear()
    address = await _address(client, "move-unsupported@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)  # UIDPLUS does not make COPY retry-safe
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    redis = FakeRedis()
    caplog.set_level(logging.WARNING, logger="mm.inbound_mail.imap")
    assert await _poll(redis) == 0
    assert mailbox and not state["removed"] and not state["copied"] and not state["seen"]
    assert not any(entry[0] == "uid" for entry in state["log"])
    assert await _messages() == []
    assert redis.ttl[BACKOFF_KEY] == 60
    records = [r for r in caplog.records if r.name == "mm.inbound_mail.imap"]
    assert any(
        r.getMessage() == "imap configuration failed: ImapConfigurationError" for r in records
    )
    assert all(r.exc_info is None for r in records)


def test_large_recipient_headers_are_bounded_deduplicated_and_ordered():
    to = ", ".join(f"person{i}@example.org" for i in range(20_000))
    raw = (
        "Delivered-To: Health+First@example.com\r\n"
        "X-Original-To: health+first@example.com\r\n"
        f"To: {to}\r\nCc: later@example.net\r\n\r\nbody"
    ).encode()
    recipients = recipients_from_headers(raw)
    assert recipients[0] == "health+first@example.com"
    assert len(recipients) <= 100
    assert len(recipients) == len(set(recipients))
    assert "person19999@example.org" not in recipients
    assert "later@example.net" not in recipients


@pytest.mark.asyncio
async def test_recipient_parsing_runs_off_the_event_loop(client, imap_env, monkeypatch):
    address = await _address(client, "threaded-recipients@example.org")
    mailbox = {
        b"7": _raw(
            delivered_to=address, to=", ".join(f"person{i}@example.org" for i in range(1000))
        )
    }
    fake, _state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    loop_thread = threading.get_ident()
    real_parse = imap_adapter.recipients_from_headers

    def parse(raw):
        assert threading.get_ident() != loop_thread
        return real_parse(raw)

    monkeypatch.setattr(imap_adapter, "recipients_from_headers", parse)
    assert await _poll() == 1
    assert len(await _messages()) == 1


def test_overlong_recipient_field_is_skipped_without_losing_delivery_header():
    raw = (
        "Delivered-To: first@example.com\r\n"
        "X-Original-To: FIRST@example.com\r\n"
        "To: first@example.com, "
        + ", ".join(f"person{i}@example.org" for i in range(500))
        + "\r\nCc: later@example.net\r\n\r\nbody"
    ).encode()
    assert recipients_from_headers(raw) == ["first@example.com", "later@example.net"]


def test_large_headers_are_bounded_before_the_email_parser(monkeypatch):
    real_parser = imap_adapter.email.parser.BytesHeaderParser
    lengths = []

    class BoundedParser(real_parser):
        def parsebytes(self, data, *args, **kwargs):
            lengths.append(len(data))
            assert len(data) <= 65536
            return super().parsebytes(data, *args, **kwargs)

    monkeypatch.setattr(imap_adapter.email.parser, "BytesHeaderParser", BoundedParser)
    raw = b"Delivered-To: first@example.com\r\nTo: " + b"x" * 2_000_000 + b"\r\n\r\nbody"
    assert recipients_from_headers(raw) == ["first@example.com"]
    assert lengths


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["missing_size", "body_status"])
async def test_bad_size_metadata_or_failed_body_fetch_never_receives_mail(
    client, imap_env, monkeypatch, fault
):
    address = await _address(client, "metadata-fault@example.org")
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)

    class BrokenFetch(fake):
        def uid(self, command, *args):
            if command == "FETCH":
                if args[1] == "(UID RFC822.SIZE)" and fault == "missing_size":
                    return "OK", [b"1 (UID 7)"]
                if args[1] == "(BODY.PEEK[])" and fault == "body_status":
                    return "NO", [b"fake sensitive server response"]
            return super().uid(command, *args)

    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", BrokenFetch)
    redis = FakeRedis()
    assert await _poll(redis) == 0
    assert not state["seen"] and not state["removed"] and not state["deleted"]
    assert await _messages() == []
    assert redis.ttl[BACKOFF_KEY] == 60


async def test_consent_denied_mail_is_deliberately_cleaned_not_retried(
    client, imap_env, monkeypatch
):
    from unittest.mock import AsyncMock, Mock

    import app.db as db
    from app.models.inbound_mail import InboundAddress
    from app.security import boundary
    from app.services.inbound_mail import receive

    address = await _address(client, "revoked-imap@example.com")
    async with db.SessionLocal() as session:
        row = await session.scalar(select(InboundAddress).where(InboundAddress.enabled.is_(True)))
        row.processor_consented_at = None
        await session.commit()
    mailbox = {b"7": _raw(delivered_to=address)}
    fake, state = _fake_imap(mailbox)
    monkeypatch.setattr(imap_adapter.imaplib, "IMAP4_SSL", fake)
    monkeypatch.setattr(
        boundary, "open_public_family_cipher", Mock(side_effect=AssertionError("crypto"))
    )
    monkeypatch.setattr(receive, "put_raw", AsyncMock(side_effect=AssertionError("store")))
    assert await _poll() == 1
    assert mailbox == {}
    assert ("uid", "EXPUNGE", b"7") in state["log"]
    assert await _messages() == []
