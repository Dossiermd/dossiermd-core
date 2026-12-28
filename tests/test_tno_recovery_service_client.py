"""Regressions for the 72-hour recovery service and the API's client for it.

* a hold is never created on an undelivered first warning in production/staging, and a
  failed day-1/day-2 warning is retried instead of being marked sent
* the published development seed is refused outside the development token pair
* an owner's veto of emergency access is final for the sealed grant it answered
* the public cancel/veto limiter counts failures only, so a shared proxy address cannot
  lock a valid link out
* the client never puts an unvalidated identifier in a recovery-service URL, and never
  hands the service's own error text to an end user
"""

from __future__ import annotations

import base64
import os
import secrets
import struct
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException

import recovery_hsm.main as hsm
from app.security.envelope import wrap_key_to_xwing
from app.security.xwing import xwing_keygen
from app.services.recovery_hsm_client import RecoveryHsmClient
from recovery_hsm.main import (
    RecoveryHsmState,
    create_recovery_hsm_app,
    recovery_contact_hash,
    seal_tier1_to_recovery,
)

DEV_SEED = bytes(range(1, 33))
DEV_TOKEN = "dev-only-recovery-hsm-token-not-for-production!!"  # noqa: S105 - the published default


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


class _Stack:
    """One recovery service over an in-process transport, with a controllable clock."""

    def __init__(
        self, *, db_path: str = ":memory:", seed: bytes | None = None, token: str | None = None
    ) -> None:
        self.now = 1_840_000_000
        self.token = token or secrets.token_urlsafe(40)
        self.state = RecoveryHsmState(
            seed=seed or os.urandom(32),
            service_token=self.token,
            db_path=db_path,
            clock=lambda: self.now,
        )
        self.app = create_recovery_hsm_app(self.state)
        self.auth = {"Authorization": f"Bearer {self.token}"}

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://hsm")

    def hold_body(self, *, user_id: uuid.UUID | None = None, email: str = "owner@example.com"):
        uid = user_id or uuid.uuid4()
        fid = uuid.uuid4()
        blob = seal_tier1_to_recovery(
            self.state.keypair.public_key,
            family_id=fid,
            owner_user_id=uid,
            email=email,
            dk_standard=os.urandom(32),
            priv_vault_seed=os.urandom(32),
        )
        return {
            "user_id": str(uid),
            "email": email,
            "pub_client_rec": _b64(xwing_keygen().public_key),
            "families": [{"family_id": str(fid), "recovery_hsm_wrapped": _b64(blob)}],
        }

    def breakglass_body(self, grant_id: uuid.UUID, *, email: str = "bg-owner@example.com"):
        plaintext = (
            b"DMBG\x04\x00"
            + grant_id.bytes
            + uuid.uuid4().bytes
            + recovery_contact_hash(email)
            + struct.pack(">I", 3600)
            + os.urandom(32)  # a fresh Share B: every call seals a new blob
        )
        wrapped = wrap_key_to_xwing(
            self.state.keypair.public_key, plaintext, aad=f"dm-bg-share-b-v4|{grant_id}".encode()
        )
        return {
            "request_id": str(uuid.uuid4()),
            "grant_id": str(grant_id),
            "wrapped_share_b": _b64(wrapped),
            "owner_email": email,
        }

    def rows(self, table: str) -> list[dict]:
        cursor = self.state.conn.execute(f"SELECT * FROM {table}")  # noqa: S608 - fixed names
        return [dict(row) for row in cursor.fetchall()]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Every warning "delivered"; the list is what the owner received."""
    outbox: list[tuple[str, str, str]] = []
    monkeypatch.setattr(hsm, "_send_direct_warning", lambda *a: outbox.append(a))
    monkeypatch.setenv("DM_WEB_BASE_URL", "https://app.example.com")
    return outbox


@pytest.fixture
def production(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Stack:
    monkeypatch.setenv("DM_ENVIRONMENT", "production")
    for name in ("DM_SMTP_HOST", "DM_SMTP_USERNAME", "DM_SMTP_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    return _Stack(db_path=str(tmp_path / "recovery-hsm.sqlite3"))


class _DeadRelay:
    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise OSError("relay unreachable")


# ---------------------------------------------------------------- the first warning (4d)


@pytest.mark.parametrize("relay", ["unset", "unreachable"])
async def test_production_refuses_a_recovery_hold_it_cannot_announce(
    production: _Stack, monkeypatch: pytest.MonkeyPatch, relay: str
) -> None:
    if relay == "unreachable":
        monkeypatch.setenv("DM_SMTP_HOST", "smtp.example.com")
        monkeypatch.setattr(hsm.smtplib, "SMTP", _DeadRelay)
    async with production.client() as hc:
        refused = await hc.post("/holds", headers=production.auth, json=production.hold_body())
    assert refused.status_code == 503
    assert refused.json()["detail"]["code"] == "recovery_warning_undeliverable"
    assert production.rows("recovery_holds") == []


async def test_an_unannounced_hold_does_not_supersede_the_one_the_owner_knows_about(
    production: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = uuid.uuid4()
    delivered: list[tuple[str, str, str]] = []
    monkeypatch.setattr(hsm, "_send_direct_warning", lambda *a: delivered.append(a))
    async with production.client() as hc:
        first = await hc.post(
            "/holds", headers=production.auth, json=production.hold_body(user_id=uid)
        )
        assert first.status_code == 201 and len(delivered) == 1
        monkeypatch.undo()  # the relay is gone again
        monkeypatch.setenv("DM_ENVIRONMENT", "production")
        monkeypatch.delenv("DM_SMTP_HOST", raising=False)
        second = await hc.post(
            "/holds", headers=production.auth, json=production.hold_body(user_id=uid)
        )
    assert second.status_code == 503
    (row,) = production.rows("recovery_holds")
    assert row["hold_id"] == first.json()["hold_id"] and row["cancelled_at"] is None


async def test_production_refuses_a_breakglass_hold_it_cannot_announce(
    production: _Stack,
) -> None:
    async with production.client() as hc:
        refused = await hc.post(
            "/breakglass/start",
            headers=production.auth,
            json=production.breakglass_body(uuid.uuid4()),
        )
    assert refused.status_code == 503
    assert refused.json()["detail"]["code"] == "recovery_warning_undeliverable"
    assert production.rows("breakglass_holds") == []


async def test_a_development_stack_without_a_relay_still_creates_the_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the untouched development pair (published seed AND dev-only token)."""
    monkeypatch.delenv("DM_ENVIRONMENT", raising=False)
    monkeypatch.delenv("DM_SMTP_HOST", raising=False)
    stack = _Stack(seed=DEV_SEED, token=DEV_TOKEN)
    async with stack.client() as hc:
        created = await hc.post("/holds", headers=stack.auth, json=stack.hold_body())
        assert created.status_code == 201
        assert len(stack.rows("recovery_holds")) == 1
        # Nothing can ever be delivered there, so the release does not wait for it.
        stack.now += 73 * 3600
        uid = stack.rows("recovery_holds")[0]["user_id"]
        released = await hc.post(
            f"/holds/{created.json()['hold_id']}/release",
            headers=stack.auth,
            json={"expected_user_id": uid},
        )
    assert released.status_code == 200, released.text


@pytest.mark.parametrize("environment", [None, "development"])
@pytest.mark.parametrize("relay", ["unset", "unreachable"])
async def test_real_secrets_need_a_delivered_warning_whatever_the_environment(
    monkeypatch: pytest.MonkeyPatch, environment: str | None, relay: str
) -> None:
    """A self-hoster's compose defaults DM_ENVIRONMENT to development; a generated seed and
    token are a real deployment all the same, so an unannounced hold never starts."""
    if environment is None:
        monkeypatch.delenv("DM_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("DM_ENVIRONMENT", environment)
    monkeypatch.delenv("DM_SMTP_HOST", raising=False)
    if relay == "unreachable":
        monkeypatch.setenv("DM_SMTP_HOST", "smtp.example.com")
        monkeypatch.setattr(hsm.smtplib, "SMTP", _DeadRelay)
    stack = _Stack()
    async with stack.client() as hc:
        refused = await hc.post("/holds", headers=stack.auth, json=stack.hold_body())
        bg_refused = await hc.post(
            "/breakglass/start", headers=stack.auth, json=stack.breakglass_body(uuid.uuid4())
        )
    assert refused.status_code == 503
    assert refused.json()["detail"]["code"] == "recovery_warning_undeliverable"
    assert stack.rows("recovery_holds") == []
    assert bg_refused.status_code == 503
    assert stack.rows("breakglass_holds") == []


async def test_real_secrets_in_development_hold_the_release_for_the_last_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DM_ENVIRONMENT", "development")
    monkeypatch.delenv("DM_SMTP_HOST", raising=False)
    stack = _Stack()
    delivered: list[str] = []
    monkeypatch.setattr(
        hsm, "_send_direct_warning", lambda _to, subject, _b: delivered.append(subject)
    )
    async with stack.client() as hc:
        created = await hc.post("/holds", headers=stack.auth, json=stack.hold_body())
        assert created.status_code == 201
        hold_id = created.json()["hold_id"]
        uid = stack.rows("recovery_holds")[0]["user_id"]

        def fail(*_args: object) -> None:
            raise hsm.WarningUndelivered("smtp_not_configured")

        monkeypatch.setattr(hsm, "_send_direct_warning", fail)
        stack.now += 73 * 3600
        tick = await hc.post("/holds/tick-warnings", headers=stack.auth)
        assert tick.json() == {"warnings_sent": 0}
        (row,) = stack.rows("recovery_holds")
        assert row["day2_warned"] == 0  # not marked as sent: retried
        held = await hc.post(
            f"/holds/{hold_id}/release", headers=stack.auth, json={"expected_user_id": uid}
        )
        assert held.status_code == 425
        assert held.json()["detail"]["code"] == "recovery_hold_pending"

        monkeypatch.setattr(hsm, "_send_direct_warning", lambda *_a: None)
        assert (await hc.post("/holds/tick-warnings", headers=stack.auth)).json() == {
            "warnings_sent": 1
        }
        released = await hc.post(
            f"/holds/{hold_id}/release", headers=stack.auth, json={"expected_user_id": uid}
        )
    assert released.status_code == 200, released.text


async def test_one_hold_failing_does_not_stop_the_next_holds_warning(
    sent: list[tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = _Stack()
    async with stack.client() as hc:
        for email in ("broken@example.com", "fine@example.com"):
            created = await hc.post("/holds", headers=stack.auth, json=stack.hold_body(email=email))
            assert created.status_code == 201
        sent.clear()

        def send(to: str, subject: str, body: str) -> None:
            if to == "broken@example.com":
                raise ValueError("a header the email library refuses")
            sent.append((to, subject, body))

        monkeypatch.setattr(hsm, "_send_direct_warning", send)
        stack.now += 25 * 3600
        tick = await hc.post("/holds/tick-warnings", headers=stack.auth)
    assert tick.status_code == 200
    assert tick.json() == {"warnings_sent": 1}
    assert [to for to, _s, _b in sent] == ["fine@example.com"]
    marked = {row["email"]: row["day1_warned"] for row in stack.rows("recovery_holds")}
    assert marked == {"broken@example.com": 0, "fine@example.com": 1}


def test_a_header_the_email_library_refuses_is_an_undelivered_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DM_SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(hsm.smtplib, "SMTP", _DeadRelay)
    with pytest.raises(hsm.WarningUndelivered):
        hsm._send_direct_warning("owner@example.com\nBcc: x@example.com", "subject", "body")


async def test_the_warning_is_sent_before_the_hold_exists(
    production: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    monkeypatch.setattr(
        hsm, "_send_direct_warning", lambda *_: seen.append(len(production.rows("recovery_holds")))
    )
    async with production.client() as hc:
        created = await hc.post("/holds", headers=production.auth, json=production.hold_body())
    assert created.status_code == 201
    assert seen == [0] and len(production.rows("recovery_holds")) == 1


# ---------------------------------------------------------------- day-1 / day-2 retries (4d)


async def test_a_failed_followup_warning_is_retried_and_only_a_delivered_one_is_marked(
    production: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered: list[str] = []
    monkeypatch.setattr(
        hsm, "_send_direct_warning", lambda _to, subject, _b: delivered.append(subject)
    )
    async with production.client() as hc:
        assert (
            await hc.post("/holds", headers=production.auth, json=production.hold_body())
        ).status_code == 201
        delivered.clear()

        def fail(*_args: object) -> None:
            raise hsm.WarningUndelivered("smtp_send_failed")

        production.now += 25 * 3600
        monkeypatch.setattr(hsm, "_send_direct_warning", fail)
        tick = await hc.post("/holds/tick-warnings", headers=production.auth)
        assert tick.json() == {"warnings_sent": 0}
        (row,) = production.rows("recovery_holds")
        assert (row["day1_warned"], row["day2_warned"]) == (0, 0)  # not marked: retried

        monkeypatch.setattr(
            hsm, "_send_direct_warning", lambda _to, subject, _b: delivered.append(subject)
        )
        tick = await hc.post("/holds/tick-warnings", headers=production.auth)
        assert tick.json() == {"warnings_sent": 1}
        (row,) = production.rows("recovery_holds")
        assert (row["day1_warned"], row["day2_warned"]) == (1, 0)
        assert delivered == ["48 hours left before DossierMD vault recovery completes"]
        # Nothing is sent twice.
        assert (await hc.post("/holds/tick-warnings", headers=production.auth)).json() == {
            "warnings_sent": 0
        }

        production.now += 24 * 3600
        assert (await hc.post("/holds/tick-warnings", headers=production.auth)).json() == {
            "warnings_sent": 1
        }
        (row,) = production.rows("recovery_holds")
        assert (row["day1_warned"], row["day2_warned"]) == (1, 1)
        assert delivered[-1] == "24 hours left before DossierMD vault recovery completes"


# ---------------------------------------------------------------- the published seed (4e)


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_the_published_seed_is_refused_in_production_and_staging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environment: str
) -> None:
    monkeypatch.setenv("DM_ENVIRONMENT", environment)
    with pytest.raises(RuntimeError, match="published development seed"):
        RecoveryHsmState(
            seed=DEV_SEED,
            service_token=secrets.token_urlsafe(40),
            db_path=str(tmp_path / "hsm.sqlite3"),
        )
    # A generated seed starts.
    RecoveryHsmState(
        seed=os.urandom(32),
        service_token=secrets.token_urlsafe(40),
        db_path=str(tmp_path / "hsm.sqlite3"),
    )


def test_the_published_seed_runs_only_beside_the_published_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DM_ENVIRONMENT", raising=False)
    # The untouched development stack: both published values, and the api holds no token.
    RecoveryHsmState(seed=DEV_SEED, service_token=DEV_TOKEN, db_path=":memory:")
    # An operator who set a real token has switched the feature on: the public seed must go.
    with pytest.raises(RuntimeError, match="published development seed"):
        RecoveryHsmState(seed=DEV_SEED, service_token=secrets.token_urlsafe(40), db_path=":memory:")


def test_compose_ships_no_published_recovery_pair() -> None:
    """The recovery service stays off until the operator sets a token and seed of their own."""
    compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text()
    assert DEV_SEED.hex() not in compose and DEV_TOKEN not in compose
    assert "${DM_RECOVERY_HSM_SEED:-}" in compose and "${DM_RECOVERY_HSM_TOKEN:-}" in compose
    assert hsm._DEV_SEED == DEV_SEED


# ---------------------------------------------------------------- veto is final (4f)


async def test_a_vetoed_grant_cannot_be_requested_again_until_it_is_sealed_afresh(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    grant_id = uuid.uuid4()
    body = stack.breakglass_body(grant_id)
    async with stack.client() as hc:
        started = await hc.post("/breakglass/start", headers=stack.auth, json=body)
        assert started.status_code == 201
        link = next(word for word in sent[0][2].split() if "kind=breakglass#r=" in word)
        token = parse_qs(urlsplit(link).fragment)["t"][0]
        vetoed = await hc.post(
            "/public/breakglass/veto", json={"request_id": body["request_id"], "token": token}
        )
        assert vetoed.status_code == 200

        # The same sealed grant, a new request id: refused, and the owner is not mailed again.
        again = await hc.post(
            "/breakglass/start",
            headers=stack.auth,
            json={**body, "request_id": str(uuid.uuid4())},
        )
        assert again.status_code == 409
        assert again.json()["detail"]["code"] == "breakglass_grant_vetoed"
        assert len(sent) == 1 and len(stack.rows("breakglass_holds")) == 1

        # The owner switched emergency access off and on: a new Share B, a new blob.
        resealed = await hc.post(
            "/breakglass/start", headers=stack.auth, json=stack.breakglass_body(grant_id)
        )
        assert resealed.status_code == 201
        assert len(sent) == 2


async def test_an_old_emergency_hold_keeps_no_address_and_no_share(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    vetoed, released, unused = (stack.breakglass_body(uuid.uuid4()) for _ in range(3))
    release = f"/breakglass/{released['request_id']}/release"
    async with stack.client() as hc:

        async def post(path: str, body: dict | None = None) -> httpx.Response:
            return await hc.post(path, headers=stack.auth, json=body)

        async def ask_again(body: dict) -> httpx.Response:
            return await post("/breakglass/start", {**body, "request_id": str(uuid.uuid4())})

        for body in (vetoed, released, unused):
            assert (await post("/breakglass/start", body)).status_code == 201
        assert b"bg-owner@example.com" not in repr(stack.rows("breakglass_holds")).encode()
        assert (await post(f"/breakglass/{vetoed['request_id']}/veto")).json() == {"vetoed": True}
        stack.now += 3600
        granted = {"grant_id": released["grant_id"]}
        share = (await post(release, granted)).json()

        assert hsm._purge_finished_holds(stack.state) == 1  # the declined one, at once
        assert (await ask_again(vetoed)).json()["detail"]["code"] == "breakglass_grant_vetoed"
        stack.now += 365 * 24 * 3600  # the longest a link can last: it can still be replaced
        assert hsm._purge_finished_holds(stack.state) == 0
        assert (await post(release, granted)).json() == share
        stack.now += 399 * 24 * 3600  # counted from the last release: that one may have made a link
        assert hsm._purge_finished_holds(stack.state) == 0
        stack.now += 24 * 3600
        assert hsm._purge_finished_holds(stack.state) == 1
        assert hsm._purge_finished_holds(stack.state) == 0
        assert (await post(release, granted)).status_code == 404

        # A request nobody answered still waits, and a late decline is as final as an early one.
        late = await post(f"/breakglass/{unused['request_id']}/veto")
        assert late.json() == {"vetoed": True}
        assert hsm._purge_finished_holds(stack.state) == 1
        assert {len(row["wrapped_share_b"]) for row in stack.rows("breakglass_holds")} == {32}
        assert (await ask_again(unused)).json()["detail"]["code"] == "breakglass_grant_vetoed"


async def test_cleared_addresses_and_shares_leave_the_database_files(
    tmp_path, sent: list[tuple[str, str, str]]
) -> None:
    path = tmp_path / "holds.sqlite3"
    before = _Stack(db_path=str(path))
    declined = before.breakglass_body(uuid.uuid4())
    async with before.client() as hc:
        started = await hc.post("/breakglass/start", headers=before.auth, json=declined)
        assert started.status_code == 201, started.text
        veto = f"/breakglass/{declined['request_id']}/veto"
        assert (await hc.post(veto, headers=before.auth)).json() == {"vetoed": True}
    share = before.rows("breakglass_holds")[0]["wrapped_share_b"]
    # An older store kept the address with every hold.
    before.state.conn.execute("ALTER TABLE breakglass_holds ADD COLUMN owner_email TEXT")
    before.state.conn.execute("UPDATE breakglass_holds SET owner_email = 'bg-owner@example.com'")
    before.state.conn.commit()

    def on_disk(value: bytes) -> bool:
        return any(value in file.read_bytes() for file in tmp_path.iterdir())

    assert on_disk(b"bg-owner@example.com") and on_disk(share[:64])
    before.state.conn.close()
    after = _Stack(db_path=str(path))
    assert not on_disk(b"bg-owner@example.com")
    assert hsm._purge_finished_holds(after.state) == 1
    assert not on_disk(share[:64])


# ---------------------------------------------------------------- public limiter (4c)


async def test_failed_public_attempts_never_lock_out_a_valid_cancel_link(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    async with stack.client() as hc:
        created = await hc.post("/holds", headers=stack.auth, json=stack.hold_body())
        hold_id = created.json()["hold_id"]
        link = next(word for word in sent[0][2].split() if "/recovery/cancel#h=" in word)
        token = parse_qs(urlsplit(link).fragment)["t"][0]

        # Every caller behind one proxy shares this peer address. Someone burns the budget,
        # for the address and for this very hold id.
        statuses = [
            (
                await hc.post(
                    "/public/holds/cancel",
                    json={"hold_id": hold_id, "token": hsm._b64u_encode(os.urandom(32))},
                )
            ).status_code
            for _ in range(hsm._PUBLIC_RL_IP_CAP + 5)
        ]
        assert statuses[0] == 400 and statuses[-1] == 429

        # The owner's link still works, and repeating it is never counted.
        for _ in range(hsm._PUBLIC_RL_IP_CAP + 5):
            cancelled = await hc.post(
                "/public/holds/cancel", json={"hold_id": hold_id, "token": token}
            )
            assert cancelled.status_code == 200
    (row,) = stack.rows("recovery_holds")
    assert row["cancelled_at"] is not None and row["cancel_reason"] == "public_cancel_link"


async def test_failed_public_attempts_never_lock_out_a_valid_veto_link(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    body = stack.breakglass_body(uuid.uuid4())
    async with stack.client() as hc:
        assert (
            await hc.post("/breakglass/start", headers=stack.auth, json=body)
        ).status_code == 201
        link = next(word for word in sent[0][2].split() if "kind=breakglass#r=" in word)
        token = parse_qs(urlsplit(link).fragment)["t"][0]
        last = 0
        for _ in range(hsm._PUBLIC_RL_IP_CAP + 5):
            last = (
                await hc.post(
                    "/public/breakglass/veto",
                    json={"request_id": body["request_id"], "token": "AAAA"},
                )
            ).status_code
        assert last == 429
        vetoed = await hc.post(
            "/public/breakglass/veto", json={"request_id": body["request_id"], "token": token}
        )
        assert vetoed.status_code == 200
    (row,) = stack.rows("breakglass_holds")
    assert row["vetoed_at"] is not None


def _link_token(mail: tuple[str, str, str], marker: str) -> str:
    link = next(word for word in mail[2].split() if marker in word)
    return parse_qs(urlsplit(link).fragment)["t"][0]


async def test_a_cancel_link_says_when_the_keys_were_already_released(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    async with stack.client() as hc:
        created = await hc.post("/holds", headers=stack.auth, json=stack.hold_body())
        hold_id = created.json()["hold_id"]
        body = {"hold_id": hold_id, "token": _link_token(sent[0], "/recovery/cancel#h=")}
        stack.state.conn.execute("UPDATE recovery_holds SET released_at = ?", (stack.now,))
        for _ in range(2):
            late = await hc.post("/public/holds/cancel", json=body)
            assert late.status_code == 200 and late.json() == {"status": "already_released"}
        wrong = await hc.post(
            "/public/holds/cancel",
            json={"hold_id": hold_id, "token": hsm._b64u_encode(os.urandom(32))},
        )
        unknown = await hc.post("/public/holds/cancel", json={**body, "hold_id": str(uuid.uuid4())})
    # Only the link's holder learns it, and the reset the keys were for is still refused.
    assert (wrong.status_code, wrong.content) == (unknown.status_code, unknown.content)
    assert wrong.status_code == 400
    (row,) = stack.rows("recovery_holds")
    assert row["cancelled_at"] is not None


async def test_a_replaced_cancel_link_does_not_say_the_newer_request_stopped(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    uid = uuid.uuid4()
    async with stack.client() as hc:
        first = await hc.post("/holds", headers=stack.auth, json=stack.hold_body(user_id=uid))
        await hc.post("/holds", headers=stack.auth, json=stack.hold_body(user_id=uid))
        old = await hc.post(
            "/public/holds/cancel",
            json={
                "hold_id": first.json()["hold_id"],
                "token": _link_token(sent[0], "/recovery/cancel#h="),
            },
        )
    assert old.status_code == 200 and old.json() == {"status": "superseded"}
    assert sorted(row["cancelled_at"] is None for row in stack.rows("recovery_holds")) == [
        False,
        True,
    ]


@pytest.mark.parametrize("released", [False, True])
async def test_an_old_veto_link_stops_the_newer_request_or_says_it_was_released(
    sent: list[tuple[str, str, str]], released: bool
) -> None:
    """The app ended the first request and the contact asked again under the same grant."""
    stack = _Stack()
    grant_id = uuid.uuid4()
    old, new = stack.breakglass_body(grant_id), stack.breakglass_body(grant_id)
    async with stack.client() as hc:
        await hc.post("/breakglass/start", headers=stack.auth, json=old)
        await hc.post(f"/breakglass/{old['request_id']}/veto", headers=stack.auth)
        stack.now += 60
        assert (await hc.post("/breakglass/start", headers=stack.auth, json=new)).status_code == 201
        if released:
            stack.state.conn.execute(
                "UPDATE breakglass_holds SET released_at = ? WHERE request_id = ?",
                (stack.now, new["request_id"]),
            )
        answer = await hc.post(
            "/public/breakglass/veto",
            json={
                "request_id": old["request_id"],
                "token": _link_token(sent[0], "kind=breakglass#r="),
            },
        )
    assert answer.json() == {"status": "already_released" if released else "vetoed"}
    newer = next(r for r in stack.rows("breakglass_holds") if r["request_id"] == new["request_id"])
    assert newer["vetoed_at"] is not None


async def test_a_veto_link_stops_a_release_the_app_never_saved(
    sent: list[tuple[str, str, str]],
) -> None:
    """The service handed over the share, the app failed to save that, and asks again."""
    stack = _Stack()
    body = stack.breakglass_body(uuid.uuid4())
    release = f"/breakglass/{body['request_id']}/release"
    granted = {"grant_id": body["grant_id"]}
    async with stack.client() as hc:
        await hc.post("/breakglass/start", headers=stack.auth, json=body)
        stack.now += 3600
        assert (await hc.post(release, headers=stack.auth, json=granted)).status_code == 200
        token = _link_token(sent[0], "kind=breakglass#r=")
        for _ in range(2):
            link = await hc.post(
                "/public/breakglass/veto", json={"request_id": body["request_id"], "token": token}
            )
            assert link.json() == {"status": "already_released"}
        assert (await hc.post(release, headers=stack.auth, json=granted)).status_code == 409


async def test_a_decline_from_the_app_also_counts_for_a_release_it_never_saved(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    body = stack.breakglass_body(uuid.uuid4())
    path = f"/breakglass/{body['request_id']}"
    async with stack.client() as hc:
        await hc.post("/breakglass/start", headers=stack.auth, json=body)
        stack.now += 3600
        granted = {"grant_id": body["grant_id"]}
        released = await hc.post(f"{path}/release", headers=stack.auth, json=granted)
        assert released.status_code == 200, released.text
        declined = await hc.post(f"{path}/veto", headers=stack.auth)
        assert declined.json() == {"vetoed": True}
        again = await hc.post(f"{path}/release", headers=stack.auth, json=granted)
        assert again.status_code == 409
        token = _link_token(sent[0], "kind=breakglass#r=")
        link = await hc.post(
            "/public/breakglass/veto", json={"request_id": body["request_id"], "token": token}
        )
    assert link.json() == {"status": "already_released"}  # the share did leave this service


async def test_a_veto_link_says_when_the_access_was_already_released(
    sent: list[tuple[str, str, str]],
) -> None:
    stack = _Stack()
    body = stack.breakglass_body(uuid.uuid4())
    async with stack.client() as hc:
        await hc.post("/breakglass/start", headers=stack.auth, json=body)
        stack.state.conn.execute("UPDATE breakglass_holds SET released_at = ?", (stack.now,))
        late = await hc.post(
            "/public/breakglass/veto",
            json={
                "request_id": body["request_id"],
                "token": _link_token(sent[0], "kind=breakglass#r="),
            },
        )
    assert late.status_code == 200 and late.json() == {"status": "already_released"}


def test_the_public_limiter_cannot_be_grown_without_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Anyone can add limiter keys, so junk link ids get none, expired keys are swept and
    the map is capped with the least recently counted key dropped first."""
    monkeypatch.delenv("DM_ENVIRONMENT", raising=False)
    monkeypatch.setattr(hsm, "_PUBLIC_RL_MAX_KEYS", 5)
    clock = [1_000.0]
    st = RecoveryHsmState(
        seed=DEV_SEED, service_token=DEV_TOKEN, db_path=":memory:", clock=lambda: clock[0]
    )

    assert hsm._public_rl_id("not-a-uuid") is None
    some_id = uuid.uuid4()
    assert hsm._public_rl_id(str(some_id).upper()) == str(some_id)

    for n in range(5):
        st.check_public_rate_limit(f"ip:{n}", hsm._PUBLIC_RL_IP_CAP)
    st.check_public_rate_limit("ip:0", hsm._PUBLIC_RL_IP_CAP)  # ip:0 is now the newest
    st.check_public_rate_limit("ip:5", hsm._PUBLIC_RL_IP_CAP)
    assert list(st._public_rl) == ["ip:2", "ip:3", "ip:4", "ip:0", "ip:5"]

    clock[0] += hsm._PUBLIC_RL_WINDOW_S + 1  # every key has expired
    st.check_public_rate_limit("ip:6", hsm._PUBLIC_RL_IP_CAP)
    assert list(st._public_rl) == ["ip:6"]


# ---------------------------------------------------------------- the API's client


def _recording_client(
    handler=None,
) -> tuple[RecoveryHsmClient, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request) if handler else httpx.Response(200, json={"families": []})

    return RecoveryHsmClient(transport=httpx.MockTransport(record)), requests


@pytest.mark.parametrize(
    "hostile",
    [
        f"x/../breakglass/{uuid.UUID(int=7)}",
        f"../breakglass/grants/{uuid.UUID(int=7)}/veto?",
        f"{uuid.UUID(int=7)}/release#",
        f"{uuid.UUID(int=7)}?reason=x",
        "..",
        "",
        "not-a-uuid",
    ],
)
async def test_a_hostile_identifier_never_reaches_the_recovery_service(hostile: str) -> None:
    client, requests = _recording_client()
    good = uuid.uuid4()
    calls = [
        lambda: client.release_hold(hold_id=hostile, expected_user_id=good),
        lambda: client.release_hold(hold_id=str(good), expected_user_id=hostile),
        lambda: client.purge_user_holds(hostile),
        lambda: client.cancel_user_holds(hostile, reason="x"),  # type: ignore[arg-type]
        lambda: client.veto_breakglass_hold(request_id=hostile),  # type: ignore[arg-type]
        lambda: client.veto_breakglass_grant(grant_id=hostile),  # type: ignore[arg-type]
        lambda: client.end_breakglass_hold(request_id=hostile),  # type: ignore[arg-type]
        lambda: client.end_breakglass_grant(grant_id=hostile),  # type: ignore[arg-type]
        lambda: client.release_breakglass_share_b(request_id=hostile, grant_id=good),  # type: ignore[arg-type]
        lambda: client.release_breakglass_share_b(request_id=good, grant_id=hostile),  # type: ignore[arg-type]
    ]
    for call in calls:
        with pytest.raises(ValueError, match="invalid"):
            await call()
    assert requests == []


async def test_identifiers_are_sent_as_canonical_uuids() -> None:
    client, requests = _recording_client()
    hold = uuid.uuid4()
    user = uuid.uuid4()
    # Any spelling uuid.UUID accepts is re-serialised; the caller's string is never forwarded.
    await client.release_hold(hold_id=f"{{{hold.hex.upper()}}}", expected_user_id=user.urn)
    (request,) = requests
    assert request.url.path == f"/holds/{hold}/release"
    assert request.content == f'{{"expected_user_id":"{user}"}}'.encode()


@pytest.mark.parametrize(
    ("service_status", "service_detail", "status", "code"),
    [
        (403, "service text: user mismatch", 404, "recovery_hold_not_found"),
        (404, "service text: no such row", 404, "recovery_hold_not_found"),
        (409, "service text: cancelled row", 409, "recovery_hold_closed"),
        (409, "service text: released row", 409, "recovery_hold_closed"),
    ],
)
async def test_a_release_refusal_is_a_fixed_error_not_the_services_text(
    service_status: int, service_detail: str, status: int, code: str
) -> None:
    client, _ = _recording_client(
        lambda _request: httpx.Response(service_status, json={"detail": service_detail})
    )
    with pytest.raises(HTTPException) as refused:
        await client.release_hold(hold_id=str(uuid.uuid4()), expected_user_id=uuid.uuid4())
    assert refused.value.status_code == status
    assert refused.value.detail["code"] == code
    assert service_detail not in str(refused.value.detail)


async def test_a_pending_release_carries_only_the_two_integers() -> None:
    detail = {
        "code": "recovery_hold_pending",
        "release_at": 1_900_000_000,
        "remaining_seconds": 42,
        "note": "<script>alert(1)</script>",
    }
    client, _ = _recording_client(lambda _request: httpx.Response(425, json={"detail": detail}))
    with pytest.raises(HTTPException) as pending:
        await client.release_hold(hold_id=str(uuid.uuid4()), expected_user_id=uuid.uuid4())
    assert pending.value.status_code == 425
    assert pending.value.detail == {
        "code": "recovery_hold_pending",
        "release_at": 1_900_000_000,
        "remaining_seconds": 42,
    }
    # A malformed body still answers with the fixed code and no text.
    client, _ = _recording_client(
        lambda _request: httpx.Response(425, json={"detail": "come back <b>later</b>"})
    )
    with pytest.raises(HTTPException) as pending:
        await client.release_hold(hold_id=str(uuid.uuid4()), expected_user_id=uuid.uuid4())
    assert pending.value.detail == {
        "code": "recovery_hold_pending",
        "release_at": None,
        "remaining_seconds": None,
    }


@pytest.mark.parametrize(
    ("service_status", "code"),
    [(409, "breakglass_grant_vetoed"), (503, "recovery_warning_undeliverable")],
)
async def test_a_breakglass_start_refusal_reaches_the_caller_as_a_fixed_error(
    service_status: int, code: str
) -> None:
    leaked = "internal sqlite detail"
    client, _ = _recording_client(
        lambda _request: httpx.Response(
            service_status, json={"detail": {"code": code, "message": leaked}}
        )
    )
    with pytest.raises(HTTPException) as refused:
        await client.start_breakglass_hold(
            request_id=uuid.uuid4(),
            grant_id=uuid.uuid4(),
            wrapped_share_b=b"x",
            owner_email="owner@example.com",
        )
    assert refused.value.status_code == service_status
    assert refused.value.detail["code"] == code
    assert leaked not in str(refused.value.detail)
